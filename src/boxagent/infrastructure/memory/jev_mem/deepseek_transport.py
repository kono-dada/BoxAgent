"""DeepSeek chat transport for the bundled engine, which uses the standard library."""

import json
import threading
import urllib.request
from dataclasses import dataclass

from .local_extractor import ChatEndpoint, CompletionEndpoint

_MAX_RESPONSE_BYTES = 512 * 1024


@dataclass(frozen=True)
class _Message:
    content: object


@dataclass(frozen=True)
class _Choice:
    message: _Message
    finish_reason: object


@dataclass(frozen=True)
class _Completion:
    choices: list[_Choice]
    usage: object


class DeepSeekSessionTransport:
    def __init__(self, *, api_key: str, base_url: str, timeout: float = 15.0) -> None:
        self._key = api_key
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._timeout = timeout
        self._closed = threading.Event()

    @property
    def chat(self) -> ChatEndpoint:
        return self

    @property
    def completions(self) -> CompletionEndpoint:
        return self

    def close(self) -> None:
        self._closed.set()

    def create(
        self, *, model: str, messages: list[dict[str, str]], temperature: float,
        response_format: dict[str, str], max_tokens: int,
        extra_body: dict[str, object] | None = None,
    ) -> _Completion:
        if self._closed.is_set():
            raise RuntimeError("Session extraction is closed")
        request = urllib.request.Request(
            self._url,
            data=json.dumps({
                **(extra_body or {}), "model": model, "messages": messages,
                "temperature": temperature, "response_format": response_format,
                "max_tokens": max_tokens,
            }).encode(),
            headers={"Authorization": "Bearer " + self._key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            body = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(body) > _MAX_RESPONSE_BYTES:
            raise ValueError("Oversized session extraction response")
        payload: object = json.loads(body)
        if not isinstance(payload, dict) or not isinstance(rows := payload.get("choices"), list):
            raise ValueError("Invalid session extraction response")
        choices = [
            _Choice(_Message(message.get("content")), row.get("finish_reason"))
            for row in rows
            if isinstance(row, dict) and isinstance(message := row.get("message"), dict)
        ]
        return _Completion(choices, payload.get("usage"))
