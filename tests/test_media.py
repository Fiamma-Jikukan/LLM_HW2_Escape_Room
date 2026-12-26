"""Tests for station media: clue cards, caching, timeouts and failure handling. No network: fake generators."""

import base64
import dataclasses
import io
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from escape_room import db, game, media
from escape_room.content import STATIONS


def fake_jpeg(color=(90, 120, 150), size=(1024, 1024)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


def fake_wav(seconds=0.2) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00\x00" * int(24000 * seconds))
    return buffer.getvalue()


class Counter:
    """A fake generator that counts its calls."""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.fixture
def media_dir(tmp_path):
    return tmp_path / "media"


def get(db_path, media_dir, station_id, kind, **kwargs):
    return media.get_media(station_id, kind, db_path=db_path, media_dir=media_dir, **kwargs)


# ---------- clue cards ----------

@pytest.mark.parametrize("station", STATIONS, ids=lambda s: s.slug)
def test_overlay_draws_in_the_lower_right_only(station):
    base = Image.new("RGB", (1024, 1024), (90, 120, 150))
    out = media.render_overlay(base, station.overlay)
    assert out.size == base.size and out.mode == "RGB"
    assert out.getpixel((40, 40)) == base.getpixel((40, 40))           # top-left untouched
    corner = out.crop((700, 700, 1000, 1000))
    assert corner.getcolors(100000) and len(corner.getcolors(100000)) > 5  # something was drawn there


def test_overlay_scales_with_image_size():
    small = media.render_overlay(Image.new("RGB", (512, 512), "black"), STATIONS[0].overlay)
    assert small.size == (512, 512)


def test_unknown_overlay_or_symbol_is_rejected():
    base = Image.new("RGB", (256, 256))
    with pytest.raises(ValueError):
        media.render_overlay(base, {"type": "hologram"})
    with pytest.raises(ValueError):
        media.render_overlay(base, {"type": "symbol_legend", "title": "X", "items": [{"symbol": "comet", "value": "9"}]})


# ---------- generation and cache ----------

def test_image_is_generated_once_then_cached(db_path, media_dir):
    gen = Counter(fake_jpeg())
    first = get(db_path, media_dir, 1, "image", image_generator=gen)
    second = get(db_path, media_dir, 1, "image", image_generator=gen)
    assert first.ok and not first.cached and second.ok and second.cached
    assert len(gen.calls) == 1 and gen.calls[0][0] == STATIONS[0].image_prompt
    with Image.open(first.path) as img:
        assert img.size == (1024, 1024)


def test_audio_is_generated_once_with_transcript(db_path, media_dir):
    gen = Counter(fake_wav())
    first = get(db_path, media_dir, 2, "audio", audio_generator=gen)
    second = get(db_path, media_dir, 2, "audio", audio_generator=gen)
    assert first.ok and second.cached and len(gen.calls) == 1
    s = STATIONS[1]
    assert gen.calls[0] == (s.audio_script, s.audio_voice, s.audio_style)
    assert s.audio_script in first.transcript and s.audio_speaker in first.transcript


def test_force_regenerates(db_path, media_dir):
    gen = Counter(fake_wav())
    get(db_path, media_dir, 1, "audio", audio_generator=gen)
    again = get(db_path, media_dir, 1, "audio", audio_generator=gen, force=True)
    assert again.ok and not again.cached and len(gen.calls) == 2


def test_changed_prompt_regenerates_but_changed_card_reuses_the_illustration(db_path, media_dir):
    gen = Counter(fake_jpeg())
    get(db_path, media_dir, 1, "image", image_generator=gen)

    new_card = dict(STATIONS[0].overlay, title="SHELF SLIP")
    db.init_db(db_path, stations=(dataclasses.replace(STATIONS[0], overlay=new_card), *STATIONS[1:]))
    redrawn = get(db_path, media_dir, 1, "image", image_generator=gen)
    assert redrawn.ok and not redrawn.cached and len(gen.calls) == 1     # card re-drawn, no new image request

    new_prompt = dataclasses.replace(STATIONS[0], image_prompt=STATIONS[0].image_prompt + " Snowy night.")
    db.init_db(db_path, stations=(new_prompt, *STATIONS[1:]))
    get(db_path, media_dir, 1, "image", image_generator=gen)
    assert len(gen.calls) == 2


def test_deleted_file_is_regenerated(db_path, media_dir):
    gen = Counter(fake_wav())
    first = get(db_path, media_dir, 3, "audio", audio_generator=gen)
    Path(first.path).unlink()
    assert get(db_path, media_dir, 3, "audio", audio_generator=gen).ok
    assert len(gen.calls) == 2


def test_pregenerate_all(db_path, media_dir):
    results = media.pregenerate_all(
        db_path=db_path, media_dir=media_dir, image_generator=Counter(fake_jpeg()), audio_generator=Counter(fake_wav())
    )
    assert len(results) == 6 and all(r.ok for r in results)


# ---------- failures ----------

def test_failure_is_recorded_and_retry_succeeds(db_path, media_dir):
    gid = game.new_game(db_path)
    failed = get(db_path, media_dir, 1, "image", image_generator=Counter(media.MediaError("image service returned HTTP 402")))
    assert failed.status == "failed" and "402" in failed.error and failed.path is None
    with db.connection(db_path) as conn:
        row = conn.execute("SELECT status, error FROM media WHERE station_id = 1 AND kind = 'image'").fetchone()
    assert row["status"] == "failed" and "402" in row["error"]

    retry = get(db_path, media_dir, 1, "image", image_generator=Counter(fake_jpeg()))
    assert retry.ok
    state = game.get_state(gid, db_path)
    assert (state.position, state.attempts, state.hints_used) == (1, 0, 0)   # media never moves the game


def test_failed_audio_still_has_a_transcript(db_path, media_dir):
    result = get(db_path, media_dir, 1, "audio", audio_generator=Counter(RuntimeError("boom")))
    assert result.status == "failed" and "boom" in result.error
    assert STATIONS[0].audio_script in result.transcript


def test_hanging_generator_times_out(db_path, media_dir):
    def hang(*_):
        time.sleep(5)

    start = time.monotonic()
    result = get(db_path, media_dir, 1, "audio", audio_generator=hang, timeout=0.3)
    assert result.status == "failed" and "timed out" in result.error
    assert time.monotonic() - start < 2


@pytest.mark.parametrize("kind, junk", [("image", b"not an image"), ("audio", b"not a wav")])
def test_invalid_bytes_are_rejected(db_path, media_dir, kind, junk):
    gen = Counter(junk)
    result = get(db_path, media_dir, 1, kind, image_generator=gen, audio_generator=gen)
    assert result.status == "failed"
    assert not list(media_dir.glob("station_1*.png")) and not list(media_dir.glob("station_1*.wav"))


def test_errors_never_contain_api_keys(db_path, media_dir, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret-123")
    gen = Counter(RuntimeError("bad key sk-or-secret-123 rejected"))
    result = get(db_path, media_dir, 1, "image", image_generator=gen)
    assert "sk-or-secret-123" not in result.error and "<key>" in result.error


def test_missing_keys_give_clear_errors(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(media.MediaError, match="OPENROUTER_API_KEY"):
        media.openrouter_image("a library")
    with pytest.raises(media.MediaError, match="GOOGLE_API_KEY"):
        media.make_tts_client()


# ---------- API response parsing ----------

def test_decode_openrouter_image():
    data = fake_jpeg()
    body = {"data": [{"b64_json": base64.b64encode(data).decode(), "media_type": "image/jpeg"}]}
    assert media.decode_openrouter_image(body) == data
    with pytest.raises(media.MediaError):
        media.decode_openrouter_image({"data": []})


def test_gemini_tts_request_shape_and_decoding():
    wav = fake_wav()
    seen = {}

    def create(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(output_audio=SimpleNamespace(data=base64.b64encode(wav).decode()))

    client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    assert media.gemini_tts("Hello there", "Kore", "calm", client=client) == wav
    assert seen["generation_config"] == {"speech_config": [{"voice": "Kore"}]}
    part = seen["input"][0]["content"][0]
    assert part["text"] == "Hello there" and part["annotations"][0]["style"] == "calm"
    assert seen["response_format"] == {"type": "audio"}


def test_fresh_database_reuses_existing_media_files_without_api_calls(db_path, media_dir, tmp_path):
    image_gen, audio_gen = Counter(fake_jpeg()), Counter(fake_wav())
    media.pregenerate_all(db_path=db_path, media_dir=media_dir, image_generator=image_gen, audio_generator=audio_gen)
    assert (len(image_gen.calls), len(audio_gen.calls)) == (3, 3)

    fresh_db = db.init_db(tmp_path / "fresh.db")   # e.g. a new environment that has the media/ folder
    results = media.pregenerate_all(db_path=fresh_db, media_dir=media_dir, image_generator=image_gen, audio_generator=audio_gen)
    assert all(r.ok for r in results)
    assert (len(image_gen.calls), len(audio_gen.calls)) == (3, 3)   # nothing generated again
