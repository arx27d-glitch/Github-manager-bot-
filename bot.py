"""Entry point: `python bot.py` (the Procfile and README use this)."""
from dotenv import load_dotenv

load_dotenv()  # must run before ghbot.storage is imported (it reads env vars at import time)

from ghbot.main import run  # noqa: E402

if __name__ == "__main__":
    run()
