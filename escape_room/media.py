"""Station media: the illustration (image model + clue card drawn with PIL) and the voice message (text-to-speech).

- artist: an OpenRouter image model paints the scene with no text in it. The values that decide the puzzle are
  then drawn by code from the station's overlay spec, as a card in the lower-right corner, so they are exact.
- talker: Gemini text-to-speech reads the station's audio script, which is stored in the database. The same script
  is the transcript shown to the player, so the recording and the transcript always match.
- Cache: each result is saved to disk and recorded in the `media` table with a hash of what produced it. It is
  reused for every turn and every game until the source changes. The raw illustration is kept separately, so a
  change to the clue card is re-drawn without a new image request.
- Failures: every generation call has a hard timeout. A failure is recorded with its error and can be retried. Media
  code never touches game progress.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import sqlite3
import threading
import urllib.error
import urllib.request
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from . import config, db

ImageGenerator = Callable[[str], bytes]
AudioGenerator = Callable[[str, str, str], bytes]   # (script, voice, style) -> WAV bytes

OVERLAY_VERSION = "1"   # bump when the card drawing code changes, so cached cards are re-drawn


class MediaError(RuntimeError):
    """A media generation step failed. The message is safe to show to the player (no keys)."""


@dataclass(frozen=True)
class MediaResult:
    """The outcome of getting one piece of media for a station."""

    station_id: int
    kind: str                 # "image" or "audio"
    status: str               # "ready" or "failed"
    path: str | None
    transcript: str | None    # audio only: who speaks and what they say
    error: str | None
    cached: bool

    @property
    def ok(self) -> bool:
        return self.status == "ready"


# ---------- helpers ----------

def _scrub(text: str) -> str:
    """Remove any API key values from an error message."""
    for name in ("OPENROUTER_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        value = os.getenv(name)
        if value:
            text = text.replace(value, "<key>")
    return text


def run_with_timeout(fn: Callable[[], Any], seconds: float) -> Any:
    """Run fn in a daemon thread and give up after `seconds`.

    Some SDK calls ignore their own timeout settings and can hang, so the limit is enforced here. A timed-out
    thread is left to finish in the background; being a daemon, it never keeps the program from exiting.
    """
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome["value"] = fn()
        except BaseException as e:  # passed to the caller below
            outcome["error"] = e

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise MediaError(f"timed out after {seconds:g} seconds")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def image_base_hash(station: sqlite3.Row) -> str:
    """What decides the raw illustration: the image model, the aspect ratio and the prompt."""
    return _hash("image-base", config.IMAGE_MODEL, config.IMAGE_ASPECT_RATIO, station["image_prompt"])


def image_hash(station: sqlite3.Row) -> str:
    """What decides the final picture: the raw illustration plus the clue card."""
    return _hash(image_base_hash(station), station["overlay_json"], OVERLAY_VERSION)


def audio_hash(station: sqlite3.Row) -> str:
    """What decides the voice message: the TTS model, the voice, the style and the script."""
    return _hash("audio", config.TTS_MODEL, station["audio_voice"], station["audio_style"], station["audio_script"])


def transcript(station: sqlite3.Row) -> str:
    """The transcript shown with the voice message: speaker and the exact script that was spoken."""
    return f"{station['audio_speaker']}:\n\u201c{station['audio_script']}\u201d"


# ---------- generators (real APIs) ----------

def openrouter_image(prompt: str) -> bytes:
    """Generate an illustration with the configured OpenRouter image model. Returns the image file bytes."""
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        raise MediaError("OPENROUTER_API_KEY is not set, so images cannot be generated.")
    payload = {
        "model": config.IMAGE_MODEL,
        "prompt": prompt,
        "aspect_ratio": config.IMAGE_ASPECT_RATIO,
        "response_format": "b64_json",
    }
    request = urllib.request.Request(
        config.OPENROUTER_IMAGES_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=config.MEDIA_TIMEOUT_SECONDS) as response:
            body = json.load(response)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise MediaError(_scrub(f"image service returned HTTP {e.code}: {detail}")) from None
    except urllib.error.URLError as e:
        raise MediaError(_scrub(f"could not reach the image service: {e.reason}")) from None
    return decode_openrouter_image(body)


def decode_openrouter_image(body: dict[str, Any]) -> bytes:
    """Extract the image bytes from an OpenRouter images response."""
    try:
        return base64.b64decode(body["data"][0]["b64_json"])
    except (KeyError, IndexError, TypeError, ValueError):
        raise MediaError("the image service returned no image") from None


def make_tts_client(api_key: str | None = None) -> Any:
    """Gemini client for text-to-speech (key from GOOGLE_API_KEY). TTS needs the v1beta API version."""
    from google import genai

    key = api_key or os.getenv("GOOGLE_API_KEY")
    if not key:
        raise MediaError("GOOGLE_API_KEY is not set, so voice messages cannot be generated.")
    return genai.Client(api_key=key, http_options={"api_version": config.GEMINI_API_VERSION})


def gemini_tts(script: str, voice: str, style: str, client: Any = None) -> bytes:
    """Speak `script` with a Gemini voice in the given style. Returns a complete WAV file."""
    client = client or make_tts_client()
    text_part: dict[str, Any] = {"type": "text", "text": script}
    if style:
        text_part["annotations"] = [{"type": "speech_metadata", "style": style}]
    try:
        interaction = client.interactions.create(
            model=config.TTS_MODEL,
            input=[{"type": "user_input", "content": [text_part]}],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": voice}]},
        )
        return base64.b64decode(interaction.output_audio.data)
    except MediaError:
        raise
    except Exception as e:
        raise MediaError(_scrub(f"voice generation failed: {type(e).__name__}: {e}"[:400])) from None


# ---------- clue cards ----------

def _font(size: float) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=max(10, round(size)))


def _card_origin(img_size: tuple[int, int], card_size: tuple[int, int], anchor: str, margin: int) -> tuple[int, int]:
    width, height = img_size
    cw, ch = card_size
    x = margin if "left" in anchor else width - cw - margin
    y = margin if "top" in anchor else height - ch - margin
    return x, y


def _draw_card(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], fill, outline, s: float) -> None:
    x0, y0, x1, y1 = box
    shadow = round(7 * s)
    draw.rounded_rectangle([x0 + shadow, y0 + shadow, x1 + shadow, y1 + shadow], round(14 * s), fill=(0, 0, 0, 90))
    draw.rounded_rectangle(box, round(14 * s), fill=fill, outline=outline, width=max(2, round(3 * s)))


def _star(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color) -> None:
    points = []
    for i in range(10):
        radius = r if i % 2 == 0 else r * 0.45
        angle = -math.pi / 2 + i * math.pi / 5
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    draw.polygon(points, fill=color)


def _moon(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color, background) -> None:
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)
    off = r * 0.45
    draw.ellipse([cx - r + off, cy - r - off * 0.35, cx + r + off, cy + r - off * 0.35], fill=background)


def _bolt(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color) -> None:
    shape = [(0.15, -1.0), (-0.55, 0.12), (-0.05, 0.12), (-0.25, 1.0), (0.55, -0.2), (0.05, -0.2), (0.35, -1.0)]
    draw.polygon([(cx + x * r, cy + y * r) for x, y in shape], fill=color)


def _swatch_list(img: Image.Image, spec: dict[str, Any], s: float) -> Image.Image:
    title_font, font = _font(30 * s), _font(27 * s)
    pad, row_h, sw, gap = round(22 * s), round(46 * s), round(30 * s), round(28 * s)
    items = spec["items"]
    label_w = max(font.getlength(i["label"]) for i in items)
    value_w = max(font.getlength(i["value"]) for i in items)
    card_w = round(pad + sw + 14 * s + label_w + gap + value_w + pad)
    card_h = round(pad * 2 + 46 * s + row_h * len(items))
    x0, y0 = _card_origin(img.size, (card_w, card_h), spec.get("anchor", "bottom-right"), round(28 * s))

    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    ink = (40, 30, 20)
    _draw_card(d, (x0, y0, x0 + card_w, y0 + card_h), (250, 244, 228, 245), (120, 95, 60), s)
    d.text((x0 + pad, y0 + pad), spec["title"], font=title_font, fill=(60, 45, 30))
    rule_y = y0 + pad + round(40 * s)
    d.line([x0 + pad, rule_y, x0 + card_w - pad, rule_y], fill=(150, 125, 90), width=max(1, round(2 * s)))
    for i, item in enumerate(items):
        y = y0 + pad + round(54 * s) + i * row_h
        d.rounded_rectangle([x0 + pad, y, x0 + pad + sw, y + sw], round(5 * s), fill=item["color"], outline=ink, width=2)
        d.text((x0 + pad + sw + round(14 * s), y + 1), item["label"], font=font, fill=ink)
        d.text((x0 + card_w - pad, y + 1), item["value"], font=font, fill=ink, anchor="ra")
    return Image.alpha_composite(img, layer)


def _symbol_legend(img: Image.Image, spec: dict[str, Any], s: float) -> Image.Image:
    title_font, font = _font(30 * s), _font(40 * s)
    pad, row_h, box = round(24 * s), round(64 * s), round(48 * s)
    items = spec["items"]
    eq_w = max(font.getlength(f"=  {i['value']}") for i in items)
    card_w = round(max(pad + box + 26 * s + eq_w + pad, pad * 2 + title_font.getlength(spec["title"])) + 40 * s)
    card_h = round(pad * 2 + 46 * s + row_h * len(items))
    x0, y0 = _card_origin(img.size, (card_w, card_h), spec.get("anchor", "bottom-right"), round(28 * s))

    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    board, marker = (250, 250, 248, 250), (28, 48, 120)
    _draw_card(d, (x0, y0, x0 + card_w, y0 + card_h), board, (150, 150, 160), s)
    d.text((x0 + pad, y0 + pad), spec["title"], font=title_font, fill=(90, 90, 100))
    rule_y = y0 + pad + round(40 * s)
    d.line([x0 + pad, rule_y, x0 + card_w - pad, rule_y], fill=(190, 190, 200), width=max(1, round(2 * s)))
    for i, item in enumerate(items):
        top = y0 + pad + round(56 * s) + i * row_h
        cx, cy, r = x0 + pad + box / 2, top + box / 2, box / 2
        symbol = item["symbol"]
        if symbol == "star":
            _star(d, cx, cy, r, marker)
        elif symbol == "moon":
            _moon(d, cx, cy, r * 0.9, marker, board)
        elif symbol == "bolt":
            _bolt(d, cx, cy, r, marker)
        else:
            raise ValueError(f"unknown symbol {symbol!r}")
        d.text((x0 + pad + box + round(26 * s), cy), f"=  {item['value']}", font=font, fill=marker, anchor="lm")
    return Image.alpha_composite(img, layer)


def _floor_plan(img: Image.Image, spec: dict[str, Any], s: float) -> Image.Image:
    title_font, letter_font, name_font, exit_font = _font(30 * s), _font(34 * s), _font(19 * s), _font(19 * s)
    booths = spec["booths"]
    pad, gap = round(22 * s), round(10 * s)
    booth_w = round(max(max(name_font.getlength(b["team"]) for b in booths) + 18 * s, 84 * s))
    booth_h = round(84 * s)
    room_w = len(booths) * booth_w + (len(booths) + 1) * gap
    room_h = booth_h + round(70 * s)
    card_w = room_w + 2 * pad
    card_h = round(pad + 46 * s + room_h + 44 * s + pad)
    x0, y0 = _card_origin(img.size, (card_w, card_h), spec.get("anchor", "bottom-right"), round(28 * s))

    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    paper, line = (232, 240, 250, 248), (40, 70, 120)
    _draw_card(d, (x0, y0, x0 + card_w, y0 + card_h), paper, line, s)
    d.text((x0 + pad, y0 + pad), spec["title"], font=title_font, fill=line)

    rx0, ry0 = x0 + pad, y0 + pad + round(46 * s)
    rx1, ry1 = rx0 + room_w, ry0 + room_h
    d.rectangle([rx0, ry0, rx1, ry1], outline=line, width=max(2, round(3 * s)))
    booth_top = ry0 + round(22 * s)
    exit_center = None
    for i, booth in enumerate(booths):
        bx0 = rx0 + gap + i * (booth_w + gap)
        d.rectangle([bx0, booth_top, bx0 + booth_w, booth_top + booth_h], fill=(255, 255, 255, 255), outline=line, width=2)
        cx = bx0 + booth_w / 2
        d.text((cx, booth_top + round(30 * s)), booth["id"], font=letter_font, fill=line, anchor="mm")
        d.text((cx, booth_top + round(64 * s)), booth["team"], font=name_font, fill=(60, 60, 70), anchor="mm")
        if booth["id"] == spec["fire_exit_beside"]:
            exit_center = cx
    if exit_center is None:
        raise ValueError("fire_exit_beside must name one of the booths")

    # The fire exit: a door gap in the bottom wall directly below the named booth, with a green sign.
    door_half = booth_w / 2 - round(6 * s)
    d.line([exit_center - door_half, ry1, exit_center + door_half, ry1], fill=paper, width=max(4, round(6 * s)))
    sign_w = max(booth_w - round(8 * s), round(exit_font.getlength("FIRE EXIT") + 20 * s))
    sign_h = round(30 * s)
    sy0 = ry1 + round(8 * s)
    d.rounded_rectangle(
        [exit_center - sign_w / 2, sy0, exit_center + sign_w / 2, sy0 + sign_h], round(5 * s), fill=(0, 135, 70, 255)
    )
    d.text((exit_center, sy0 + sign_h / 2), "FIRE EXIT", font=exit_font, fill=(255, 255, 255), anchor="mm")
    return Image.alpha_composite(img, layer)


_RENDERERS = {"swatch_list": _swatch_list, "symbol_legend": _symbol_legend, "floor_plan": _floor_plan}


def render_overlay(image: Image.Image, spec: dict[str, Any]) -> Image.Image:
    """Draw the station's clue card onto the illustration. Returns a new RGB image of the same size."""
    renderer = _RENDERERS.get(spec.get("type"))
    if renderer is None:
        raise ValueError(f"unknown overlay type {spec.get('type')!r}")
    base = image.convert("RGBA")
    scale = base.width / 1024
    return renderer(base, spec, scale).convert("RGB")


# ---------- cache and orchestration ----------

def _record(conn: sqlite3.Connection, station_id: int, kind: str, status: str, path: str | None,
            text: str | None, source_hash: str, error: str | None) -> None:
    conn.execute(
        "INSERT INTO media (station_id, kind, status, path, transcript, source_hash, error, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(station_id, kind) DO UPDATE SET status = excluded.status, path = excluded.path, "
        "transcript = excluded.transcript, source_hash = excluded.source_hash, error = excluded.error, "
        "created_at = excluded.created_at",
        (station_id, kind, status, path, text, source_hash, error, db.now_iso()),
    )


def _make_image(station: sqlite3.Row, media_dir: Path, generate: ImageGenerator, timeout: float) -> Path:
    base_path = media_dir / f"station_{station['id']}_base_{image_base_hash(station)[:12]}.img"
    if not base_path.exists():
        data = run_with_timeout(lambda: generate(station["image_prompt"]), timeout)
        try:
            Image.open(io.BytesIO(data)).verify()
        except Exception:
            raise MediaError("the image service returned data that is not an image") from None
        base_path.write_bytes(data)
    with Image.open(base_path) as base:
        final = render_overlay(base, db.overlay(station))
    out = media_dir / f"station_{station['id']}.png"
    final.save(out)
    return out


def _valid_wav(data: bytes) -> bool:
    try:
        with wave.open(io.BytesIO(data)) as wav:
            return wav.getnframes() > 0
    except Exception:
        return False


def _make_audio(station: sqlite3.Row, media_dir: Path, generate: AudioGenerator, timeout: float,
                force: bool = False) -> Path:
    # The file name carries the source hash, so a recording that already exists for exactly this script, voice and
    # model is reused even when the database is new (for example in a fresh environment).
    out = media_dir / f"station_{station['id']}_{audio_hash(station)[:12]}.wav"
    if not force and out.exists() and _valid_wav(out.read_bytes()):
        return out
    data = run_with_timeout(
        lambda: generate(station["audio_script"], station["audio_voice"], station["audio_style"]), timeout
    )
    if not _valid_wav(data):
        raise MediaError("the voice service returned data that is not a WAV recording")
    out.write_bytes(data)
    return out


def get_media(
    station_id: int,
    kind: str,
    *,
    db_path: Path | str | None = None,
    media_dir: Path | str | None = None,
    force: bool = False,
    image_generator: ImageGenerator | None = None,
    audio_generator: AudioGenerator | None = None,
    timeout: float | None = None,
) -> MediaResult:
    """Return the station's image or audio, generating it only if there is no valid cached copy.

    `force=True` regenerates even when a cached copy exists (used by the retry button only after a failure, or to
    refresh content). A failure is recorded and returned, never raised, and never changes game progress.
    """
    if kind not in ("image", "audio"):
        raise ValueError("kind must be 'image' or 'audio'")
    timeout = config.MEDIA_TIMEOUT_SECONDS if timeout is None else timeout
    folder = Path(media_dir) if media_dir is not None else config.MEDIA_DIR
    folder.mkdir(parents=True, exist_ok=True)

    with db.connection(db_path) as conn:
        station = db.get_station(conn, station_id)
        if station is None:
            raise KeyError(f"station {station_id} not found")
        wanted = image_hash(station) if kind == "image" else audio_hash(station)
        text = transcript(station) if kind == "audio" else None
        row = conn.execute("SELECT * FROM media WHERE station_id = ? AND kind = ?", (station_id, kind)).fetchone()

    if (not force and row is not None and row["status"] == "ready" and row["source_hash"] == wanted
            and row["path"] and Path(row["path"]).exists()):
        return MediaResult(station_id, kind, "ready", row["path"], text, None, cached=True)

    try:
        if kind == "image":
            path = _make_image(station, folder, image_generator or openrouter_image, timeout)
        else:
            path = _make_audio(station, folder, audio_generator or gemini_tts, timeout, force)
    except Exception as e:
        message = _scrub(str(e) if isinstance(e, MediaError) else f"{type(e).__name__}: {e}")[:400]
        with db.connection(db_path) as conn:
            _record(conn, station_id, kind, "failed", None, text, wanted, message)
        return MediaResult(station_id, kind, "failed", None, text, message, cached=False)

    with db.connection(db_path) as conn:
        _record(conn, station_id, kind, "ready", str(path), text, wanted, None)
    return MediaResult(station_id, kind, "ready", str(path), text, None, cached=False)


def get_station_media(station_id: int, **kwargs: Any) -> dict[str, MediaResult]:
    """Both pieces of media for a station: {"image": ..., "audio": ...}."""
    return {kind: get_media(station_id, kind, **kwargs) for kind in ("image", "audio")}


def pregenerate_all(**kwargs: Any) -> list[MediaResult]:
    """Generate (or confirm cached) media for every station, so the game starts without waiting."""
    with db.connection(kwargs.get("db_path")) as conn:
        ids = [row["id"] for row in db.list_stations(conn)]
    return [result for sid in ids for result in get_station_media(sid, **kwargs).values()]
