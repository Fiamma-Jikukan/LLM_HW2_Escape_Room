"""Start the game without the notebook:  python -m escape_room [--port PORT] [--reset]"""

import argparse

from dotenv import load_dotenv

from . import config, db, ui


def main() -> None:
    parser = argparse.ArgumentParser(description="Run The Vanished Prototype escape room.")
    parser.add_argument("--port", type=int, default=None, help="server port (default: the first free one from 7860)")
    parser.add_argument("--reset", action="store_true", help="delete all saved games and media records first")
    args = parser.parse_args()

    load_dotenv(config.PROJECT_ROOT / ".env", override=True)
    db.init_db(reset=args.reset)
    ui.launch(server_port=args.port, inbrowser=True)


if __name__ == "__main__":
    main()
