"""Tests for the interface callbacks, with a fake model and fake media generators (no server, no network)."""

import re

import gradio as gr
import pytest

from escape_room import game, media
from escape_room.ui import HINT_MESSAGE, GameApp, build_ui
from tests.fakes import FakeClient, text_response, tool_call, tools_response
from tests.test_media import Counter, fake_jpeg, fake_wav


@pytest.fixture
def make_app(db_path, tmp_path):
    def factory(*script, image=None, audio=None):
        return GameApp(
            db_path=db_path,
            media_dir=tmp_path / "media",
            client=FakeClient(*script),
            image_generator=image or Counter(fake_jpeg()),
            audio_generator=audio or Counter(fake_wav()),
        )
    return factory


def send(app, message, history, game_id):
    _, history = app.add_user_message(message, history)
    return app.respond(history, game_id)


def text_of(message):
    return message["content"] if isinstance(message["content"], str) else message["content"][0]["text"]


def test_interface_builds():
    assert isinstance(build_ui(client=FakeClient()), gr.Blocks)


def test_start_game_shows_intro_media_and_station_one(make_app):
    app = make_app()
    gid, history, image, audio, transcript, status, action, warning, retry = app.start_game()
    assert len(history) == 1 and "Aurora" in text_of(history[0])
    assert image.endswith("station_1.png") and re.search(r"station_1_[0-9a-f]{12}\.wav$", audio)
    assert "Theo" in transcript and "green spine" in transcript
    assert "Station 1 of 3" in status and warning == ""
    assert retry["visible"] is False


def test_new_game_resets_chat_and_gets_a_new_id(make_app, db_path):
    app = make_app(tools_response(tool_call("check_answer", {"answer": "27"})), text_response("Well done!"))
    gid, history, *_ = app.start_game()
    send(app, "27", history, gid)
    assert game.get_state(gid, db_path).position == 2

    new_gid, new_history, image, *_rest, status, _action, _warning, _retry = app.start_game()
    assert new_gid != gid and len(new_history) == 1
    assert image.endswith("station_1.png") and "Station 1 of 3" in status
    assert game.get_state(gid, db_path).position == 2   # the old game is untouched


def test_wrong_answer_keeps_media_and_reports_it(make_app, db_path):
    app = make_app(tools_response(tool_call("check_answer", {"answer": "14"})), text_response("Not shelf 14, dear."))
    gid, history, *_ = app.start_game()
    history, image, audio, transcript, status, action, warning, retry = send(app, "Is it 14?", history, gid)
    assert [m["role"] for m in history] == ["assistant", "user", "assistant"]
    assert "Not right" in action and "Attempts here: **1**" in status
    assert image == gr.update() and audio == gr.update()   # same station: media unchanged


def test_hint_button_goes_through_the_model(make_app, db_path):
    app = make_app(tools_response(tool_call("get_hint")), text_response("Listen to the voicemail."))
    gid, history, *_ = app.start_game()
    history = app.add_hint_request(history)
    assert history[-1] == {"role": "user", "content": HINT_MESSAGE}
    history, *_, status, action, _w, _r = app.respond(history, gid)
    assert "Hint 1 of 3" in action and "Hints used: **1/3**" in status


def test_correct_answer_switches_station_media(make_app, db_path):
    app = make_app(tools_response(tool_call("check_answer", {"answer": "27"})), text_response("To the lab!"))
    gid, history, *_ = app.start_game()
    history, image, audio, transcript, status, action, warning, retry = send(app, "27", history, gid)
    assert "Correct" in action and "Station 2 of 3" in status
    assert image.endswith("station_2.png") and re.search(r"station_2_[0-9a-f]{12}\.wav$", audio) and "Rosa" in transcript


def test_skip_request_changes_nothing(make_app, db_path):
    app = make_app(tools_response(tool_call("check_answer", {"answer": "27"})), text_response("I can't skip it."))
    gid, history, *_ = app.start_game()
    *_, status, action, _w, _r = send(app, "skip this please", history, gid)
    assert "No answer was checked" in action
    assert game.get_state(gid, db_path).position == 1


def test_finishing_adds_code_built_summary(make_app, db_path):
    script = []
    for answer in ("27", "164", "Team Lumen"):
        script += [tools_response(tool_call("check_answer", {"answer": answer})), text_response("ok")]
    app = make_app(*script)
    gid, history, *_ = app.start_game()
    for answer in ("27", "164", "Team Lumen"):
        history, *_rest = send(app, answer, history, gid)
    status, action = _rest[3], _rest[4]
    assert "Mystery solved" in status and "mystery is solved" in action
    summary = text_of(history[-1])
    assert "Case closed" in summary and "| **Total** | **3** | **0** |" in summary


def test_two_tabs_are_two_games(make_app, db_path):
    app = make_app(tools_response(tool_call("check_answer", {"answer": "27"})), text_response("ok"))
    gid_a, hist_a, *_ = app.start_game()
    gid_b, hist_b, *_ = app.start_game()
    send(app, "27", hist_a, gid_a)
    assert game.get_state(gid_a, db_path).position == 2
    assert game.get_state(gid_b, db_path).position == 1


def test_media_failure_shows_warning_and_retry_fixes_it(make_app, db_path):
    app = make_app(image=Counter(media.MediaError("image service returned HTTP 503")))
    gid, history, image, audio, transcript, status, action, warning, retry = app.start_game()
    assert image is None and audio is not None
    assert "could not be created" in warning and "503" in warning and retry["visible"] is True
    assert "Station 1 of 3" in status   # the game itself started normally

    app.image_generator = Counter(fake_jpeg())
    image, audio, transcript, warning, retry = app.retry_media(gid)
    assert image.endswith("station_1.png") and warning == "" and retry["visible"] is False
    assert game.get_state(gid, db_path).attempts == 0


def test_missing_api_key_is_reported_in_chat(make_app, db_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    app = make_app()
    app._client = None
    gid, history, *_ = app.start_game()
    history, *_ = send(app, "hello", history, gid)
    assert "ANTHROPIC_API_KEY" in text_of(history[-1])


def test_empty_message_is_ignored(make_app):
    app = make_app()
    gid, history, *_ = app.start_game()
    _, same = app.add_user_message("   ", history)
    assert same == history
