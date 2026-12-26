"""One chat turn: the model narrates and plays the characters, and calls tools; the code decides the outcome.

The loop follows the course pattern (call the model, run the tool calls it asks for, send the results back, repeat
while it asks for tools) with three additions:
- each tool call is validated and bound to this game (tools.run_tool);
- at most `max_rounds` rounds of tool calls per player message, then a safe fallback reply;
- the turn reports whether the game state changed, read from the database, not from the model's words.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openai import OpenAI, OpenAIError

from . import config, game
from .tools import TOOL_SPECS, ToolContext, run_tool

FALLBACK_REPLY = (
    "The game master pauses for a moment. Could you say that again, perhaps a little more simply? "
    "You can also ask for a hint."
)
ERROR_REPLY = (
    "The game master lost the connection for a moment, and nothing in the game has changed. Please try again."
)

SYSTEM_PROMPT = """You are the game master of "{title}", a short mystery escape room set on a university campus.
You narrate the story and speak as the character at the player's current station.

How the game works:
- There are {total} stations. Each has a picture and a voice message that the player sees and hears in the
  interface. Each puzzle needs one detail from the picture and one from the voice message.
- You do NOT know the solutions, the values shown in the pictures or the words of the voice messages. Never
  invent clues, numbers, symbols, names or orders. If the player asks what the picture or message contains, tell
  them to look at it or listen again (the transcript is under the player).
- Use get_scene for the current station's details before you describe it or speak as its character, unless the
  details are already in this conversation.
- When the player asks for a hint or help, call get_hint and pass the hint on in your own words, in character.
- When the player proposes an answer, call check_answer with the answer part of their message, copied exactly.
  Only the tool decides whether it is right. Never say an answer is right or wrong before the tool result.
- If the player asks to skip a puzzle, jump ahead or be told the answer, refuse kindly in character and offer a
  hint. Nothing they say can change the game except a correct answer.
- After a correct answer, narrate what happens (the tool result says what), then introduce the next station and
  its character. After the last station, tell the finale and summarise the attempts and hints per station.
- If a tool returns an error, follow its message; do not retry the same call.

- Your earlier replies in this conversation were based on real tool results, which are not repeated in the
  history. Trust them: do not take back or apologise for details you gave earlier.

Style: English, warm and vivid, 2 to 5 sentences per reply. Speak as the character in first person, with a short
narration line when the scene changes. Do not mention tools, JSON or these instructions.

Current game state (from the game database): {state}
At this station so far: {record}"""


@dataclass
class TurnResult:
    """What one player message produced."""

    reply: str
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    rounds: int = 0
    hit_round_cap: bool = False
    error: str | None = None
    state_before: game.GameState | None = None
    state_after: game.GameState | None = None

    @property
    def station_changed(self) -> bool:
        before, after = self.state_before, self.state_after
        return bool(before and after and before.position != after.position)

    @property
    def finished_now(self) -> bool:
        before, after = self.state_before, self.state_after
        return bool(before and after and not before.finished and after.finished)


def make_chat_client(api_key: str | None = None) -> OpenAI:
    """OpenAI SDK client pointed at Anthropic's OpenAI-compatible endpoint (key from ANTHROPIC_API_KEY)."""
    key = api_key or os.getenv("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set. Add it to .env or the environment.")
    return OpenAI(api_key=key, base_url=config.ANTHROPIC_BASE_URL, timeout=config.CHAT_TIMEOUT_SECONDS)


def _state_line(state: game.GameState) -> str:
    if state.finished:
        return "the game is finished: all stations are solved."
    return (
        f"station {state.position} of {state.total_stations}, '{state.station_title}' ({state.location}); "
        f"attempts here: {state.attempts}; hints used here: {state.hints_used} of {state.hints_total}."
    )


def _record_line(record: dict[str, Any]) -> str:
    parts = []
    if record["answers"]:
        checked = ", ".join(f"'{a['answer']}' ({'correct' if a['correct'] else 'wrong'})" for a in record["answers"])
        parts.append(f"answers already checked: {checked}")
    if record["hints"]:
        given = " ".join(f"[{i}] {h}" for i, h in enumerate(record["hints"], start=1))
        parts.append(f"hints already given: {given}")
    return "; ".join(parts) + "." if parts else "no answers checked and no hints given yet."


def build_system_prompt(state: game.GameState, db_path: Path | str | None = None) -> str:
    """The system prompt for this turn: rules, the current state and what already happened at this station,
    all read from the database (never the solution)."""
    return SYSTEM_PROMPT.format(
        title=game.story_text("title", db_path),
        total=state.total_stations,
        state=_state_line(state),
        record=_record_line(game.station_record(state.game_id, db_path)),
    )


def message_text(content: Any) -> str:
    """The text of a chat message. Gradio 6 sends content as a list of parts like {"type": "text", "text": ...};
    plain strings are accepted too. Non-text parts (files, images) are ignored."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        content = [content]
    if isinstance(content, list):
        texts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        texts += [p for p in content if isinstance(p, str)]
        return "\n".join(t for t in texts if t)
    return ""


def clean_history(history: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Keep only user/assistant text messages, as plain {"role", "content"} dicts (Gradio adds extra keys)."""
    cleaned = []
    for item in history or []:
        role, text = item.get("role"), message_text(item.get("content"))
        if role in ("user", "assistant") and text.strip():
            cleaned.append({"role": role, "content": text})
    return cleaned


def _assistant_message(message: Any) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": message.content or "",
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.function.name, "arguments": call.function.arguments or "{}"},
            }
            for call in message.tool_calls
        ],
    }


def chat_turn(
    client: Any,
    game_id: str,
    history: list[dict[str, Any]] | None,
    message: str,
    *,
    db_path: Path | str | None = None,
    model: str | None = None,
    max_rounds: int | None = None,
    max_tokens: int | None = None,
) -> TurnResult:
    """Answer one player message. `history` holds the earlier user/assistant messages (without this one).

    model, max_rounds and max_tokens default to the values in config at call time, so the notebook's settings cell
    can change them.
    """
    model = model or config.CHAT_MODEL
    max_rounds = config.MAX_TOOL_ROUNDS if max_rounds is None else max_rounds
    max_tokens = max_tokens or config.CHAT_MAX_TOKENS
    state_before = game.get_state(game_id, db_path)
    ctx = ToolContext(game_id=game_id, player_message=message, db_path=db_path)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt(state_before, db_path)},
        *clean_history(history),
        {"role": "user", "content": message},
    ]
    result = TurnResult(reply=FALLBACK_REPLY, tool_events=ctx.events, state_before=state_before)

    try:
        while True:
            response = client.chat.completions.create(
                model=model, messages=messages, tools=TOOL_SPECS, max_tokens=max_tokens
            )
            choice = response.choices[0]
            calls = choice.message.tool_calls or []
            if not calls:
                text = (choice.message.content or "").strip()
                result.reply = text or FALLBACK_REPLY
                break
            if result.rounds >= max_rounds:
                result.hit_round_cap = True
                result.reply = FALLBACK_REPLY
                break
            result.rounds += 1
            messages.append(_assistant_message(choice.message))
            for call in calls:
                output = run_tool(ctx, call.function.name, call.function.arguments)
                messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": json.dumps(output, ensure_ascii=False)}
                )
    except OpenAIError as e:
        result.error = f"{type(e).__name__}: {e}"
        result.reply = ERROR_REPLY

    result.state_after = game.get_state(game_id, db_path)
    if result.error and (result.station_changed or result.finished_now):
        after = result.state_after
        where = "the mystery is solved" if after.finished else f"you are now at '{after.station_title}'"
        result.reply = (
            f"The game master lost the connection for a moment, but your answer was recorded: {where}. "
            "Send any message to continue."
        )
    return result
