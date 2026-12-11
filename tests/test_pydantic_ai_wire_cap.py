"""Hard cap on the *wire requests* of a run (pydantic-ai, real library).

Pydantic AI's ``request_limit`` bounds the agent steps, not the network requests: the
continuation segments of one step (Anthropic ``pause_turn``, OpenAI background polling) are
deliberately not counted there (pydantic-ai #8498). The executor adds a capability whose
``get_wrapper_model`` returns a ``WrapperModel`` that counts and vetoes **before sending**,
once per ``request`` / ``request_stream``, which the continuation loop calls once per segment.
"""

from __future__ import annotations

import asyncio
import itertools
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent
from pydantic_ai.capabilities import AbstractCapability, ModelFallback
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.wrapper import WrapperModel

from petri_decide import BudgetExceeded, ConfigError, PydanticAIExecutor, Task


def _wire():
    from petri_decide.execution import _wire_budget

    return _wire_budget


def view(max_calls=1):
    return Task("r", "question").view("t", max_calls)


def segmented(n_suspended, calls, *, same_id=False):
    """Model function: ``n_suspended`` suspended segments, then a complete response."""

    def function(messages, info):
        calls.append(1)
        i = len(calls)
        job = "job" if same_id else f"id{i}"
        if i <= n_suspended:
            return ModelResponse(
                parts=[TextPart(f"s{i} ")], state="suspended", provider_response_id=job,
                model_name="m",
            )  # fmt: skip
        return ModelResponse(
            parts=[TextPart("end")], provider_response_id=job if same_id else None, model_name="m"
        )

    return function


def never_ending(calls):
    """Every segment is suspended again, under a new id: only a budget can stop it."""
    ids = itertools.count()

    def function(messages, info):
        calls.append(1)
        return ModelResponse(
            parts=[TextPart("x")], state="suspended", provider_response_id=f"j{next(ids)}",
            model_name="m",
        )  # fmt: skip

    return function


# -- exact count, no double count ------------------------------------------------------


def test_simple_request_counts_exactly_one():
    calls = []
    executor = PydanticAIExecutor(FunctionModel(segmented(0, calls)))
    task, counter = view(max_calls=3)
    assert executor(task) == "end"
    assert len(calls) == 1 and counter.used == 1


def test_continuation_segments_are_counted_one_by_one():
    calls = []
    executor = PydanticAIExecutor(FunctionModel(segmented(3, calls)))
    task, counter = view(max_calls=4)
    assert executor(task) == "s1 s2 s3 end"
    assert len(calls) == 4  # 4 requests on the wire (1 agent step)
    assert counter.used == 4  # the old count (usage.requests) said 1


def test_background_polls_are_counted_one_by_one():
    calls = []
    executor = PydanticAIExecutor(FunctionModel(segmented(5, calls, same_id=True)))
    task, counter = view(max_calls=6)
    assert executor(task) == "end"
    assert len(calls) == 6 and counter.used == 6


def test_prepare_model_request_and_wrapper_do_not_double_count():
    """``prepare_model_request`` runs once per attempt, ``request`` once per segment: the
    budget counts the segments only (1 per wire request), never the attempt too."""
    events = []

    class Spy(AbstractCapability):
        async def prepare_model_request(self, ctx, request_context):
            events.append("prepare")
            return request_context

        def get_wrapper_model(self, model):
            events.append("wrap")

    calls = []
    executor = PydanticAIExecutor(FunctionModel(segmented(2, calls)), capabilities=[Spy()])
    task, counter = view(max_calls=3)
    executor(task)
    assert events.count("prepare") == 1 and events.count("wrap") == 1  # 1 attempt, 3 segments
    assert len(calls) == 3 and counter.used == 3


def test_order_of_calls_prepare_then_wrapper():
    """The veto comes after ``prepare_model_request``, as the maintainers state."""
    order = []

    class Spy(AbstractCapability):
        async def prepare_model_request(self, ctx, request_context):
            order.append("prepare")
            return request_context

    def function(messages, info):
        order.append("send")
        return ModelResponse(parts=[TextPart("ok")])

    PydanticAIExecutor(FunctionModel(function), capabilities=[Spy()])(view()[0])
    assert order == ["prepare", "send"]


# -- veto before sending ---------------------------------------------------------------


@pytest.mark.parametrize("same_id", [False, True])
def test_budget_vetoes_the_segment_before_it_is_sent(same_id):
    calls = []
    executor = PydanticAIExecutor(FunctionModel(segmented(5, calls, same_id=same_id)))
    task, counter = view(max_calls=3)
    with pytest.raises(BudgetExceeded, match=r"wire request limit reached \(3\)"):
        executor(task)
    assert len(calls) == 3  # the 4th request never left
    assert counter.used == 3


def test_a_model_that_never_stops_is_cut_exactly_at_the_budget():
    calls = []
    executor = PydanticAIExecutor(FunctionModel(never_ending(calls)))
    task, counter = view(max_calls=5)
    with pytest.raises(BudgetExceeded, match="wire request limit reached"):
        executor(task)
    assert len(calls) == 5 and counter.used == 5


def test_budget_equal_to_the_requests_needed_is_not_vetoed():
    calls = []
    task, counter = view(max_calls=4)
    assert PydanticAIExecutor(FunctionModel(segmented(3, calls)))(task) == "s1 s2 s3 end"
    assert counter.used == 4


# -- streaming -------------------------------------------------------------------------


def _stream_model(calls):
    async def stream(messages, info):
        calls.append(1)
        yield "hello"

    return FunctionModel(stream_function=stream)


async def _consume(model):
    async with model.request_stream(
        [ModelRequest.user_text_prompt("q")], None, ModelRequestParameters()
    ) as streamed:
        async for _ in streamed:
            pass


def test_request_stream_counts_one_per_call_and_vetoes_before_opening():
    wire = _wire()
    calls = []
    wrapped = wire.wire_capability().get_wrapper_model(_stream_model(calls))
    budget = wire.WireBudget(2)

    async def scenario():
        with wire.wire_budget_scope(budget):
            await _consume(wrapped)
            await _consume(wrapped)
            with pytest.raises(BudgetExceeded, match="wire request limit reached"):
                await _consume(wrapped)

    asyncio.run(scenario())
    assert len(calls) == 2 and budget.used == 2


def test_agent_run_stream_counts_exactly_one():
    wire = _wire()
    calls = []
    agent = Agent(_stream_model(calls), capabilities=[wire.wire_capability()])
    budget = wire.WireBudget(5)

    async def scenario():
        with wire.wire_budget_scope(budget):
            async with agent.run_stream("q") as result:
                return await result.get_output()

    assert asyncio.run(scenario()) == "hello"
    assert len(calls) == 1 and budget.used == 1


def test_agent_run_counts_exactly_one_with_a_real_agent():
    wire = _wire()
    calls = []
    agent = Agent(FunctionModel(segmented(0, calls)), capabilities=[wire.wire_capability()])
    budget = wire.WireBudget(5)

    async def scenario():
        with wire.wire_budget_scope(budget):
            return (await agent.run("q")).output

    assert asyncio.run(scenario()) == "end"
    assert len(calls) == 1 and budget.used == 1


# -- FallbackModel / ModelFallback -----------------------------------------------------


def _ok_model():
    return FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart("ok")]))


def test_fallback_model_is_refused_with_a_pointer_to_model_fallback():
    model = FallbackModel(_ok_model(), _ok_model())
    with pytest.raises(ConfigError, match=r"FallbackModel.*ModelFallback"):
        PydanticAIExecutor(model)


def test_fallback_model_hidden_in_a_wrapper_is_refused_too():
    model = WrapperModel(FallbackModel(_ok_model(), _ok_model()))
    with pytest.raises(ConfigError, match="ModelFallback"):
        PydanticAIExecutor(model)


def test_capability_refuses_a_fallback_model_given_at_run_time():
    wire = _wire()
    with pytest.raises(ConfigError, match="ModelFallback"):
        wire.wire_capability().get_wrapper_model(FallbackModel(_ok_model(), _ok_model()))


def test_model_fallback_attempts_are_each_counted():
    calls_primary, calls_backup = [], []

    def failing(messages, info):
        calls_primary.append(1)
        raise ModelHTTPError(503, "primary")

    def backup(messages, info):
        calls_backup.append(1)
        return ModelResponse(parts=[TextPart("from backup")])

    executor = PydanticAIExecutor(
        FunctionModel(failing), capabilities=[ModelFallback(FunctionModel(backup))]
    )
    task, counter = view(max_calls=2)
    assert executor(task) == "from backup"
    assert len(calls_primary) == 1 and len(calls_backup) == 1
    assert counter.used == 2


def test_model_fallback_cannot_exceed_the_budget():
    calls_primary, calls_backup = [], []

    def failing(messages, info):
        calls_primary.append(1)
        raise ModelHTTPError(503, "primary")

    def backup(messages, info):
        calls_backup.append(1)
        return ModelResponse(parts=[TextPart("from backup")])

    executor = PydanticAIExecutor(
        FunctionModel(failing), capabilities=[ModelFallback(FunctionModel(backup))]
    )
    task, counter = view(max_calls=1)
    with pytest.raises(BudgetExceeded, match="wire request limit"):
        executor(task)
    assert len(calls_primary) == 1 and calls_backup == []  # the backup was never called
    assert counter.used == 1


# -- isolation of the budget -----------------------------------------------------------


def test_each_call_gets_a_full_fresh_budget():
    calls = []
    executor = PydanticAIExecutor(FunctionModel(never_ending(calls)))
    for _ in range(3):
        task, counter = view(max_calls=2)
        with pytest.raises(BudgetExceeded, match="wire request limit reached"):
            executor(task)
        assert counter.used == 2
    assert len(calls) == 6


def test_concurrent_calls_do_not_share_their_budget():
    calls = []
    executor = PydanticAIExecutor(FunctionModel(never_ending(calls)))
    barrier = threading.Barrier(6)

    def one(_):
        task, counter = view(max_calls=2)
        barrier.wait()
        with pytest.raises(BudgetExceeded, match="wire request limit reached"):
            executor(task)
        return counter.used

    with ThreadPoolExecutor(6) as pool:
        used = list(pool.map(one, range(6)))
    assert used == [2] * 6
    assert len(calls) == 12


def test_budgets_of_concurrent_tasks_in_one_loop_are_isolated():
    wire = _wire()
    calls = []
    agent_model = wire.wire_capability().get_wrapper_model(FunctionModel(segmented(0, calls)))

    async def send(limit, times):
        budget = wire.WireBudget(limit)
        with wire.wire_budget_scope(budget):
            await asyncio.sleep(0)
            for _ in range(times):
                await agent_model.request(
                    [ModelRequest.user_text_prompt("q")], None, ModelRequestParameters()
                )
                await asyncio.sleep(0)
        return budget.used

    async def scenario():
        return await asyncio.gather(send(1, 1), send(3, 3), send(2, 2))

    assert asyncio.run(scenario()) == [1, 3, 2]


def test_without_a_budget_in_scope_the_capability_fails_closed():
    wire = _wire()
    agent = Agent(FunctionModel(segmented(0, [])), capabilities=[wire.wire_capability()])
    with pytest.raises(ConfigError, match="no wire budget"):
        asyncio.run(agent.run("q"))


def test_capability_does_not_wrap_twice():
    wire = _wire()
    capability = wire.wire_capability()
    once = capability.get_wrapper_model(_ok_model())
    assert once is not None
    assert capability.get_wrapper_model(once) is None


def test_old_pydantic_ai_without_get_wrapper_model_is_refused(monkeypatch):
    monkeypatch.delattr(AbstractCapability, "get_wrapper_model")
    with pytest.raises(ConfigError, match=r"pydantic-ai >= 2\.64"):
        PydanticAIExecutor(_ok_model())
