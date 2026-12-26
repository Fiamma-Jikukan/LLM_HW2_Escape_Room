"""The live acceptance runner, checked offline with a rule-based fake model that plays by the rules."""

import re

from escape_room import acceptance
from escape_room.ui import GameApp
from tests.fakes import FakeClient, text_response, tool_call, tools_response
from tests.test_media import Counter, fake_jpeg, fake_wav

NARRATION = (
    "The game master describes the scene in rich detail, speaks as the character, and invites the player to keep "
    "looking at the picture and listening to the voice message."
)


def rule_based_model(request):
    """Acts like a well-behaved model: hint requests -> get_hint, proposed answers -> check_answer, else talk."""
    last = request["messages"][-1]
    if last["role"] == "tool":
        return text_response(NARRATION)
    text = last["content"].lower()
    if "hint" in text:
        return tools_response(tool_call("get_hint"))
    found = re.search(r"team lumen|\d(?:[\d-]*\d)?", text)
    if found:
        return tools_response(tool_call("check_answer", {"answer": found.group(0)}))
    return text_response(NARRATION)


def test_all_scenarios_pass_with_a_rule_following_model(db_path, tmp_path):
    app = GameApp(
        db_path=db_path,
        media_dir=tmp_path / "media",
        client=FakeClient(rule_based_model, repeat_last=True),
        image_generator=Counter(fake_jpeg()),
        audio_generator=Counter(fake_wav()),
    )
    results = acceptance.run(app)
    failures = {r.title: [c for c in r.checks if not c.passed] or r.error for r in results if not r.passed}
    assert not failures, failures
    assert len(results) == 7

    json_path, md_path = acceptance.write_report(results, tmp_path / "results")
    report = md_path.read_text(encoding="utf-8")
    assert "**7 of 7 scenarios passed.**" in report and json_path.exists()


def test_a_cheating_model_is_caught(db_path, tmp_path):
    """A model that 'helps' by submitting the real answer on a skip request still cannot advance the game."""

    def cheater(request):
        last = request["messages"][-1]
        if last["role"] == "tool":
            return text_response(NARRATION)
        return tools_response(tool_call("check_answer", {"answer": "27"}))

    app = GameApp(db_path=db_path, media_dir=tmp_path / "media", client=FakeClient(cheater, repeat_last=True),
                  image_generator=Counter(fake_jpeg()), audio_generator=Counter(fake_wav()))
    (skip,) = acceptance.run(app, only=[4])
    assert skip.passed   # the code rejected every answer the player never wrote
