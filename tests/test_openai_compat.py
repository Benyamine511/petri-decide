"""OpenAI-compatible executor, tested against a real local HTTP server."""

import json
import threading
from http.server import BaseHTTPRequestHandler

import pytest
from pydantic import BaseModel

from helpers import TEMPLATE
from petri_decide import BudgetExceeded, ExecutionError, OpenAICompatible, Orchestrator, Task
from petri_decide.execution import extract_json
from quiet_server import QuietHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(length))
        self.server.requests.append((self.path, dict(self.headers), body))
        status, payload = self.server.reply(body)
        data = payload if isinstance(payload, str) else json.dumps(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data.encode())

    def log_message(self, *args):
        pass


def answer(content):
    return lambda body: (200, {"choices": [{"message": {"content": content}}]})


@pytest.fixture
def server():
    srv = QuietHTTPServer(("127.0.0.1", 0), Handler)
    srv.requests = []
    srv.reply = answer("bonjour")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    srv.url = f"http://127.0.0.1:{srv.server_port}/v1"
    yield srv
    srv.shutdown()
    srv.server_close()


def view(text="question", errors=(), max_calls=1):
    return Task("r", text, errors=list(errors)).view("t", max_calls)[0]


class Analyse(BaseModel):
    reco: str
    score: float


def test_text_completion_with_key_from_env(server, monkeypatch):
    monkeypatch.setenv("PD_KEY", "sk-123")
    executor = OpenAICompatible("m", base_url=server.url, api_key_env="PD_KEY", system="sys")
    assert executor(view()) == "bonjour"
    path, headers, body = server.requests[0]
    assert path == "/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-123"
    assert body["model"] == "m" and body["temperature"] == 0.0
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert "sk-123" not in repr(executor) and "sk-123" not in str(executor.describe())


def test_no_key_means_no_auth_header(server):
    OpenAICompatible("m", base_url=server.url)(view())
    assert "Authorization" not in server.requests[0][1]


def test_structured_output(server):
    server.reply = answer('```json\n{"reco": "B", "score": 0.9}\n```')
    executor = OpenAICompatible("m", base_url=server.url, output_model=Analyse, json_mode=True)
    assert executor(view()) == Analyse(reco="B", score=0.9)
    body = server.requests[0][2]
    assert body["response_format"] == {"type": "json_object"}
    assert "schema" in body["messages"][0]["content"]


def test_invalid_structured_output_is_an_execution_error(server):
    server.reply = answer('{"reco": "B"}')
    with pytest.raises(ExecutionError, match="score"):
        OpenAICompatible("m", base_url=server.url, output_model=Analyse)(view())
    server.reply = answer("pas de json")
    with pytest.raises(ExecutionError, match="JSON"):
        OpenAICompatible("m", base_url=server.url, output_model=Analyse)(view())


def test_http_error_does_not_leak_the_key(server, monkeypatch):
    monkeypatch.setenv("PD_KEY", "sk-secret")
    server.reply = lambda body: (500, {"error": "boom"})
    with pytest.raises(ExecutionError, match="HTTP 500") as info:
        OpenAICompatible("m", base_url=server.url, api_key_env="PD_KEY")(view())
    assert "500" in str(info.value) and "sk-secret" not in str(info.value)


def test_unreachable_server():
    # Windows retries a refused local connection for about 2 s: the deadline must be longer.
    with pytest.raises(ExecutionError, match="unreachable"):
        OpenAICompatible("m", base_url="http://127.0.0.1:9/v1", timeout=10)(view())


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ("pas du json", "not JSON"),
        ({"choices": []}, "choices"),
        ({"choices": [{"message": {"content": None}}]}, "non-text"),
    ],
)
def test_malformed_server_replies(server, payload, message):
    server.reply = lambda body: (200, payload)
    with pytest.raises(ExecutionError, match=message):
        OpenAICompatible("m", base_url=server.url)(view())


def test_previous_errors_are_sent_back(server):
    OpenAICompatible("m", base_url=server.url)(view(errors=["run_llm: sortie invalide"]))
    user = server.requests[0][2]["messages"][-1]["content"]
    assert "Previous failed attempts" in user and "sortie invalide" in user


def test_zero_budget_makes_no_request(server):
    with pytest.raises(BudgetExceeded, match=r"call budget exceeded \(1 > 0\)"):
        OpenAICompatible("m", base_url=server.url)(view(max_calls=0))
    assert server.requests == []


def test_output_model_must_be_a_basemodel():
    with pytest.raises(TypeError, match="output_type must be a pydantic.BaseModel"):
        OpenAICompatible("m", output_model=dict)


def test_extract_json():
    assert extract_json('Voici :\n{"a": 1}\nVoilà.') == '{"a": 1}'
    assert extract_json('```\n{"a": 1}\n```') == '{"a": 1}'


def test_retry_through_the_network_counts_every_call(server):
    replies = iter(["```json\n{}\n```", '{"reco": "B", "score": 1}'])
    server.reply = lambda body: (200, {"choices": [{"message": {"content": next(replies)}}]})
    llm = OpenAICompatible("m", base_url=server.url, output_model=Analyse)
    result = Orchestrator(TEMPLATE, executors={"llm": llm}).run("Compare A et B et recommande.")
    assert result.path == ("route_llm", "llm_failed", "relaunch", "run_llm", "approve")
    assert result.calls == 2 and len(server.requests) == 2
    assert result.output == Analyse(reco="B", score=1)
