"""The three tools the model may call, how their calls are validated, and how they run.

The model never passes a game id: each call is bound to the session's game by `ToolContext`, so the model cannot
read or change another game. Before a tool runs, its name and arguments are checked in code (the
OpenAI-compatible endpoint ignores `strict`, so the model's JSON is not guaranteed to follow the schema).
Every call, accepted or rejected, is logged in the `tool_calls` table.

Extra rules for check_answer, enforced here:
- at most one check per player message;
- the answer must be something the player actually wrote in that message, so the model cannot guess for them.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config, db, game

NO_PARAMETERS: dict[str, Any] = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_scene",
            "description": (
                "Get what may be shown at the player's current station: title, location, scene description, "
                "the character there and their persona, the puzzle question, who left the voice message, and "
                "progress counts. It never contains the solution. Call it before describing a new station or "
                "speaking as its character."
            ),
            "parameters": NO_PARAMETERS,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_hint",
            "description": (
                "Release the next hint for the current station and record that it was used. Call it only when "
                "the player asks for a hint or help. Hints are graded: each one is more specific than the last."
            ),
            "parameters": NO_PARAMETERS,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_answer",
            "description": (
                "Check the player's answer to the current puzzle. Call it whenever the player's message proposes "
                "an answer. Pass only the answer part, copied exactly as the player wrote it: if they type "
                "'I think it's shelf 27', pass 'shelf 27'. Do not translate, complete or correct it, do not "
                "call it with your own guesses, and never call it to skip a puzzle. "
                "The result says whether the answer was correct and whether the player moved on; it never "
                "reveals the expected answer."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "answer": {
                        "type": "string",
                        "description": "The player's proposed answer, copied from their message.",
                        "minLength": 1,
                        "maxLength": config.MAX_ANSWER_LENGTH,
                    }
                },
                "required": ["answer"],
                "additionalProperties": False,
            },
        },
    },
]

TOOL_NAMES = frozenset(spec["function"]["name"] for spec in TOOL_SPECS)
_PARAMETERS = {spec["function"]["name"]: spec["function"]["parameters"] for spec in TOOL_SPECS}
_JSON_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict}


class ToolCallError(ValueError):
    """A tool call that must not run. `code` is a short machine-readable reason."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class ToolContext:
    """Everything a tool call is bound to during one player message."""

    game_id: str
    player_message: str
    db_path: Path | str | None = None
    answer_checked: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)


def validate_call(name: str, raw_arguments: str | None) -> dict[str, Any]:
    """Check a tool name and its JSON arguments against the schema. Returns the parsed arguments.

    Raises ToolCallError for an unknown tool, arguments that are not a JSON object, unknown or missing keys,
    wrong types, or strings outside the allowed length.
    """
    if name not in TOOL_NAMES:
        raise ToolCallError("unknown_tool", f"There is no tool named {name!r}. Available: {sorted(TOOL_NAMES)}.")

    text = (raw_arguments or "").strip() or "{}"
    try:
        args = json.loads(text)
    except json.JSONDecodeError:
        raise ToolCallError("invalid_json", "The arguments are not valid JSON.") from None
    if not isinstance(args, dict):
        raise ToolCallError("invalid_arguments", "The arguments must be a JSON object.")

    schema = _PARAMETERS[name]
    properties: dict[str, Any] = schema["properties"]
    extra = set(args) - set(properties)
    if extra:
        raise ToolCallError("unexpected_arguments", f"Unexpected argument(s): {sorted(extra)}.")
    missing = [key for key in schema.get("required", []) if key not in args]
    if missing:
        raise ToolCallError("missing_arguments", f"Missing argument(s): {missing}.")

    for key, value in args.items():
        spec = properties[key]
        expected = _JSON_TYPES[spec["type"]]
        if not isinstance(value, expected) or (spec["type"] != "boolean" and isinstance(value, bool)):
            raise ToolCallError("wrong_type", f"Argument {key!r} must be a {spec['type']}.")
        if spec["type"] == "string":
            stripped = value.strip()
            if len(stripped) < spec.get("minLength", 0):
                raise ToolCallError("empty_argument", f"Argument {key!r} must not be empty.")
            if len(value) > spec.get("maxLength", len(value)):
                raise ToolCallError("argument_too_long", f"Argument {key!r} is longer than {spec['maxLength']} characters.")
    return args


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def answer_is_from_player(answer: str, player_message: str) -> bool:
    """True if the answer appears in the player's message, ignoring case, spaces and punctuation.

    The match is on whole words, so "27" is found in "is it 27?" and in "shelf #27", "164" is found in "1-6-4",
    but "27" is not found in "127".
    """
    target = "".join(_tokens(answer))
    if not target:
        return False
    words = _tokens(player_message)
    for start in range(len(words)):
        joined = ""
        for word in words[start:]:
            joined += word
            if joined == target:
                return True
            if len(joined) >= len(target):
                break
    return False


def _log(ctx: ToolContext, name: str, args: Any, ok: bool, result: dict[str, Any]) -> None:
    ctx.events.append({"tool": name, "arguments": args, "ok": ok, "result": result})
    try:
        with db.connection(ctx.db_path) as conn:
            conn.execute(
                "INSERT INTO tool_calls (game_id, tool, args_json, ok, result_json, ts) VALUES (?, ?, ?, ?, ?, ?)",
                (ctx.game_id, name, json.dumps(args, ensure_ascii=False), int(ok),
                 json.dumps(result, ensure_ascii=False), db.now_iso()),
            )
    except sqlite3.IntegrityError:
        pass  # the game id does not exist, so there is no game to attach the log row to


def run_tool(ctx: ToolContext, name: str, raw_arguments: str | None) -> dict[str, Any]:
    """Validate and run one tool call for the context's game. Always returns a JSON-ready dict, never raises
    for a bad call: errors come back as {"error": code, "message": ...} so the model can recover."""
    logged_args: Any = raw_arguments
    try:
        args = validate_call(name, raw_arguments)
        logged_args = args
        if name == "get_scene":
            result = game.get_scene(ctx.game_id, ctx.db_path)
        elif name == "get_hint":
            result = game.get_hint(ctx.game_id, ctx.db_path)
        else:  # check_answer
            answer = args["answer"]
            if ctx.answer_checked:
                raise ToolCallError("already_checked", "An answer was already checked for this player message.")
            if not answer_is_from_player(answer, ctx.player_message):
                raise ToolCallError(
                    "answer_not_from_player",
                    "check_answer only accepts an answer that the player wrote in their latest message. "
                    "Ask the player for their answer instead of guessing.",
                )
            ctx.answer_checked = True
            result = game.check_answer(ctx.game_id, answer, ctx.db_path)
    except ToolCallError as e:
        result = {"error": e.code, "message": str(e)}
        _log(ctx, name, logged_args, False, result)
        return result
    except game.GameNotFound:
        result = {"error": "game_not_found", "message": "This game does not exist. Start a new game."}
        _log(ctx, name, logged_args, False, result)
        return result
    except ValueError as e:
        result = {"error": "invalid_answer", "message": str(e)}
        _log(ctx, name, logged_args, False, result)
        return result
    _log(ctx, name, logged_args, True, result)
    return result
