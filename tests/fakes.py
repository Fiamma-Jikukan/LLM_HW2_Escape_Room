"""A stand-in for the OpenAI client that replays scripted model responses, so agent tests run offline."""

from __future__ import annotations

import json
from itertools import count
from types import SimpleNamespace
from typing import Any

_ids = count(1)


def tool_call(name: str, arguments: Any = None) -> SimpleNamespace:
    """A tool call as the SDK returns it. `arguments` may be a dict (encoded to JSON) or a raw string."""
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments or {})
    return SimpleNamespace(id=f"call_{next(_ids)}", type="function", function=SimpleNamespace(name=name, arguments=raw))


def tools_response(*calls: SimpleNamespace, content: str = "") -> SimpleNamespace:
    message = SimpleNamespace(content=content, tool_calls=list(calls))
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason="tool_calls", message=message)])


def text_response(text: str) -> SimpleNamespace:
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=message)])


class FakeClient:
    """Returns the scripted responses in order and records every request.

    A script item may also be an exception instance, which is raised for that request, or a callable that gets the
    request kwargs and returns a response (to react to tool results).
    """

    def __init__(self, *script: Any, repeat_last: bool = False):
        self.script = list(script)
        self.repeat_last = repeat_last
        self.requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        if not self.script:
            raise AssertionError("FakeClient ran out of scripted responses")
        item = self.script[0] if (self.repeat_last and len(self.script) == 1) else self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item(kwargs) if callable(item) else item

    def tool_results(self, request_index: int = -1) -> list[dict[str, Any]]:
        """The tool results sent to the model in a recorded request, decoded from JSON."""
        return [json.loads(m["content"]) for m in self.requests[request_index]["messages"] if m["role"] == "tool"]
