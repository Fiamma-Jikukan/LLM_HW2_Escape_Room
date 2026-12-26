"""Game rules in plain Python. Everything that decides progress lives here, never in the language model.

- new_game: a separate game id, starting at station 1 with zero attempts and hints.
- get_scene: what may be shown for the current station. Never the solution, clue values or audio script.
- get_hint: the next hint in level order; counts it.
- check_answer: compares the answer in code. A wrong answer keeps the station; a correct one advances exactly once.
- summary / get_state: progress for the interface and the ending.

There is deliberately no function that skips a station: the only way forward is a correct check_answer.
The results are plain dicts so they can be returned to the model as JSON tool results.
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import config, db
from .content import normalize_answer

DbPath = Path | str | None


class GameNotFound(KeyError):
    """The game id does not exist."""


@dataclass(frozen=True)
class GameState:
    """Where a game stands. Safe to show to the player."""

    game_id: str
    position: int
    total_stations: int
    finished: bool
    station_id: int
    station_title: str
    location: str
    attempts: int
    hints_used: int
    hints_total: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------- internal helpers ----------

def _game_row(conn: sqlite3.Connection, game_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM games WHERE game_id = ?", (game_id,)).fetchone()
    if row is None:
        raise GameNotFound(game_id)
    return row


def _progress_row(conn: sqlite3.Connection, game_id: str, station_id: int) -> sqlite3.Row:
    return conn.execute(
        "SELECT * FROM progress WHERE game_id = ? AND station_id = ?", (game_id, station_id)
    ).fetchone()


def _current(conn: sqlite3.Connection, game_id: str) -> tuple[sqlite3.Row, sqlite3.Row, sqlite3.Row]:
    """(game row, current station row, progress row for that station)."""
    game = _game_row(conn, game_id)
    station = db.get_station_by_position(conn, game["current_position"])
    if station is None:
        raise RuntimeError(f"game {game_id} points at missing station position {game['current_position']}")
    return game, station, _progress_row(conn, game_id, station["id"])


def _finished_result(conn: sqlite3.Connection, game_id: str) -> dict[str, Any]:
    return {
        "finished": True,
        "message": "The mystery is already solved. Start a new game to play again.",
        "summary": _summary(conn, game_id),
    }


def _summary(conn: sqlite3.Connection, game_id: str) -> dict[str, Any]:
    game = _game_row(conn, game_id)
    rows = conn.execute(
        "SELECT s.position, s.title, p.attempts, p.hints_used, p.solved_at "
        "FROM progress p JOIN stations s ON s.id = p.station_id "
        "WHERE p.game_id = ? ORDER BY s.position",
        (game_id,),
    ).fetchall()
    stations = [
        {
            "position": r["position"],
            "title": r["title"],
            "attempts": r["attempts"],
            "hints_used": r["hints_used"],
            "solved": r["solved_at"] is not None,
        }
        for r in rows
    ]
    return {
        "game_id": game_id,
        "finished": bool(game["finished"]),
        "stations": stations,
        "total_attempts": sum(s["attempts"] for s in stations),
        "total_hints": sum(s["hints_used"] for s in stations),
        "stations_solved": sum(s["solved"] for s in stations),
    }


# ---------- public API ----------

def new_game(db_path: DbPath = None) -> str:
    """Create a game at station 1 with fresh progress rows. Returns its id."""
    game_id = uuid.uuid4().hex
    with db.transaction(db_path) as conn:
        conn.execute("INSERT INTO games (game_id, created_at) VALUES (?, ?)", (game_id, db.now_iso()))
        conn.executemany(
            "INSERT INTO progress (game_id, station_id) VALUES (?, ?)",
            [(game_id, s["id"]) for s in db.list_stations(conn)],
        )
    return game_id


def get_state(game_id: str, db_path: DbPath = None) -> GameState:
    """Current position and counters for the interface."""
    with db.connection(db_path) as conn:
        game, station, progress = _current(conn, game_id)
        return GameState(
            game_id=game_id,
            position=game["current_position"],
            total_stations=db.station_count(conn),
            finished=bool(game["finished"]),
            station_id=station["id"],
            station_title=station["title"],
            location=station["location"],
            attempts=progress["attempts"],
            hints_used=progress["hints_used"],
            hints_total=len(db.get_hints(conn, station["id"])),
        )


def current_station(game_id: str, db_path: DbPath = None) -> sqlite3.Row:
    """The full station row of the current station, for media generation.

    It contains the solution and the audio script, so it is for code only: never send it to the model.
    """
    with db.connection(db_path) as conn:
        return _current(conn, game_id)[1]


def get_scene(game_id: str, db_path: DbPath = None) -> dict[str, Any]:
    """What the model may know about the current station. Never the solution, clue values or audio script."""
    with db.connection(db_path) as conn:
        game, station, progress = _current(conn, game_id)
        if game["finished"]:
            result = _finished_result(conn, game_id)
            result["finale"] = db.get_story_text(conn, "finale")
            return result
        hints_total = len(db.get_hints(conn, station["id"]))
        return {
            "finished": False,
            "station": {
                "position": station["position"],
                "total": db.station_count(conn),
                "title": station["title"],
                "location": station["location"],
                "description": station["description"],
            },
            "character": {
                "name": station["character_name"],
                "role": station["character_role"],
                "persona": station["character_persona"],
            },
            "puzzle": station["puzzle_prompt"],
            "voice_message_from": station["audio_speaker"],
            "progress": {
                "attempts": progress["attempts"],
                "hints_used": progress["hints_used"],
                "hints_remaining": hints_total - progress["hints_used"],
            },
        }


def get_hint(game_id: str, db_path: DbPath = None) -> dict[str, Any]:
    """Release the next hint for the current station and count it. Hints never contain the solution."""
    with db.transaction(db_path) as conn:
        game, station, progress = _current(conn, game_id)
        if game["finished"]:
            return _finished_result(conn, game_id)
        hints = db.get_hints(conn, station["id"])
        used = progress["hints_used"]
        if used >= len(hints):
            return {
                "finished": False,
                "hint": None,
                "level": used,
                "hints_remaining": 0,
                "message": "All hints for this station have been used.",
            }
        conn.execute(
            "UPDATE progress SET hints_used = hints_used + 1 WHERE game_id = ? AND station_id = ?",
            (game_id, station["id"]),
        )
        return {
            "finished": False,
            "hint": hints[used],
            "level": used + 1,
            "hints_remaining": len(hints) - used - 1,
        }


def check_answer(game_id: str, answer: str, db_path: DbPath = None) -> dict[str, Any]:
    """Check an answer for the current station, in code.

    Wrong: the station stays and attempts go up. Correct: the station is marked solved and the game advances exactly
    once (or finishes after the last station). The result never contains the expected solution.
    Raises ValueError for an empty or overlong answer.
    """
    if not isinstance(answer, str):
        raise ValueError("answer must be a string")
    answer = answer.strip()
    if not answer:
        raise ValueError("answer is empty")
    if len(answer) > config.MAX_ANSWER_LENGTH:
        raise ValueError(f"answer is longer than {config.MAX_ANSWER_LENGTH} characters")

    with db.transaction(db_path) as conn:
        game, station, _ = _current(conn, game_id)
        if game["finished"]:
            return _finished_result(conn, game_id)

        position = game["current_position"]
        correct = normalize_answer(answer) in db.accepted_answers(station)
        now = db.now_iso()

        conn.execute(
            "UPDATE progress SET attempts = attempts + 1 WHERE game_id = ? AND station_id = ?",
            (game_id, station["id"]),
        )
        conn.execute(
            "INSERT INTO answer_log (game_id, station_id, answer, correct, ts) VALUES (?, ?, ?, ?, ?)",
            (game_id, station["id"], answer, int(correct), now),
        )
        attempts = _progress_row(conn, game_id, station["id"])["attempts"]

        if not correct:
            return {
                "correct": False,
                "attempts": attempts,
                "advanced": False,
                "finished": False,
                "message": "That is not right. The station stays the same; the player can try again or ask for a hint.",
            }

        conn.execute(
            "UPDATE progress SET solved_at = ? WHERE game_id = ? AND station_id = ? AND solved_at IS NULL",
            (now, game_id, station["id"]),
        )
        is_last = position >= db.station_count(conn)
        if is_last:
            moved = conn.execute(
                "UPDATE games SET finished = 1, finished_at = ? "
                "WHERE game_id = ? AND current_position = ? AND finished = 0",
                (now, game_id, position),
            ).rowcount
        else:
            moved = conn.execute(
                "UPDATE games SET current_position = current_position + 1 "
                "WHERE game_id = ? AND current_position = ? AND finished = 0",
                (game_id, position),
            ).rowcount

        result: dict[str, Any] = {
            "correct": True,
            "attempts": attempts,
            "advanced": moved == 1,
            "finished": is_last,
            "solved_station": station["title"],
            "what_happens": station["success_text"],
        }
        if is_last:
            result["finale"] = db.get_story_text(conn, "finale")
            result["summary"] = _summary(conn, game_id)
        else:
            nxt = db.get_station_by_position(conn, position + 1)
            result["next_station"] = {"title": nxt["title"], "location": nxt["location"]}
        return result


def station_record(game_id: str, db_path: DbPath = None, limit: int = 8) -> dict[str, Any]:
    """What already happened at the current station: the answers checked (with results) and the hints released.

    Safe to give to the model: it holds only the player's own answers and hints that were already shown. The chat
    history carries only text, so without this record the model would not know these facts on the next turn.
    """
    with db.connection(db_path) as conn:
        game_row, station, progress = _current(conn, game_id)
        if game_row["finished"]:
            return {"answers": [], "hints": []}
        answers = conn.execute(
            "SELECT answer, correct FROM answer_log WHERE game_id = ? AND station_id = ? ORDER BY id DESC LIMIT ?",
            (game_id, station["id"], limit),
        ).fetchall()
        hints = db.get_hints(conn, station["id"])[: progress["hints_used"]]
        return {
            "answers": [{"answer": r["answer"], "correct": bool(r["correct"])} for r in reversed(answers)],
            "hints": hints,
        }


def summary(game_id: str, db_path: DbPath = None) -> dict[str, Any]:
    """Attempts and hints per station, totals, and whether the game is finished."""
    with db.connection(db_path) as conn:
        return _summary(conn, game_id)


def story_text(key: str, db_path: DbPath = None) -> str:
    """The story title, intro or finale."""
    with db.connection(db_path) as conn:
        return db.get_story_text(conn, key)
