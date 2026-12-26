"""Shared pytest fixtures. Every test gets its own temporary database; nothing touches data/ or the network."""

from pathlib import Path

import pytest

from escape_room import db


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """A freshly initialised game database in a temporary folder."""
    return db.init_db(tmp_path / "test.db")
