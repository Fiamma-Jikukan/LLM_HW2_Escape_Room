"""Central settings: file locations, model names and limits.

The notebook's configuration cell imports these values and may override them. API keys are read from the
environment (or a local .env file); they are never stored in code.
"""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
MEDIA_DIR = PROJECT_ROOT / "media"
DB_PATH = DATA_DIR / "escape_room.db"

# Chat and tool calling: Claude through Anthropic's OpenAI-compatible endpoint.
CHAT_MODEL = "claude-sonnet-5-5"
ANTHROPIC_BASE_URL = "https://api.anthropic.com/v1/"
CHAT_MAX_TOKENS = 2000       # Claude 5 models think by default, and thinking counts toward this limit
CHAT_TIMEOUT_SECONDS = 60

# Station illustrations: an image model on OpenRouter. It returns JPEG bytes as base64.
IMAGE_MODEL = "google/gemini-3.1-flash-lite-image"
OPENROUTER_IMAGES_URL = "https://openrouter.ai/api/v1/images"
IMAGE_ASPECT_RATIO = "1:1"

# Voice messages: Gemini text-to-speech. It returns a complete WAV file (24 kHz, mono, 16-bit).
TTS_MODEL = "gemini-3.8-flash-tts"
GEMINI_API_VERSION = "v1beta"

# Limits
MAX_TOOL_ROUNDS = 3          # model <-> tool round trips allowed for one player message
MAX_ANSWER_LENGTH = 100      # characters accepted in a check_answer argument
MEDIA_TIMEOUT_SECONDS = 90   # hard limit for one image or audio generation call
