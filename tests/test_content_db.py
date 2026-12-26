"""Tests for the game content and the database setup."""

import dataclasses
import json
import sqlite3
from pathlib import Path

import pytest

from escape_room import db
from escape_room.content import STATIONS, normalize_answer, validate_content

EXPECTED_TABLES = {"story", "stations", "hints", "games", "progress", "answer_log", "tool_calls", "media"}


# ---------- content ----------

def test_content_is_valid():
    validate_content()


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("164", "164"),
        ("1-6-4", "164"),
        (" 1 6 4 ", "164"),
        ("Team Lumen!", "teamlumen"),
        ("the team lumen", "teamlumen"),
        ("Shelf #27", "shelf27"),
        ("", ""),
    ],
)
def test_normalize_answer(raw, expected):
    assert normalize_answer(raw) == expected


def test_every_station_has_graded_hints_and_both_clue_kinds():
    for s in STATIONS:
        assert len(s.hints) >= 2
        assert s.visual_clue and s.audio_clue
        assert s.overlay["type"] in {"swatch_list", "symbol_legend", "floor_plan"}


def test_hints_never_contain_the_solution():
    for s in STATIONS:
        for hint in s.hints:
            assert normalize_answer(s.solution) not in normalize_answer(hint), (s.id, hint)


def test_text_the_model_sees_never_contains_the_solution():
    for s in STATIONS:
        visible = " ".join([s.title, s.location, s.description, s.character_persona, s.puzzle_prompt])
        assert normalize_answer(s.solution) not in normalize_answer(visible), s.id


def test_image_prompts_ask_for_no_text():
    for s in STATIONS:
        assert "no text" in s.image_prompt.lower()


def test_validate_content_rejects_broken_content():
    one_hint = dataclasses.replace(STATIONS[0], hints=("only one",))
    with pytest.raises(ValueError, match="at least 2 hints"):
        validate_content((one_hint, *STATIONS[1:]))

    missing_solution = dataclasses.replace(STATIONS[0], accepted_answers=("99",))
    with pytest.raises(ValueError, match="solution is missing"):
        validate_content((missing_solution, *STATIONS[1:]))

    with pytest.raises(ValueError, match="expected 3 stations"):
        validate_content(STATIONS[:2])


# ---------- database ----------

def test_init_db_creates_everything_from_scratch(tmp_path: Path):
    path = db.init_db(tmp_path / "new" / "game.db")
    assert path.exists()
    with db.connection(path) as conn:
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert EXPECTED_TABLES <= tables
        assert db.station_count(conn) == 3
        assert [r["slug"] for r in db.list_stations(conn)] == ["library", "computer-lab", "demo-hall"]
        for s in STATIONS:
            assert db.get_hints(conn, s.id) == list(s.hints)
        assert db.get_story_text(conn, "intro").startswith("It is the evening")


def test_station_rows_store_normalized_answers_and_overlay(db_path: Path):
    with db.connection(db_path) as conn:
        row = db.get_station_by_position(conn, 2)
        assert row["solution"] == "164"
        assert "164" in db.accepted_answers(row)
        assert db.overlay(row)["items"][0] == {"symbol": "star", "value": "4"}
        assert db.get_station_by_position(conn, 4) is None


def test_init_db_twice_keeps_games_and_does_not_duplicate(db_path: Path):
    with db.connection(db_path) as conn:
        conn.execute("INSERT INTO games (game_id, created_at) VALUES ('g1', ?)", (db.now_iso(),))
        conn.execute("INSERT INTO progress (game_id, station_id, attempts) VALUES ('g1', 1, 2)")

    db.init_db(db_path)

    with db.connection(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM games").fetchone()[0] == 1
        assert conn.execute("SELECT attempts FROM progress WHERE game_id = 'g1'").fetchone()[0] == 2
        assert db.station_count(conn) == 3
        assert conn.execute("SELECT COUNT(*) FROM hints").fetchone()[0] == sum(len(s.hints) for s in STATIONS)


def test_init_db_reset_clears_games_logs_and_media(db_path: Path):
    with db.connection(db_path) as conn:
        conn.execute("INSERT INTO games (game_id, created_at) VALUES ('g1', ?)", (db.now_iso(),))
        conn.execute(
            "INSERT INTO tool_calls (game_id, tool, args_json, ok, result_json, ts) VALUES ('g1', 'get_scene', '{}', 1, '{}', ?)",
            (db.now_iso(),),
        )
        conn.execute(
            "INSERT INTO media (station_id, kind, status, source_hash, created_at) VALUES (1, 'image', 'ready', 'x', ?)",
            (db.now_iso(),),
        )

    db.init_db(db_path, reset=True)

    with db.connection(db_path) as conn:
        for table in ("games", "tool_calls", "media"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
        assert db.station_count(conn) == 3


def test_content_changes_are_applied_on_reinit(db_path: Path):
    changed = dataclasses.replace(STATIONS[0], title="A New Title", hints=("h1", "h2"))
    db.init_db(db_path, stations=(changed, *STATIONS[1:]))
    with db.connection(db_path) as conn:
        assert db.get_station(conn, 1)["title"] == "A New Title"
        assert db.get_hints(conn, 1) == ["h1", "h2"]


def test_foreign_keys_are_enforced(db_path: Path):
    with db.connection(db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO progress (game_id, station_id) VALUES ('no-such-game', 1)")


def test_failed_transaction_is_rolled_back(db_path: Path):
    with pytest.raises(RuntimeError):
        with db.connection(db_path) as conn:
            conn.execute("INSERT INTO games (game_id, created_at) VALUES ('g2', ?)", (db.now_iso(),))
            raise RuntimeError("boom")
    with db.connection(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM games").fetchone()[0] == 0


def test_missing_story_key_raises(db_path: Path):
    with db.connection(db_path) as conn:
        with pytest.raises(KeyError):
            db.get_story_text(conn, "epilogue")


def test_accepted_answers_json_is_sorted_and_normalized(db_path: Path):
    with db.connection(db_path) as conn:
        stored = json.loads(db.get_station(conn, 3)["accepted_answers_json"])
    assert stored == sorted(stored)
    assert all(a == normalize_answer(a) for a in stored)
