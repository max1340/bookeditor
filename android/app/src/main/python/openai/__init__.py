# -*- coding: utf-8 -*-
"""Замена пакета ``openai`` для Android: только то, чем пользуется движок, поверх httpx.

Настоящий пакет требует pydantic-core и jiter, а сборок под Android для них нет.
Настольная версия этот модуль не видит: он лежит в Python-источниках Android-приложения.

Повторяется поведение оригинала, на которое опирается движок: классы ошибок, ``status_code``,
``response`` (Retry-After), текст ``Error code: 400 - {...}``, отсутствие ``choices`` у потока.
"""

from __future__ import annotations

import json
from typing import Any, Iterator

import httpx

__all__ = [
    "OpenAI", "APIError", "APIConnectionError", "APITimeoutError", "APIStatusError",
    "AuthenticationError", "PermissionDeniedError", "RateLimitError",
]

_CONNECT_TIMEOUT = 15.0


class APIError(Exception):
    """Базовая ошибка API. ``code`` приходит из тела ответа (OpenRouter кладёт туда HTTP-код)."""

    def __init__(self, message: str, request: httpx.Request | None = None, *, body: Any = None):
        super().__init__(message)
        self.message = message
        self.request = request
        self.body = body
        self.code = body.get("code") if isinstance(body, dict) else None


class APIConnectionError(APIError):
    def __init__(self, *, message: str = "Connection error.", request: httpx.Request | None = None):
        super().__init__(message, request)


class APITimeoutError(APIConnectionError):
    def __init__(self, request: httpx.Request | None = None):
        super().__init__(message="Request timed out.", request=request)


class APIStatusError(APIError):
    def __init__(self, message: str, *, response: httpx.Response, body: Any = None):
        super().__init__(message, response.request, body=body)
        self.response = response
        self.status_code = response.status_code


class AuthenticationError(APIStatusError):
    pass


class PermissionDeniedError(APIStatusError):
    pass


class RateLimitError(APIStatusError):
    pass


_STATUS_ERRORS = {401: AuthenticationError, 403: PermissionDeniedError, 429: RateLimitError}


class _Obj:
    """JSON-объект с доступом через точку; отсутствующее поле — ``None``, как у моделей SDK."""

    def __init__(self, data: dict):
        self.__dict__.update({str(k): _wrap(v) for k, v in data.items()})

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return None


def _wrap(value: Any) -> Any:
    if isinstance(value, dict):
        return _Obj(value)
    if isinstance(value, list):
        return [_wrap(v) for v in value]
    return value


def _status_error(response: httpx.Response) -> APIStatusError:
    text = response.text
    try:
        data = json.loads(text)
        message = f"Error code: {response.status_code} - {data}"
    except ValueError:
        data = None
        message = text.strip() or f"Error code: {response.status_code}"
    body = data.get("error", data) if isinstance(data, dict) else data
    cls = _STATUS_ERRORS.get(response.status_code, APIStatusError)
    return cls(message, response=response, body=body)


class Stream:
    """Поток ответа (SSE). Поля ``choices`` нет намеренно: по нему движок отличает обычный ответ."""

    def __init__(self, response: httpx.Response):
        self.response = response

    def __iter__(self) -> Iterator[_Obj]:
        try:
            for data in self._events():
                if data.startswith("[DONE]"):
                    return
                payload = json.loads(data)
                error = payload.get("error") if isinstance(payload, dict) else None
                if error:
                    text = error.get("message") if isinstance(error, dict) else None
                    raise APIError(
                        str(text or "An error occurred during streaming"),
                        self.response.request,
                        body=error,
                    )
                yield _wrap(payload)
        finally:
            self.close()

    def _events(self) -> Iterator[str]:
        parts: list[str] = []
        for line in self.response.iter_lines():
            if line.startswith("data:"):
                chunk = line[5:]
                parts.append(chunk[1:] if chunk.startswith(" ") else chunk)
            elif not line and parts:
                yield "\n".join(parts)
                parts = []
        if parts:
            yield "\n".join(parts)

    def close(self) -> None:
        self.response.close()

    def __enter__(self) -> "Stream":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class _Completions:
    def __init__(self, client: "OpenAI"):
        self._client = client

    def create(self, *, extra_body: dict | None = None, stream: bool = False, **params):
        body = {**params, **(extra_body or {})}
        if stream:
            body["stream"] = True
            return Stream(self._client._send("POST", "chat/completions", body, stream=True))
        return _wrap(self._client._send("POST", "chat/completions", body).json())


class _Chat:
    def __init__(self, client: "OpenAI"):
        self.completions = _Completions(client)


class _Models:
    def __init__(self, client: "OpenAI"):
        self._client = client

    def list(self):
        return _wrap(self._client._send("GET", "models").json())


class OpenAI:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout: float | None = 600.0,
        max_retries: int = 0,  # повторами управляет движок
        http_client: httpx.Client | None = None,
        default_headers: dict | None = None,
    ):
        self.base_url = httpx.URL(str(base_url).rstrip("/") + "/")
        self.api_key = api_key
        self.timeout = timeout
        self._http = http_client or httpx.Client(follow_redirects=True)
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            **(default_headers or {}),
        }
        self.chat = _Chat(self)
        self.models = _Models(self)

    def _send(self, method: str, path: str, body: dict | None = None, *, stream: bool = False) -> httpx.Response:
        limit = float(self.timeout) if self.timeout else None
        connect = min(_CONNECT_TIMEOUT, limit) if limit else _CONNECT_TIMEOUT
        request = self._http.build_request(
            method,
            self.base_url.join(path),
            json=body,
            headers=self._headers,
            timeout=httpx.Timeout(limit, connect=connect),
        )
        try:
            response = self._http.send(request, stream=stream)
            if response.is_success:
                return response
            if stream:
                response.read()
        except httpx.TimeoutException as exc:
            raise APITimeoutError(request) from exc
        except httpx.TransportError as exc:
            raise APIConnectionError(request=request) from exc
        finally_error = _status_error(response)
        response.close()
        raise finally_error

    def close(self) -> None:
        self._http.close()
