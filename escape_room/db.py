"""SQLite storage: schema, seeding from content.py, and small read helpers.

Tables
- story        key/value texts: title, intro, finale
- stations     one row per station (content, solution and media sources; never sent to the model whole)
- hints        graded hints per station, released in `level` order
- games        one row per game: current station position and whether it is finished
- progress     per game and station: attempts, hints used, when it was solved
- answer_log   every answer the player submitted, with the result
- tool_calls   every tool call the model made, with its arguments and result (also rejected calls)
- media        cache of generated images and audio per station, with status and error for retries

All SQL uses parameters, never string formatting of values.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config
from .content import (
    STATIONS,
    STORY_FINALE,
    STORY_INTRO,
    STORY_TITLE,
    Station,
    normalize_answer,
    validate_content,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS story (
    key   TEXT PRIMARY KEY,
    text  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stations (
    id                     INTEGER PRIMARY KEY,
    position               INTEGER NOT NULL UNIQUE,
    slug                   TEXT NOT NULL UNIQUE,
    title                  TEXT NOT NULL,
    location               TEXT NOT NULL,
    description            TEXT NOT NULL,
    character_name         TEXT NOT NULL,
    character_role         TEXT NOT NULL,
    character_persona      TEXT NOT NULL,
    puzzle_prompt          TEXT NOT NULL,
    solution               TEXT NOT NULL,
    accepted_answers_json  TEXT NOT NULL,
    success_text           TEXT NOT NULL,
    image_prompt           TEXT NOT NULL,
    overlay_json           TEXT NOT NULL,
    audio_speaker          TEXT NOT NULL,
    audio_voice            TEXT NOT NULL,
    audio_style            TEXT NOT NULL,
    audio_script           TEXT NOT NULL,
    visual_clue            TEXT NOT NULL,
    audio_clue             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hints (
    station_id  INTEGER NOT NULL REFERENCES stations(id),
    level       INTEGER NOT NULL CHECK (level >= 1),
    text        TEXT NOT NULL,
    PRIMARY KEY (station_id, level)
);

CREATE TABLE IF NOT EXISTS games (
    game_id           TEXT PRIMARY KEY,
    current_position  INTEGER NOT NULL DEFAULT 1,
    finished          INTEGER NOT NULL DEFAULT 0 CHECK (finished IN (0, 1)),
    created_at        TEXT NOT NULL,
    finished_at       TEXT
);

CREATE TABLE IF NOT EXISTS progress (
    game_id     TEXT NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
    station_id  INTEGER NOT NULL REFERENCES stations(id),
    attempts    INTEGER NOT NULL DEFAULT 0,
    hints_used  INTEGER NOT NULL DEFAULT 0,
    solved_at   TEXT,
    PRIMARY KEY (game_id, station_id)
);

CREATE TABLE IF NOT EXISTS answer_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id     TEXT NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
    station_id  INTEGER NOT NULL REFERENCES stations(id),
    answer      TEXT NOT NULL,
    correct     INTEGER NOT NULL CHECK (correct IN (0, 1)),
    ts          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id      TEXT NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
    tool         TEXT NOT NULL,
    args_json    TEXT NOT NULL,
    ok           INTEGER NOT NULL CHECK (ok IN (0, 1)),
    result_json  TEXT NOT NULL,
    ts           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media (
    station_id   INTEGER NOT NULL REFERENCES stations(id),
    kind         TEXT NOT NULL CHECK (kind IN ('image', 'audio')),
    status       TEXT NOT NULL CHECK (status IN ('ready', 'failed')),
    path         TEXT,
    transcript   TEXT,
    source_hash  TEXT NOT NULL,
    error        TEXT,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (station_id, kind)
);
"""

CONTENT_TABLES = ("hints", "stations", "story")
GAME_TABLES = ("tool_calls", "answer_log", "progress", "games")


def now_iso() -> str:
    """Current UTC time as an ISO 8601 string (seconds precision)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Open a connection with foreign keys on and rows readable by column name."""
    path = Path(db_path) if db_path is not None else config.DB_PATH
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def connection(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Connection that commits on success, rolls back on error and is always closed."""
    conn = connect(db_path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


@contextmanager
def transaction(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Connection inside BEGIN IMMEDIATE: the write lock is taken before the first read.

    Use it when a decision is read and written in one step (for example: read the current station, check the
    answer, advance). Another connection cannot change the game in between.
    """
    conn = connect(db_path)
    conn.isolation_level = None  # manage the transaction explicitly
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()


def _station_row(s: Station) -> dict[str, Any]:
    return {
        "id": s.id,
        "position": s.position,
        "slug": s.slug,
        "title": s.title,
        "location": s.location,
        "description": s.description,
        "character_name": s.character_name,
        "character_role": s.character_role,
        "character_persona": s.character_persona,
        "puzzle_prompt": s.puzzle_prompt,
        "solution": s.solution,
        "accepted_answers_json": json.dumps(sorted({normalize_answer(a) for a in s.accepted_answers})),
        "success_text": s.success_text,
        "image_prompt": s.image_prompt,
        "overlay_json": json.dumps(s.overlay),
        "audio_speaker": s.audio_speaker,
        "audio_voice": s.audio_voice,
        "audio_style": s.audio_style,
        "audio_script": s.audio_script,
        "visual_clue": s.visual_clue,
        "audio_clue": s.audio_clue,
    }


def init_db(
    db_path: Path | str | None = None,
    *,
    stations: tuple[Station, ...] = STATIONS,
    reset: bool = False,
) -> Path:
    """Create the database if needed and (re)load the game content. Returns the database path.

    Safe to run again: station content and hints are replaced with the current content, while games and their
    progress are kept. With reset=True, all games, logs and cached media records are deleted first.
    """
    validate_content(stations)
    path = Path(db_path) if db_path is not None else config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    with connection(path) as conn:
        conn.executescript(SCHEMA)
        if reset:
            for table in GAME_TABLES + ("media",):
                conn.execute(f"DELETE FROM {table}")  # table names are constants above, not user input

        # Hints and cached media of stations that no longer exist go first, so the station rows can be removed.
        conn.execute("DELETE FROM hints")
        ids = [s.id for s in stations]
        marks = ", ".join("?" * len(ids))
        conn.execute(f"DELETE FROM media WHERE station_id NOT IN ({marks})", ids)

        rows = [_station_row(s) for s in stations]
        columns = list(rows[0])
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c != "id")
        conn.executemany(
            f"INSERT INTO stations ({', '.join(columns)}) VALUES ({', '.join(':' + c for c in columns)}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}",
            rows,
        )
        # A removed station is kept while old games still refer to it.
        conn.execute(
            f"DELETE FROM stations WHERE id NOT IN ({marks}) "
            "AND id NOT IN (SELECT station_id FROM progress) "
            "AND id NOT IN (SELECT station_id FROM answer_log)",
            ids,
        )

        conn.executemany(
            "INSERT INTO hints (station_id, level, text) VALUES (?, ?, ?)",
            [(s.id, level, text) for s in stations for level, text in enumerate(s.hints, start=1)],
        )

        conn.executemany(
            "INSERT INTO story (key, text) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET text = excluded.text",
            [("title", STORY_TITLE), ("intro", STORY_INTRO), ("finale", STORY_FINALE)],
        )
    return path


# ---------- read helpers ----------

def station_count(conn: sqlite3.Connection) -> int:
    """Number of stations in the game."""
    return conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0]


def get_station_by_position(conn: sqlite3.Connection, position: int) -> sqlite3.Row | None:
    """The full station row at a story position (1-based), or None."""
    return conn.execute("SELECT * FROM stations WHERE position = ?", (position,)).fetchone()


def get_station(conn: sqlite3.Connection, station_id: int) -> sqlite3.Row | None:
    """The full station row for an id, or None."""
    return conn.execute("SELECT * FROM stations WHERE id = ?", (station_id,)).fetchone()


def list_stations(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """All stations in story order."""
    return conn.execute("SELECT * FROM stations ORDER BY position").fetchall()


def get_hints(conn: sqlite3.Connection, station_id: int) -> list[str]:
    """Hint texts for a station, in release order."""
    rows = conn.execute("SELECT text FROM hints WHERE station_id = ? ORDER BY level", (station_id,)).fetchall()
    return [r["text"] for r in rows]


def get_story_text(conn: sqlite3.Connection, key: str) -> str:
    """A story text by key ('title', 'intro' or 'finale')."""
    row = conn.execute("SELECT text FROM story WHERE key = ?", (key,)).fetchone()
    if row is None:
        raise KeyError(f"story text {key!r} not found; run init_db() first")
    return row["text"]


def accepted_answers(row: sqlite3.Row) -> set[str]:
    """The normalized accepted answers stored on a station row."""
    return set(json.loads(row["accepted_answers_json"]))


def overlay(row: sqlite3.Row) -> dict[str, Any]:
    """The overlay specification stored on a station row."""
    return json.loads(row["overlay_json"])
