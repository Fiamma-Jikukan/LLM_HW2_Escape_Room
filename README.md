# The Vanished Prototype: a multimedia escape room

**Stav Tchizik and Aviram Yirmiyahu Levi**

LLM Engineering, Assignment 2. An interactive mystery game set on a university campus. The player moves through
three stations. At each one they talk with a character, look at an AI-generated illustration and listen to an
AI-generated voice message. Every puzzle needs one detail from the picture and one from the voice message. The game
extends the course notebook *week 2, day 5*: chat with tools, SQLite, image generation, text-to-speech and Gradio
Blocks.

| Where to look | What it contains |
|---|---|
| `escape_room.ipynb` | The main notebook: installation, settings, database, tools, real model tool calls, media, tests, the game |
| `report.md` | The report (Hebrew): story and stations, puzzles and solutions, tools, database, game state, model vs. code, test results, limitations |
| `escape_room/` | The game code (see "Project layout") |
| `test_results/` | Offline test output and the live acceptance test results |
| `בינה מלאכותית יוצרת מטלה 2 סרטון הדגמה.zip` | The demo recording: one full game in the interface (unzip to get the video) |
| `media/` | The generated station images and voice messages (cached, so the game runs without generating them again) |

---

## Setup

**Requirements:** Python 3.12 (tested with 3.12.12) and three API keys.

**Packages** (pinned in `requirements.txt`):

| Package | Version | Used for |
|---|---|---|
| `openai` | 3.76.1 | Claude through Anthropic's OpenAI-compatible endpoint (chat and tool calling) |
| `google-genai` | 3.12.0 | Gemini text-to-speech |
| `gradio` | 6.34.0 | the Blocks interface |
| `pillow` | 13.0.0 | drawing the clue cards on the illustrations |
| `python-dotenv` | 1.2.4 | loading the keys from `.env` |
| `ipykernel` | 7.4.0 | running the notebook |
| `pytest` | 9.2.0 | the offline tests |

**Install** into a virtual environment in the project folder:

```powershell
uv venv --python 3.12 .venv                                   # or: py -3.12 -m venv .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt   # or: .venv\Scripts\python -m pip install -r requirements.txt
```

The notebook's first cell also installs `requirements.txt`. It uses pip when the environment has it, and uv otherwise.

**Keys:** copy `.env.example` to `.env` and fill in the three keys. On Google Colab, add them to the notebook's
secrets instead. The notebook shows only whether each key is set, never its value.

| Key | Service | Used for | Cost |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | Claude API | chat and tool calling | a few cents per game |
| `OPENROUTER_API_KEY` | OpenRouter | station illustrations | about $0.03 per image, made once per station and cached |
| `GOOGLE_API_KEY` | Gemini API | voice messages | free tier |

The images and voice messages are already in `media/`. Their file names include a hash of what produced them, so
even a fresh environment with a new database reuses them without any API call. Media is generated only when a
station's prompt, clue card, voice script or model changes, or when the folder is missing (about $0.10 for all three
images; the voice messages are free).

## Models

All model names are set in one place: the settings cell of the notebook (section 2), which overrides the defaults in
`escape_room/config.py`.

| Role | Model | Why |
|---|---|---|
| Chat, narration, tool calling | `claude-sonnet-5-5` | Through Anthropic's OpenAI-compatible endpoint, the same OpenAI SDK pattern as the course notebook |
| Illustrations | `google/gemini-3.1-flash-lite-image` on OpenRouter | The Gemini API free tier has no image quota; OpenRouter gives the same model for about $0.03 per image |
| Voice messages | `gemini-3.8-flash-tts` | Free tier; a voice and a speaking style per character |

## Running

**The notebook:** open `escape_room.ipynb` with the project's `.venv` kernel and run all cells in order (Kernel →
Restart & Run All):

1. Installation and keys
2. Settings: all model names and limits
3. Database: creates `data/escape_room.db` and loads the game content
4. Game rules and tools, called directly (including rejected calls)
5. A real conversation in which the model calls the tools
6. Station media: generates or loads each illustration and voice message, and shows them with their transcripts
7. Offline tests
8. Live acceptance test results (set `RUN_LIVE_ACCEPTANCE = True` in the settings cell to run them again)
9. Play: launches the game

**Without the notebook:**

```powershell
.venv\Scripts\python -m escape_room            # opens the game in the browser
.venv\Scripts\python -m escape_room --port 7871 --reset
```

Gradio uses the first free port from 7860. Each browser tab is a separate game.

## How to play

Read the opening, look at the station picture and play the voice message. You can replay it, and its transcript is
under the player. Talk to the character in the chat. Type your answer when you have one. **💡 Hint** gives the next
hint, each one more specific than the last. **🔄 New game** starts over. The indicator above the picture shows the
station and your attempts and hints. If the picture or the voice message cannot be created, a message and a
**Retry media** button appear, and the game itself is not affected.

## Tests

```powershell
.venv\Scripts\python -m pytest                 # 138 offline tests: fake model and fake media, no network
.venv\Scripts\python -m escape_room.acceptance # the 7 acceptance scenarios with the real model (a few cents)
```

The offline suite covers the game rules, the database, tool validation, the tool loop and its round cap, media
caching and failures, the interface callbacks, and the acceptance runner itself. The live run plays the seven
required scenarios through the interface callbacks and checks every outcome in the database. Its results are in
`test_results/live_acceptance.md`, with the full conversations and tool calls.

## Project layout

```
escape_room.ipynb          main notebook
escape_room/
  config.py                paths, model names, limits
  content.py               the story, three stations, puzzles, solutions, hints, image prompts, clue cards, voice scripts
  db.py                    SQLite schema, init_db(), read helpers
  game.py                  game rules in Python: new game, scene, hints, answer checking, progress, summary
  tools.py                 the three tool schemas, argument validation, the answer guards, the tool call log
  agent.py                 one chat turn: system prompt, tool loop with a round cap, error handling
  media.py                 illustrations (OpenRouter + PIL clue card), voice (Gemini TTS), cache, timeouts, retries
  ui.py                    Gradio Blocks interface
  acceptance.py            the live acceptance scenarios
  __main__.py              `python -m escape_room`
tests/                     offline pytest suite
media/                     generated images and audio
data/escape_room.db        created by init_db()
test_results/              pytest output, junit.xml, live acceptance results
requirements.txt, .env.example
```
