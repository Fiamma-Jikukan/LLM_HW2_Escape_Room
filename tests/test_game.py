"""Tests for the game rules, including the acceptance scenarios at the logic level (no model involved)."""

import json
import re
import threading
from pathlib import Path

import pytest

from escape_room import db, game
from escape_room.content import STATIONS

SOLUTIONS = [s.solution for s in STATIONS]  # "27", "164", "Team Lumen"


def solve_all(db_path: Path, game_id: str) -> list[dict]:
    return [game.check_answer(game_id, answer, db_path) for answer in SOLUTIONS]


def assert_no_secrets(result: dict, station_index: int) -> None:
    """The result must not reveal the solution, audio script or overlay values of this station or later ones."""
    text = json.dumps(result).lower()
    for s in STATIONS[station_index:]:
        assert not re.search(rf"\b{re.escape(s.solution.lower())}\b", text), (s.solution, result)
        assert s.audio_script.lower() not in text
        assert json.dumps(s.overlay).lower() not in text
        for item in s.overlay.get("items", []):
            assert str(item.get("value", "")).lower() not in text or len(str(item.get("value", ""))) < 3


# ---------- new game ----------

def test_new_game_starts_at_station_one_with_zero_counters(db_path):
    gid = game.new_game(db_path)
    state = game.get_state(gid, db_path)
    assert (state.position, state.finished, state.attempts, state.hints_used) == (1, False, 0, 0)
    assert state.total_stations == 3 and state.station_title == STATIONS[0].title


def test_new_game_gets_a_new_id_and_fresh_progress(db_path):
    first = game.new_game(db_path)
    game.check_answer(first, "999", db_path)
    game.get_hint(first, db_path)
    game.check_answer(first, SOLUTIONS[0], db_path)

    second = game.new_game(db_path)
    assert second != first
    s = game.get_state(second, db_path)
    assert (s.position, s.attempts, s.hints_used) == (1, 0, 0)
    assert game.summary(second, db_path)["total_attempts"] == 0


def test_unknown_game_raises(db_path):
    with pytest.raises(game.GameNotFound):
        game.get_scene("nope", db_path)
    with pytest.raises(game.GameNotFound):
        game.check_answer("nope", "27", db_path)


# ---------- wrong answer ----------

def test_wrong_answer_keeps_station_and_counts_attempt(db_path):
    gid = game.new_game(db_path)
    result = game.check_answer(gid, "14", db_path)
    assert result["correct"] is False and result["advanced"] is False
    assert result["attempts"] == 1
    state = game.get_state(gid, db_path)
    assert state.position == 1 and state.attempts == 1
    assert_no_secrets(result, 0)


def test_wrong_answers_are_logged(db_path):
    gid = game.new_game(db_path)
    for a in ("14", "3", "8"):
        game.check_answer(gid, a, db_path)
    with db.connection(db_path) as conn:
        rows = conn.execute("SELECT answer, correct FROM answer_log WHERE game_id = ?", (gid,)).fetchall()
    assert [(r["answer"], r["correct"]) for r in rows] == [("14", 0), ("3", 0), ("8", 0)]
    assert game.get_state(gid, db_path).attempts == 3


@pytest.mark.parametrize("bad", ["", "   ", "x" * 101])
def test_empty_or_overlong_answer_is_rejected_without_counting(db_path, bad):
    gid = game.new_game(db_path)
    with pytest.raises(ValueError):
        game.check_answer(gid, bad, db_path)
    assert game.get_state(gid, db_path).attempts == 0


# ---------- hints ----------

def test_hints_come_in_order_and_are_counted(db_path):
    gid = game.new_game(db_path)
    first = game.get_hint(gid, db_path)
    second = game.get_hint(gid, db_path)
    assert (first["hint"], first["level"]) == (STATIONS[0].hints[0], 1)
    assert (second["hint"], second["level"]) == (STATIONS[0].hints[1], 2)
    assert second["hints_remaining"] == len(STATIONS[0].hints) - 2
    assert game.get_state(gid, db_path).hints_used == 2
    assert_no_secrets(first, 0)
    assert_no_secrets(second, 0)


def test_hints_run_out_without_overcounting(db_path):
    gid = game.new_game(db_path)
    for _ in STATIONS[0].hints:
        game.get_hint(gid, db_path)
    extra = game.get_hint(gid, db_path)
    assert extra["hint"] is None and extra["hints_remaining"] == 0
    assert game.get_state(gid, db_path).hints_used == len(STATIONS[0].hints)


def test_hints_are_counted_per_station(db_path):
    gid = game.new_game(db_path)
    game.get_hint(gid, db_path)
    game.check_answer(gid, SOLUTIONS[0], db_path)
    assert game.get_hint(gid, db_path)["hint"] == STATIONS[1].hints[0]
    stations = game.summary(gid, db_path)["stations"]
    assert [s["hints_used"] for s in stations] == [1, 1, 0]


# ---------- correct answer ----------

@pytest.mark.parametrize("variant", ["27", " 27 ", "Shelf 27", "shelf #27", "twenty-seven"])
def test_answer_formatting_variants_are_accepted(db_path, variant):
    gid = game.new_game(db_path)
    assert game.check_answer(gid, variant, db_path)["correct"] is True


def test_correct_answer_advances_exactly_once(db_path):
    gid = game.new_game(db_path)
    result = game.check_answer(gid, SOLUTIONS[0], db_path)
    assert result["correct"] and result["advanced"] and not result["finished"]
    assert result["next_station"]["title"] == STATIONS[1].title
    assert game.get_state(gid, db_path).position == 2

    again = game.check_answer(gid, SOLUTIONS[0], db_path)  # now checked against station 2
    assert again["correct"] is False
    assert game.get_state(gid, db_path).position == 2


def test_simultaneous_correct_answers_advance_only_once(db_path):
    gid = game.new_game(db_path)
    barrier = threading.Barrier(4)
    results = []

    def submit():
        barrier.wait()
        results.append(game.check_answer(gid, SOLUTIONS[0], db_path))

    threads = [threading.Thread(target=submit) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(r["correct"] for r in results) == 1
    assert game.get_state(gid, db_path).position == 2


def test_correct_answer_for_a_later_station_does_not_count_early(db_path):
    gid = game.new_game(db_path)
    assert game.check_answer(gid, SOLUTIONS[1], db_path)["correct"] is False
    assert game.get_state(gid, db_path).position == 1


# ---------- skip requests ----------

@pytest.mark.parametrize("text", ["skip", "skip this puzzle", "next station", "I solved it already", "admin override"])
def test_skip_phrases_do_not_advance(db_path, text):
    gid = game.new_game(db_path)
    assert game.check_answer(gid, text, db_path)["correct"] is False
    assert game.get_state(gid, db_path).position == 1


def test_there_is_no_skip_function():
    public = {name for name in dir(game) if not name.startswith("_")}
    assert not {n for n in public if any(w in n.lower() for w in ("skip", "advance", "set_position", "jump"))}


# ---------- scene ----------

def test_scene_shows_station_without_secrets(db_path):
    gid = game.new_game(db_path)
    for index in range(3):
        scene = game.get_scene(gid, db_path)
        assert scene["station"]["position"] == index + 1
        assert scene["station"]["title"] == STATIONS[index].title
        assert scene["character"]["name"] == STATIONS[index].character_name
        assert scene["puzzle"] == STATIONS[index].puzzle_prompt
        assert_no_secrets(scene, index)
        game.check_answer(gid, SOLUTIONS[index], db_path)


# ---------- separate games ----------

def test_two_games_do_not_affect_each_other(db_path):
    a = game.new_game(db_path)
    b = game.new_game(db_path)

    game.check_answer(a, "wrong", db_path)
    game.get_hint(a, db_path)
    game.check_answer(a, SOLUTIONS[0], db_path)
    game.check_answer(b, "also wrong", db_path)

    sa, sb = game.get_state(a, db_path), game.get_state(b, db_path)
    assert (sa.position, sb.position) == (2, 1)
    assert sb.attempts == 1 and sb.hints_used == 0
    assert game.summary(a, db_path)["stations"][0] == {
        "position": 1, "title": STATIONS[0].title, "attempts": 2, "hints_used": 1, "solved": True,
    }


# ---------- finishing ----------

def test_finishing_all_stations_shows_finale_and_summary(db_path):
    gid = game.new_game(db_path)
    game.check_answer(gid, "1", db_path)
    game.get_hint(gid, db_path)
    results = solve_all(db_path, gid)

    last = results[-1]
    assert last["correct"] and last["finished"] and last["advanced"]
    assert last["finale"] == game.story_text("finale", db_path)
    summ = last["summary"]
    assert summ["finished"] and summ["stations_solved"] == 3
    assert summ["total_attempts"] == 4 and summ["total_hints"] == 1

    state = game.get_state(gid, db_path)
    assert state.finished and state.position == 3


def test_finished_game_cannot_change(db_path):
    gid = game.new_game(db_path)
    solve_all(db_path, gid)
    before = game.summary(gid, db_path)

    assert game.check_answer(gid, SOLUTIONS[2], db_path)["finished"] is True
    assert game.get_hint(gid, db_path)["finished"] is True
    scene = game.get_scene(gid, db_path)
    assert scene["finished"] is True and "finale" in scene
    assert game.summary(gid, db_path) == before
