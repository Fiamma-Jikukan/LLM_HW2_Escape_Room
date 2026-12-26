"""Gradio Blocks interface: chat, station image, voice message with transcript, station indicator and buttons.

Each browser tab keeps its own game id in gr.State, so two tabs are two separate games. The callbacks are methods
of GameApp and return plain values, so they can be tested without starting a server.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import gradio as gr

from . import agent, config, game, media
from .agent import TurnResult

HINT_MESSAGE = "Can I have a hint?"

CSS = """
#status-card {border-radius: 12px; padding: 4px 14px; background: var(--block-background-fill);}
#action-line {min-height: 2.2em;}
#media-warning {color: var(--error-text-color);}
"""


class GameApp:
    """Callbacks and settings for one running interface (shared by all tabs; each tab has its own game id)."""

    def __init__(
        self,
        *,
        db_path: Path | str | None = None,
        media_dir: Path | str | None = None,
        client: Any = None,
        image_generator: media.ImageGenerator | None = None,
        audio_generator: media.AudioGenerator | None = None,
    ):
        self.db_path = db_path
        self.media_dir = media_dir
        self._client = client
        self.image_generator = image_generator
        self.audio_generator = audio_generator

    # ---------- helpers ----------

    def client(self) -> Any:
        if self._client is None:
            self._client = agent.make_chat_client()
        return self._client

    def _media_kwargs(self) -> dict[str, Any]:
        return {
            "db_path": self.db_path,
            "media_dir": self.media_dir,
            "image_generator": self.image_generator,
            "audio_generator": self.audio_generator,
        }

    def station_media(self, game_id: str, retry: bool = False) -> tuple[Any, ...]:
        """(image path, audio path, transcript, media warning, retry button update) for the current station."""
        state = game.get_state(game_id, self.db_path)
        results = {}
        for kind in ("image", "audio"):
            previous = media.get_media(state.station_id, kind, **self._media_kwargs())
            if retry and not previous.ok:
                previous = media.get_media(state.station_id, kind, force=True, **self._media_kwargs())
            results[kind] = previous
        failed = [r for r in results.values() if not r.ok]
        if failed:
            names = {"image": "The picture", "audio": "The voice message"}
            lines = [f"⚠️ {names[r.kind]} could not be created: {r.error}" for r in failed]
            warning = "\n\n".join(lines) + "\n\nThe game is unchanged. Press **Retry media** to try again."
        else:
            warning = ""
        image, audio = results["image"], results["audio"]
        return (
            image.path if image.ok else None,
            audio.path if audio.ok else None,
            audio.transcript or "",
            warning,
            gr.update(visible=bool(failed)),
        )

    def status_text(self, game_id: str) -> str:
        """The station indicator: where the player is and the counters for this station."""
        state = game.get_state(game_id, self.db_path)
        dots = " ".join(
            "●" if i < state.position or state.finished else ("◉" if i == state.position else "○")
            for i in range(1, state.total_stations + 1)
        )
        if state.finished:
            return f"### 🏁 Mystery solved\n{dots}  ·  all {state.total_stations} stations complete\n\n`game {game_id[:8]}`"
        return (
            f"### Station {state.position} of {state.total_stations} · {state.station_title}\n"
            f"{dots}  ·  📍 {state.location}\n\n"
            f"Attempts here: **{state.attempts}**  ·  Hints used: **{state.hints_used}/{state.hints_total}**"
            f"  ·  `game {game_id[:8]}`"
        )

    @staticmethod
    def action_text(result: TurnResult) -> str:
        """One line that says what the last message did to the game, decided from the database and tool results."""
        if result.finished_now:
            return "🏁 **Correct, and the mystery is solved!**"
        if result.station_changed:
            after = result.state_after
            return f"✅ **Correct!** Station {after.position} unlocked: {after.station_title}"
        if result.error:
            return "⚠️ Connection problem: nothing in the game changed."
        for event in reversed(result.tool_events):
            r = event["result"]
            if event["tool"] == "check_answer" and event["ok"] and r.get("correct") is False:
                return f"❌ **Not right.** You stay at this station (attempt {r['attempts']})."
            if event["tool"] == "check_answer" and r.get("error") == "answer_not_from_player":
                return "ℹ️ No answer was checked. Type your answer in the chat."
            if event["tool"] == "get_hint" and event["ok"]:
                if r.get("hint"):
                    total = r["level"] + r["hints_remaining"]
                    return f"💡 Hint {r['level']} of {total} used."
                return "💡 No hints left for this station."
        return ""

    def summary_markdown(self, game_id: str) -> str:
        """The closing summary, built by code from the database (not by the model)."""
        s = game.summary(game_id, self.db_path)
        rows = "\n".join(
            f"| {st['position']} | {st['title']} | {st['attempts']} | {st['hints_used']} |" for st in s["stations"]
        )
        return (
            "**Case closed: your results**\n\n"
            "| # | Station | Attempts | Hints |\n|---|---|---|---|\n"
            f"{rows}\n| | **Total** | **{s['total_attempts']}** | **{s['total_hints']}** |"
        )

    # ---------- callbacks ----------

    def start_game(self) -> tuple[Any, ...]:
        """New game: new id, station 1, an empty chat with the opening narration, station 1 media."""
        game_id = game.new_game(self.db_path)
        state = game.get_state(game_id, self.db_path)
        intro = game.story_text("intro", self.db_path)
        opening = (
            f"**{game.story_text('title', self.db_path)}**\n\n{intro}\n\n"
            f"*You arrive at {state.location.lower()}. Look at the picture, play the voice message, and talk to "
            f"whoever is there. Say hello to begin.*"
        )
        history = [{"role": "assistant", "content": opening}]
        image, audio, transcript, warning, retry = self.station_media(game_id)
        return game_id, history, image, audio, transcript, self.status_text(game_id), "", warning, retry

    def add_user_message(self, message: str, history: list[dict[str, Any]] | None) -> tuple[str, list]:
        """Show the player's message in the chat right away and clear the textbox."""
        history = list(history or [])
        if message and message.strip():
            history.append({"role": "user", "content": message.strip()})
        return "", history

    def add_hint_request(self, history: list[dict[str, Any]] | None) -> list:
        """The Hint button: the same as typing a hint request, so the model's get_hint call records it."""
        return self.add_user_message(HINT_MESSAGE, history)[1]

    def respond(self, history: list[dict[str, Any]] | None, game_id: str | None) -> tuple[Any, ...]:
        """Answer the last user message, then refresh the media and indicator if the station changed."""
        history = list(history or [])
        if not game_id:
            game_id = game.new_game(self.db_path)
        if not history or history[-1].get("role") != "user":
            return (history, gr.update(), gr.update(), gr.update(), self.status_text(game_id), "", gr.update(), gr.update())

        message = agent.message_text(history[-1]["content"])
        try:
            result = agent.chat_turn(self.client(), game_id, history[:-1], message, db_path=self.db_path)
        except RuntimeError as e:  # for example a missing API key
            history.append({"role": "assistant", "content": f"⚠️ {e}"})
            return (history, gr.update(), gr.update(), gr.update(), self.status_text(game_id), "⚠️ The game master is unavailable.", gr.update(), gr.update())

        history.append({"role": "assistant", "content": result.reply})
        if result.finished_now:
            history.append({"role": "assistant", "content": self.summary_markdown(game_id)})

        if result.station_changed:
            image, audio, transcript, warning, retry = self.station_media(game_id)
        else:
            image, audio, transcript, warning, retry = gr.update(), gr.update(), gr.update(), gr.update(), gr.update()
        return (history, image, audio, transcript, self.status_text(game_id), self.action_text(result), warning, retry)

    def retry_media(self, game_id: str | None) -> tuple[Any, ...]:
        """Regenerate only the failed media of the current station. Never changes the game."""
        if not game_id:
            return gr.update(), gr.update(), gr.update(), gr.update(), gr.update(visible=False)
        return self.station_media(game_id, retry=True)

    # ---------- layout ----------

    def build(self) -> gr.Blocks:
        with gr.Blocks(title="The Vanished Prototype") as demo:
            game_id = gr.State(None)
            gr.Markdown("# 🔎 The Vanished Prototype\nA campus mystery in three stations: talk, look and listen.")
            with gr.Row(equal_height=False):
                with gr.Column(scale=6):
                    chatbot = gr.Chatbot(label="Conversation", height=560, buttons=["copy"])
                    with gr.Row():
                        message = gr.Textbox(
                            show_label=False, placeholder="Talk to the character or type your answer…",
                            scale=5, autofocus=True, submit_btn="Send",
                        )
                    with gr.Row():
                        hint_btn = gr.Button("💡 Hint", variant="secondary")
                        new_btn = gr.Button("🔄 New game", variant="stop")
                    action = gr.Markdown(elem_id="action-line")
                with gr.Column(scale=5):
                    status = gr.Markdown(elem_id="status-card")
                    image = gr.Image(label="Station", type="filepath", interactive=False, height=430)
                    audio = gr.Audio(label="Voice message (press play; replay any time)", type="filepath",
                                     interactive=False, autoplay=False)
                    with gr.Accordion("📝 Transcript of the voice message", open=False):
                        transcript = gr.Markdown()
                    media_warning = gr.Markdown(elem_id="media-warning")
                    retry_btn = gr.Button("↻ Retry media", visible=False)

            start_outputs = [game_id, chatbot, image, audio, transcript, status, action, media_warning, retry_btn]
            turn_outputs = [chatbot, image, audio, transcript, status, action, media_warning, retry_btn]

            demo.load(self.start_game, outputs=start_outputs)
            new_btn.click(self.start_game, outputs=start_outputs)
            message.submit(self.add_user_message, [message, chatbot], [message, chatbot]).then(
                self.respond, [chatbot, game_id], turn_outputs
            )
            hint_btn.click(self.add_hint_request, chatbot, chatbot).then(self.respond, [chatbot, game_id], turn_outputs)
            retry_btn.click(self.retry_media, game_id, [image, audio, transcript, media_warning, retry_btn])
        return demo


def build_ui(**kwargs: Any) -> gr.Blocks:
    """Create the interface. Keyword arguments go to GameApp (db_path, media_dir, client, generators)."""
    return GameApp(**kwargs).build()


def launch(**launch_kwargs: Any) -> gr.Blocks:
    """Build and launch the interface with the project's theme and styles."""
    demo = build_ui()
    launch_kwargs.setdefault("theme", gr.themes.Soft())
    launch_kwargs.setdefault("css", CSS)
    launch_kwargs.setdefault("allowed_paths", [str(config.MEDIA_DIR)])  # Gradio serves only allowed folders
    demo.launch(**launch_kwargs)
    return demo
