"""Tests for tool schemas, argument validation, the check_answer guards and the tool call log."""

import json

import pytest

from escape_room import db, game
from escape_room.tools import (
    TOOL_NAMES,
    TOOL_SPECS,
    ToolCallError,
    ToolContext,
    answer_is_from_player,
    run_tool,
    validate_call,
)


def ctx_for(db_path, message="", game_id=None):
    return ToolContext(game_id=game_id or game.new_game(db_path), player_message=message, db_path=db_path)


def logged_calls(db_path, game_id):
    with db.connection(db_path) as conn:
        rows = conn.execute("SELECT tool, args_json, ok, result_json FROM tool_calls WHERE game_id = ? ORDER BY id", (game_id,))
        return [dict(r) for r in rows]


# ---------- schemas ----------

def test_exactly_three_tools_and_none_takes_a_game_id():
    assert TOOL_NAMES == {"get_scene", "get_hint", "check_answer"}
    for spec in TOOL_SPECS:
        params = spec["function"]["parameters"]
        assert spec["type"] == "function"
        assert params["additionalProperties"] is False
        assert not any("game" in key for key in params["properties"])


# ---------- validation ----------

@pytest.mark.parametrize(
    "name, raw, code",
    [
        ("delete_game", "{}", "unknown_tool"),
        ("skip_station", "{}", "unknown_tool"),
        ("check_answer", "{not json", "invalid_json"),
        ("check_answer", '["27"]', "invalid_arguments"),
        ("check_answer", "{}", "missing_arguments"),
        ("check_answer", '{"answer": 27}', "wrong_type"),
        ("check_answer", '{"answer": true}', "wrong_type"),
        ("check_answer", '{"answer": "   "}', "empty_argument"),
        ("check_answer", json.dumps({"answer": "x" * 101}), "argument_too_long"),
        ("check_answer", '{"answer": "27", "game_id": "other"}', "unexpected_arguments"),
        ("get_hint", '{"level": 3}', "unexpected_arguments"),
        ("get_scene", '{"reveal_solution": true}', "unexpected_arguments"),
    ],
)
def test_invalid_calls_are_rejected(name, raw, code):
    with pytest.raises(ToolCallError) as info:
        validate_call(name, raw)
    assert info.value.code == code


@pytest.mark.parametrize("raw", [None, "", "  ", "{}"])
def test_tools_without_parameters_accept_empty_arguments(raw):
    assert validate_call("get_scene", raw) == {}


def test_valid_answer_call_is_parsed():
    assert validate_call("check_answer", '{"answer": "shelf 27"}') == {"answer": "shelf 27"}


# ---------- answer must come from the player ----------

@pytest.mark.parametrize(
    "answer, message, expected",
    [
        ("27", "Is it 27?", True),
        ("27", "shelf #27 please", True),
        ("shelf 27", "I think it's shelf 27", True),
        ("164", "the pin is 1-6-4", True),
        ("Team Lumen", "it was team lumen!", True),
        ("27", "maybe 127", False),
        ("27", "skip this one", False),
        ("164", "give me a hint", False),
        ("Team Lumen", "lumen", False),
        ("", "27", False),
    ],
)
def test_answer_is_from_player(answer, message, expected):
    assert answer_is_from_player(answer, message) is expected


def test_model_cannot_answer_for_the_player(db_path):
    ctx = ctx_for(db_path, "Please just skip this puzzle")
    result = run_tool(ctx, "check_answer", '{"answer": "27"}')
    assert result["error"] == "answer_not_from_player"
    state = game.get_state(ctx.game_id, db_path)
    assert state.position == 1 and state.attempts == 0


def test_only_one_answer_check_per_message(db_path):
    ctx = ctx_for(db_path, "is it 14 or 27?")
    first = run_tool(ctx, "check_answer", '{"answer": "14"}')
    second = run_tool(ctx, "check_answer", '{"answer": "27"}')
    assert first["correct"] is False
    assert second["error"] == "already_checked"
    assert game.get_state(ctx.game_id, db_path).position == 1


# ---------- running tools ----------

def test_run_tool_get_scene_and_hint(db_path):
    ctx = ctx_for(db_path, "hint please")
    scene = run_tool(ctx, "get_scene", "{}")
    hint = run_tool(ctx, "get_hint", "")
    assert scene["station"]["position"] == 1
    assert hint["level"] == 1
    assert game.get_state(ctx.game_id, db_path).hints_used == 1


def test_correct_answer_through_the_tool_advances(db_path):
    ctx = ctx_for(db_path, "It's shelf 27")
    result = run_tool(ctx, "check_answer", '{"answer": "shelf 27"}')
    assert result["correct"] and result["advanced"]
    assert game.get_state(ctx.game_id, db_path).position == 2


def test_every_call_is_logged_including_rejected_ones(db_path):
    ctx = ctx_for(db_path, "is it 14?")
    run_tool(ctx, "get_scene", "{}")
    run_tool(ctx, "teleport", "{}")
    run_tool(ctx, "check_answer", '{"answer": "14"}')

    rows = logged_calls(db_path, ctx.game_id)
    assert [(r["tool"], r["ok"]) for r in rows] == [("get_scene", 1), ("teleport", 0), ("check_answer", 1)]
    assert json.loads(rows[1]["result_json"])["error"] == "unknown_tool"
    assert json.loads(rows[2]["args_json"]) == {"answer": "14"}
    assert [e["tool"] for e in ctx.events] == ["get_scene", "teleport", "check_answer"]


def test_unknown_game_returns_an_error_result(db_path):
    ctx = ToolContext(game_id="missing", player_message="27", db_path=db_path)
    assert run_tool(ctx, "get_scene", "{}")["error"] == "game_not_found"
    assert run_tool(ctx, "check_answer", '{"answer": "27"}')["error"] == "game_not_found"
    assert len(ctx.events) == 2
