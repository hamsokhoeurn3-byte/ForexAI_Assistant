import logging
from logging.handlers import RotatingFileHandler

import config
from storage import db
from telegram_bot.bot import build_app


def main():
    config.validate()
    config.LOG_PATH.parent.mkdir(exist_ok=True)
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
    build_app().run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
