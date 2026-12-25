import logging
import os
from logging.handlers import RotatingFileHandler

import config
from storage import db
from telegram_bot.bot import build_app


def _lock_file(handle):
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def acquire_instance_lock(lock_path=None):
    """Ensure only one bot process polls Telegram at a time."""
    path = lock_path or (config.LOG_PATH.parent / "bot.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+", encoding="utf-8")
    try:
        handle.seek(0)
        _lock_file(handle)
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
    except OSError as exc:
        handle.close()
        raise SystemExit("Forex AI Assistant is already running.") from exc
    return handle


def main():
    config.validate()
    config.LOG_PATH.parent.mkdir(exist_ok=True)
    lock_handle = acquire_instance_lock()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=[logging.StreamHandler(),
                  RotatingFileHandler(config.LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")])
    # httpx logs full URLs, which would include your Telegram bot token
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not config.TELEGRAM_BOT_TOKEN:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN. Edit the .env file first.")
    db.init()
    print("Forex AI Assistant is running. Press Ctrl+C to stop.")
    # drop_pending_updates: never act on old commands sent while the bot was off
    try:
        build_app().run_polling(drop_pending_updates=True)
    finally:
        lock_handle.close()


if __name__ == "__main__":
    main()
