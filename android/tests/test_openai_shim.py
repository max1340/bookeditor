# -*- coding: utf-8 -*-
"""Замена openai для Android ведёт себя для движка так же, как настоящий пакет."""

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import openai as real_openai
import pytest

from app.core.formats import fb2 as core
from app.core.pipeline import engine as eng
from conftest import PY_SRC

_spec = importlib.util.spec_from_file_location("openai_android", PY_SRC / "openai" / "__init__.py")
shim = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shim)

USAGE = {
    "prompt_tokens": 120, "completion_tokens": 9, "cost": 0.00042,
    "prompt_tokens_details": {"cached_tokens": 20},
    "completion_tokens_details": {"reasoning_tokens": 0},
}


def _sse(*chunks):
    lines = [": OPENROUTER PROCESSING\n\n"]
    lines += [f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks]
    return "".join(lines) + "data: [DONE]\n\n"


def _delta(text, finish=None):
    return {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}]}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, status, body, ctype="application/json", headers=()):
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, None))
        self._reply(200, json.dumps({"object": "list", "data": [{"id": "b"}, {"id": "a"}]}))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        model = body["model"]
        if model.startswith("err"):
            code = int(model[3:])
            headers = [("Retry-After", "7")] if code == 429 else []
            self._reply(code, json.dumps({"error": {"message": "нет", "code": code}}), headers=headers)
        elif model == "mid-stream-error":
            self._reply(200, _sse(_delta("{"), {"error": {"code": 429, "message": "limit"}}), "text/event-stream")
        elif body.get("stream"):
            text = '{"edits": [{"i": 1, "t": "Тише — сказал он"}]}'
            self._reply(200, _sse(
                _delta(text[:15]), _delta(text[15:]), _delta("", "stop"), {"choices": [], "usage": USAGE},
            ), "text/event-stream")
        else:
            self._reply(200, json.dumps({
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "{}"}, "finish_reason": "stop"}],
                "usage": USAGE,
            }))


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.seen = []
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture(params=["real", "shim"])
def api(request):
    return real_openai if request.param == "real" else shim


def _client(api, server, **kw):
    return api.OpenAI(
        base_url=f"http://127.0.0.1:{server.server_port}/v1", api_key="k", timeout=5.0, max_retries=0, **kw
    )


def _ask(client, model, **kw):
    return client.chat.completions.create(model=model, messages=[{"role": "user", "content": "x"}], **kw)


def test_plain_answer_and_request_body(api, server):
    client = _client(api, server, default_headers={"X-Title": "T"})
    resp = _ask(client, "m", temperature=0.0, max_tokens=5, extra_body={"plugins": [{"id": "web"}]})
    assert resp.choices[0].message.content == "{}"
    assert resp.choices[0].finish_reason == "stop"
    assert eng.FB2RepairEngineV2._extract_usage_counts(resp.usage) == (120, 9, 20, 0)
    assert eng.FB2RepairEngineV2._extract_usage_cost(resp.usage) == 0.00042
    path, headers, body = server.seen[-1]
    assert path == "/v1/chat/completions"
    assert headers["authorization"] == "Bearer k" and headers["x-title"] == "T"
    assert body["plugins"] == [{"id": "web"}] and "extra_body" not in body and not body.get("stream")


def test_stream(api, server):
    stream = _ask(_client(api, server), "m", stream=True, stream_options={"include_usage": True})
    assert not hasattr(stream, "choices")
    assert stream.response.headers["content-type"].startswith("text/event-stream")
    chunks = list(stream)
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert json.loads(text)["edits"][0]["t"] == "Тише — сказал он"
    assert chunks[-1].usage.prompt_tokens == 120
    assert server.seen[-1][2]["stream"] is True


def test_models(api, server):
    assert core.FB2RepairEngine().list_models(_client(api, server)) == ["a", "b"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("code,kind", [(401, "auth"), (403, "auth"), (400, "other"), (429, "other"), (500, "other")])
def test_status_errors(api, server, code, kind, stream):
    with pytest.raises(api.APIStatusError) as info:
        _ask(_client(api, server), f"err{code}", stream=stream)
    exc = info.value
    assert eng._http_status_code(exc) == code
    assert core.classify_api_error(exc)[0] == kind
    assert str(exc).startswith(f"Error code: {code} - ") and "нет" in str(exc)
    assert eng.is_transient_network_error(exc) is (code in (429, 500))
    assert eng.retry_after_seconds(exc) == (7.0 if code == 429 else None)


def test_error_inside_stream(api, server):
    with pytest.raises(api.APIError) as info:
        list(_ask(_client(api, server), "mid-stream-error", stream=True))
    assert "limit" in str(info.value)
    if api is shim:  # настоящий пакет теряет числовой код, на телефоне он нужен для паузы по лимиту
        assert eng._http_status_code(info.value) == 429


def test_connection_refused(api):
    client = api.OpenAI(base_url="http://127.0.0.1:9/v1", api_key="k", timeout=2.0, max_retries=0)
    with pytest.raises(api.APIConnectionError) as info:
        _ask(client, "m")
    assert core.classify_api_error(info.value)[0] == "connection"
    assert eng.is_transient_network_error(info.value)


def test_engine_request(api, server, monkeypatch):
    """Полный путь движка: make_client → _ask_llm с потоком, схемой и учётом расхода."""
    monkeypatch.setattr(core, "OpenAI", api.OpenAI)
    engine = eng.FB2RepairEngineV2()
    client = engine.make_client(f"http://127.0.0.1:{server.server_port}/v1", "k", 10, provider_id="custom")
    try:
        data = engine._ask_llm(client, "m", "s", "u", json_schema={
            "type": "object", "properties": {"edits": {"type": "array", "items": {"type": "object"}}},
        })
    finally:
        engine.close()
    assert data["edits"][0]["t"] == "Тише — сказал он"
    assert engine._usage_totals["prompt_tokens"] == 120
