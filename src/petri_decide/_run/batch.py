"""Execution steps of the runs: budgets, parallel batch, commit and hooks (internal)."""

from __future__ import annotations

import dataclasses
import inspect
import itertools
import logging
import math
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Any

from ..audit.events import (
    EFFECT,
    EXECUTION_FAILED,
    EXECUTION_STARTED,
    FIRED,
    HOOK_FAILED,
    HUMAN_REVIEW,
)
from ..audit.hashing import MAX_NESTING, NestedTooDeep, canonical
from ..errors import (
    BudgetExceeded,
    EffectReviewRequired,
    EgressBlocked,
    ExecutionError,
    ReceiptError,
    RunError,
)
from ..execution.builtin import Executor
from ..execution.egress import EgressGuard, egress_flags
from ..execution.output_guard import OutputGuard
from ..execution.task import Outcome, Task
from ..human.policies import HumanPolicy
from ..net.engine import consume, produce
from ..net.model import Kind, Net, Transition
from ..persistence.coordination import LeaseKeeper
from .emitter import AuditEmitter
from .state import Counters, Execution, RunState

__all__ = ["BatchRunner"]

_LOG = logging.getLogger("petri_decide.orchestrator")

Hook = Callable[[Task], None]


def _business_outcome(transition: Transition, output: Any) -> tuple[bool, str, Any]:
    """Whether the executor returned an ``Outcome``, the transition it chooses, its output."""
    if not isinstance(output, Outcome):
        return False, transition.name, output
    if output.name not in transition.outcomes:
        raise ExecutionError(f"outcome {output.name!r} not declared in outcomes")
    return True, transition.outcomes[output.name], output.output


def _lease_arguments(
    keeper: LeaseKeeper | None,
) -> tuple[Callable[[], AbstractContextManager[None]] | None, int | None, bool | None]:
    """Fence, token and origin of the token (a real lease or not) for a task view."""
    if keeper is None:
        return None, None, None
    return keeper.fenced, keeper.lease.token, keeper.leased


class BatchRunner:
    """Play the execution steps of the runs of an orchestrator.

    Each call start is traced before the call; a batch of several independent executors
    is played in parallel on **one pool per orchestrator** (0.6.0, RevueCode m3),
    created on demand and released by :meth:`close`.
    """

    def __init__(
        self,
        net: Net,
        *,
        executors: Mapping[str, Executor],
        humans: Mapping[str, HumanPolicy],
        hooks: Mapping[str, Hook],
        egress_guard: EgressGuard,
        guarded: frozenset[str],
        emitter: AuditEmitter,
        counters: Counters,
        max_workers: int,
        output_guard: OutputGuard | None = None,
        keeper: Callable[[str], LeaseKeeper | None] | None = None,
    ) -> None:
        self._net = net
        self._executors = executors
        self._humans = humans
        self._hooks = hooks
        self._egress_guard = egress_guard
        self._guarded = guarded
        self._emitter = emitter
        self._emit = emitter.emit
        self._hasher = emitter.hasher
        self._counters = counters
        self._max_workers = max(1, max_workers)
        self._output_guard = output_guard
        self._keeper = keeper
        self._pool: ThreadPoolExecutor | None = None
        self._pool_lock = threading.Lock()
        self._busy = 0
        counters.add("batch_pool_workers", self._max_workers)

    # -- lifecycle -------------------------------------------------------------------

    def _batch_pool(self) -> ThreadPoolExecutor:
        """Thread pool shared by the batch steps of every run."""
        with self._pool_lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(
                    max_workers=self._max_workers, thread_name_prefix="petri-batch"
                )
            return self._pool

    def close(self) -> None:
        """Release the thread pool (recreated on demand by a later step)."""
        with self._pool_lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=True)

    # -- step ------------------------------------------------------------------------

    def batch_step(self, state: RunState, batch: tuple[Transition, ...]) -> None:
        """Execution step: trace, play the batch, then apply the outcomes in order."""
        for representative in batch:
            state.marking = consume(state.marking, representative.pre)
        budgets = self._allocate_calls(state, batch)
        # "No processing without trace": the start of each execution (executor or
        # reviewer) is traced BEFORE the call; if the audit fails, nothing is executed.
        for transition, budget in zip(batch, budgets, strict=True):
            if self._will_call(transition, budget):
                self._trace_start(state, transition, budget)
        if len(batch) == 1:
            outcomes = [self._play(state, batch[0], budgets[0])]
        else:  # only independent executors: parallel execution, on the shared pool (m3)
            pool = self._batch_pool()
            submitted = time.perf_counter()
            futures = [
                pool.submit(self._pooled, submitted, state, t, b)
                for t, b in zip(batch, budgets, strict=True)
            ]
            outcomes = [future.result() for future in futures]
        for outcome in outcomes:
            if outcome.effects:
                self._trace_effects(state, outcome)
        paused = [o for o in outcomes if o.pause is not None]
        if paused:
            self._pause(state, outcomes, paused)
        fatal = [o for o in outcomes if o.failed and not o.representative.on_failure]
        if fatal:
            self._stop(state, outcomes, fatal)
        for outcome in outcomes:
            self.commit(state, outcome)

    def _pooled(
        self, submitted: float, state: RunState, transition: Transition, budget: int
    ) -> Execution:
        """``_play`` on the shared pool, measuring its saturation (0.7.0, ``stats``)."""
        waited_ms = (time.perf_counter() - submitted) * 1000
        counters = self._counters
        counters.count("batch_pool_tasks")
        if waited_ms >= 1:  # no free worker: the execution waited for one
            counters.count("batch_pool_waits")
            counters.add("batch_pool_wait_ms", round(waited_ms))
        with self._pool_lock:
            self._busy += 1
            busy = self._busy
        counters.peak("batch_pool_peak", busy)
        try:
            return self._play(state, transition, budget)
        finally:
            with self._pool_lock:
                self._busy -= 1

    def _trace_start(self, state: RunState, transition: Transition, budget: int) -> None:
        self._emit(
            state,
            EXECUTION_STARTED,
            transition=transition.name,
            extra={
                "kind": str(transition.kind),
                **(
                    {"budget": budget}
                    if transition.kind is Kind.EXECUTE
                    else {"reviewer": transition.reviewer}
                ),
            },
        )

    def _stop(self, state: RunState, outcomes: list[Execution], fatal: list[Execution]) -> None:
        """Fatal failure in a batch: trace everything, then raise :class:`RunError`.

        0.6.0 (RevueCode M6): every execution of the batch really ran: the successes are
        committed (traced, hooks run) and each fatal failure is traced BEFORE the run
        stops. No checkpoint is written: resume replays the step (at least once).
        """
        for outcome in outcomes:
            if any(outcome is f for f in fatal):
                self._trace_failure(state, outcome, fatal=True)
            else:
                self.commit(state, outcome)
        first = fatal[0]
        self._counters.count("fatal_failures")
        _LOG.error(
            "run %s: %s failed without on_failure (%s): run stopped",
            state.run_id,
            first.representative.name,
            first.error_type,
        )
        raise RunError(
            f"{first.representative.name}: failure without on_failure ({first.error_type})"
        )

    def _trace_effects(self, state: RunState, outcome: Execution) -> None:
        """One ``effect`` event for the effects of an execution (ADR 0004), key fingerprinted."""
        effects: list[dict[str, Any]] = []
        for entry in outcome.effects:
            if not entry["path"] and "state" not in entry:
                continue  # nothing was read or written (refused before the first write)
            item = {
                "key_hash": self._hasher.fingerprint_text(entry["key"]),
                "path": list(entry["path"]),
                "state": entry.get("state"),
                "attempt": entry.get("attempt"),
                "token": entry.get("token"),
            }
            for name in ("error_type", "resolved_by", "decision"):
                if name in entry:
                    item[name] = entry[name]
            effects.append(item)
        if effects:
            self._emit(
                state,
                EFFECT,
                transition=outcome.representative.name,
                reason=effects[-1]["state"],
                extra={"effects": effects},
            )

    def _pause(self, state: RunState, outcomes: list[Execution], paused: list[Execution]) -> None:
        """An effect awaits a human: trace the batch, then raise :class:`EffectReviewRequired`.

        Like :meth:`_stop`, the other executions of the batch are committed and traced; no
        checkpoint is written: resume replays the step, and the effect store answers for
        the effects already done (ADR 0004).
        """
        for outcome in outcomes:
            if outcome.pause is not None:
                continue
            if outcome.failed and not outcome.representative.on_failure:
                self._trace_failure(state, outcome, fatal=True)
            else:
                self.commit(state, outcome)
        keys = tuple(key for o in paused if o.pause is not None for key in o.pause.keys)
        first = paused[0].pause
        _LOG.warning("run %s: paused, %d effect(s) await a human decision", state.run_id, len(keys))
        if len(paused) == 1 and first is not None:
            raise EffectReviewRequired(str(first), keys)
        raise EffectReviewRequired(
            f"run {state.run_id!r} paused: effects {list(keys)} have unknown outcomes and "
            "await a human decision; nothing was sent again. Resolve them with "
            "'petri-decide effects resolve', then resume the run",
            keys,
        )

    @staticmethod
    def _will_call(transition: Transition, budget: int) -> bool:
        """True if playing the transition calls external code (executor, reviewer)."""
        if transition.kind is Kind.APPROVE:
            return True
        return transition.kind is Kind.EXECUTE and not (budget == 0 and transition.max_calls > 0)

    def _allocate_calls(self, state: RunState, batch: tuple[Transition, ...]) -> list[int]:
        """Call budget of each execution of the batch.

        The transition's ``max_calls``, within what remains of ``net.max_calls`` (in the
        order of the batch).
        """
        net = self._net
        remaining = None if net.max_calls is None else net.max_calls - state.calls
        budgets: list[int] = []
        for transition in batch:
            budget = transition.max_calls if transition.kind is Kind.EXECUTE else 0
            if remaining is not None:
                budget = max(0, min(budget, remaining))
                remaining -= budget
            budgets.append(budget)
        return budgets

    # -- play (does not modify the state: runnable in parallel) --------------------

    def _play(self, state: RunState, transition: Transition, budget: int) -> Execution:
        """Play a batch representative; does not modify the state (runnable in parallel)."""
        keeper = None if self._keeper is None else self._keeper(state.run_id)
        if keeper is not None and transition.kind in (Kind.APPROVE, Kind.EXECUTE):
            keeper.check()  # lease lost: no call, the run stops (ADR 0003)
        if transition.kind is Kind.APPROVE:
            return self._review(state, transition)
        if transition.kind is not Kind.EXECUTE:
            return Execution(transition, transition.name)
        if transition.executor is None:  # loader invariant, kept under python -O
            raise RunError(f"{transition.name}: execution without executor")
        if budget == 0 and transition.max_calls > 0:  # run budget exhausted: no call
            return _failure(
                transition,
                BudgetExceeded.__name__,
                f"run call budget exhausted (net.max_calls = {self._net.max_calls}): "
                "executor not called",
            )
        return self._execute(state, transition, transition.executor, budget, keeper)

    def _review(self, state: RunState, transition: Transition) -> Execution:
        view, _ = state.task.view(transition.name, 0)
        if transition.reviewer is None or transition.reject is None:  # loader invariant
            raise RunError(f"{transition.name}: review without reviewer or reject")
        try:
            approved = bool(self._humans[transition.reviewer](view))
        except Exception as exc:  # noqa: BLE001 (traced failure, see M6)
            return _failure(
                transition, type(exc).__name__, f"reviewer {transition.reviewer!r}: {exc}"
            )
        return Execution(
            transition, transition.name if approved else transition.reject, approved=approved
        )

    def _execute(
        self,
        state: RunState,
        transition: Transition,
        name: str,
        budget: int,
        keeper: LeaseKeeper | None = None,
    ) -> Execution:
        executor = self._executors[name]
        # Completed executions of this transition (success or business outcome; a failure
        # takes on_failure and does not count): stable across retries and resumptions.
        completed = {transition.name, *transition.outcomes.values()}
        occurrence = sum(fired in completed for fired in state.path)
        view, counter = state.task.view(
            transition.name, budget, occurrence, *_lease_arguments(keeper)
        )
        if name in self._guarded:
            flags = egress_flags(self._egress_guard, executor, view)
            if flags:
                return self._egress_blocked(state, transition, name, flags)
        started = time.perf_counter()
        try:
            output = executor(view)
            outcome, chosen, output = _business_outcome(transition, output)
            _check_output(output)
            if not outcome and transition.require_output and _empty(output):
                raise ExecutionError("empty output (require_output: true)")
            if self._output_guard is not None:
                chosen, output, action = self._output_guard.apply(transition, chosen, output)
                if action != "kept":
                    self._counters.count(f"output_{action}")
            return Execution(
                transition,
                chosen,
                output=output,
                calls=counter.used,
                latency_ms=(time.perf_counter() - started) * 1000,
                effects=tuple(view._effects or ()),
            )
        except EffectReviewRequired as exc:  # the run pauses, not an on_failure (ADR 0004)
            failure = _failure(transition, type(exc).__name__, str(exc), calls=counter.used)
            return dataclasses.replace(failure, effects=tuple(view._effects or ()), pause=exc)
        except Exception as exc:
            if isinstance(exc, ReceiptError):
                # An unreadable effect record or list of begun effects is a store integrity
                # error, not a business failure: the run stops for an operator (ADR 0004).
                raise
            failure = _failure(
                transition,
                type(exc).__name__,
                str(exc),
                calls=counter.used,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
            return dataclasses.replace(failure, effects=tuple(view._effects or ()))

    def _egress_blocked(
        self, state: RunState, transition: Transition, name: str, flags: tuple[str, ...]
    ) -> Execution:
        self._counters.count("egress_blocked")
        _LOG.warning(
            "run %s: %s: egress guard blocked the call to the LLM executor %s "
            "(flags %s); nothing was sent",
            state.run_id,
            transition.name,
            name,
            ",".join(flags),
        )
        return _failure(
            transition,
            EgressBlocked.__name__,
            f"egress guard: flag(s) {list(flags)} raised on the content for the "
            f"LLM executor {name!r}: nothing was sent",
        )

    # -- commit ----------------------------------------------------------------------

    def _trace_failure(self, state: RunState, outcome: Execution, *, fatal: bool = False) -> None:
        """Record a failed execution: task error, ``execution_failed`` event, log, counter."""
        name = outcome.representative.name
        state.last_failure = name
        message = outcome.error_message or ""
        if self._output_guard is not None:  # no personal data or secret kept (0.7.0)
            message = self._output_guard.message(message)
        state.task.errors.append(f"{name}: {outcome.error_type}: {message}")
        self._counters.count("execution_failures")
        _LOG.warning(
            "run %s: %s failed (%s)%s",
            state.run_id,
            name,
            outcome.error_type,
            "" if fatal else f", continuing with {outcome.chosen}",
        )
        self._emit(
            state,
            EXECUTION_FAILED,
            transition=name,
            error_type=outcome.error_type,
            error_hash=self._hasher.fingerprint_text(outcome.error_message or ""),
            calls=outcome.calls,
            latency_ms=outcome.latency_ms,
            extra={"fatal": True} if fatal else {},
        )

    def commit(self, state: RunState, outcome: Execution) -> None:
        """Apply an outcome to the net and the task, trace, then run the hook."""
        chosen = self._net.transitions[outcome.chosen]
        representative = outcome.representative
        state.marking = produce(state.marking, chosen.post)
        state.path.append(chosen.name)
        state.fires += 1
        state.calls += outcome.calls
        if outcome.failed:
            self._trace_failure(state, outcome)
        elif representative.kind is Kind.EXECUTE:
            self._store_output(state, representative, outcome.output)
        if outcome.approved is not None:
            self._emit(
                state,
                HUMAN_REVIEW,
                transition=representative.name,
                reason="approved" if outcome.approved else "rejected",
                extra={"reviewer": representative.reviewer},
            )
        self._trace_fired(state, outcome, chosen)
        max_calls = self._net.max_calls
        if max_calls is not None and state.calls > max_calls:
            # An executor made more calls than its budget (counted afterwards): the run is
            # stopped before any new call.
            raise RunError(
                f"net.max_calls ({max_calls}) exceeded: {state.calls} calls "
                f"({outcome.calls} of them by {representative.name}, beyond its budget)"
            )
        if chosen.hook:
            self._run_hook(state, chosen, chosen.hook)

    @staticmethod
    def _store_output(state: RunState, representative: Transition, output: Any) -> None:
        task = state.task
        state.last_failure = None
        task.output = output
        task.outputs[representative.name] = output
        if representative.store:
            task.data[representative.store] = output

    def _trace_fired(self, state: RunState, outcome: Execution, chosen: Transition) -> None:
        representative = outcome.representative
        executed = representative.kind is Kind.EXECUTE
        output_hash = None
        unhashable: dict[str, Any] = {}
        if executed and not outcome.failed:
            try:
                output_hash = self._hasher.fingerprint_value(outcome.output)
            except TypeError:  # output without canonical form: reported, no fake hash
                unhashable = {"output_unhashable": type(outcome.output).__name__}
        self._emit(
            state,
            FIRED,
            transition=chosen.name,
            output_hash=output_hash,
            calls=outcome.calls if executed else None,
            latency_ms=outcome.latency_ms if executed else None,
            extra={
                "kind": str(chosen.kind),
                **({"from": representative.name} if chosen is not representative else {}),
                **unhashable,
            },
        )

    def _run_hook(self, state: RunState, chosen: Transition, hook: str) -> None:
        try:
            self._hooks[hook](state.task)
        except Exception as exc:  # noqa: BLE001 (hook: the run continues, the failure is traced)
            state.task.errors.append(f"{chosen.name}: hook {hook}: {type(exc).__name__}: {exc}")
            self._counters.count("hook_failures")
            _LOG.warning(
                "run %s: %s: hook %s failed (%s), the run continues",
                state.run_id,
                chosen.name,
                hook,
                type(exc).__name__,
            )
            self._emit(
                state,
                HOOK_FAILED,
                transition=chosen.name,
                error_type=type(exc).__name__,
                error_hash=self._hasher.fingerprint_text(str(exc)),
                extra={"hook": hook},
            )


def _check_output(output: Any) -> None:
    """Refuse an awaitable, a non-finite float or a too deep output (``on_failure``).

    An awaitable (an ``async def`` called synchronously) was kept as a successful output
    and its coroutine never ran (0.8.0, B1). Since the 0.8.0 reviews (R8-3), the whole
    output is walked: an awaitable nested in a dict (key or value), a list, a tuple or a
    set is refused too, and every coroutine found is closed (no "never awaited" warning);
    since 0.8.1 (external audit of 0.8.0), also inside the fields of a dataclass or a
    Pydantic model. A ``NaN`` or an infinity, even nested, **dict keys included** (0.8.1),
    has no JSON form: it raised a raw ``ValueError`` out of ``run()`` when the output was
    fingerprinted. An output nested deeper than :data:`MAX_NESTING` levels (0.8.1) has no
    fingerprint nor checkpoint form: it raised a raw ``TypeError`` or ``RecursionError``
    out of ``run()``. A value without canonical form for another reason (cyclic, opaque
    object) is not concerned: it is kept and reported unhashable, as before.

    The walk is iterative (no recursion limit) and visits each container once.
    """
    found, non_finite = _inspect_output(output)
    if found:
        for value in found:
            if inspect.iscoroutine(value):
                value.close()
        kinds = ", ".join(sorted({type(value).__name__ for value in found}))
        where = "" if found[0] is output else " nested in its output"
        raise ExecutionError(
            f"executor returned an awaitable ({kinds}){where}: executors are "
            "synchronous, it was not awaited (async def executor?)"
        )
    if non_finite:
        raise ExecutionError(_NON_FINITE)
    try:
        form = canonical(output)
    except NestedTooDeep:
        raise ExecutionError(
            f"output nested deeper than {MAX_NESTING} levels: it has no fingerprint nor "
            "checkpoint form"
        ) from None
    except TypeError:
        return
    if _non_finite(form):
        raise ExecutionError(_NON_FINITE)


_NON_FINITE = "output holds a non-finite float (NaN or infinity, value or key): no JSON form"


def check_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of the run ``data``; refused if nested deeper than :data:`MAX_NESTING` (0.8.1).

    It raised a raw ``RecursionError`` (or ``TypeError`` with a checkpoint store) out of
    ``run()``; it is now a clear ``TypeError`` before anything starts. A ``data`` without
    canonical form for another reason (an opaque object) is left to the usual checks.

    Raises:
        TypeError: ``data`` nested deeper than :data:`MAX_NESTING` levels.
    """
    try:
        canonical(data)
    except NestedTooDeep:
        raise TypeError(
            f"data nested deeper than {MAX_NESTING} levels: it has no fingerprint nor "
            "checkpoint form"
        ) from None
    except (TypeError, ValueError):
        pass
    return dict(data)


def _children(value: Any) -> Iterator[Any] | None:
    """The values held by a container (dict keys and values, items, fields), or ``None``."""
    if isinstance(value, Mapping):
        return itertools.chain(value.keys(), value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return iter(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return (getattr(value, f.name, None) for f in dataclasses.fields(value))
    fields = getattr(type(value), "__pydantic_fields__", None)  # Pydantic v2 model
    if isinstance(fields, Mapping) and not isinstance(value, type):
        return (getattr(value, name, None) for name in fields)
    return None


def _inspect_output(output: Any) -> tuple[list[Any], bool]:
    """Awaitables in ``output`` and whether it holds a non-finite float, nested included.

    Awaitables: coroutines, futures, async generators. Non-finite: a ``NaN`` or an
    infinity, as a value or as a dict key. Dict keys and values, lists, tuples, sets,
    frozensets and the fields of dataclasses and Pydantic models are walked, iteratively;
    a cycle is visited once.
    """
    found: list[Any] = []
    non_finite = False
    seen: set[int] = set()
    stack = [output]
    while stack:
        value = stack.pop()
        if isinstance(value, float):
            non_finite = non_finite or not math.isfinite(value)
            continue
        if inspect.isawaitable(value) or inspect.isasyncgen(value):
            found.append(value)
            continue
        if isinstance(value, (str, bytes, int)) or value is None or id(value) in seen:
            continue
        children = _children(value)
        if children is None:
            continue
        seen.add(id(value))
        stack.extend(children)
    return found, non_finite


def _non_finite(form: Any) -> bool:
    """A canonical (JSON, acyclic) form holds a ``NaN`` or an infinity."""
    stack = [form]
    while stack:
        value = stack.pop()
        if isinstance(value, float):
            if not math.isfinite(value):
                return True
        elif isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return False


def _empty(output: Any) -> bool:
    """``None``, blank text or an empty container: no output (``require_output``, 0.7.0)."""
    if output is None:
        return True
    if isinstance(output, str):
        return not output.strip()
    if isinstance(output, (Mapping, list, tuple, set, frozenset)):
        return len(output) == 0
    return False


def _failure(
    transition: Transition,
    error_type: str,
    message: str,
    *,
    calls: int = 0,
    latency_ms: float = 0.0,
) -> Execution:
    """Failed execution: continues with ``on_failure`` (or stops the run without it)."""
    return Execution(
        transition,
        transition.on_failure or transition.name,
        failed=True,
        error_type=error_type,
        error_message=message,
        calls=calls,
        latency_ms=latency_ms,
    )
