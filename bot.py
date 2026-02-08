#!/usr/bin/env python3
"""
bot.py — telegram bot compatible with python-telegram-bot v20+
Usage:
  export BOT_TOKEN="123:ABC..."
  python bot.py
"""

import os
import logging
logger = logging.getLogger(__name__)
try:
    import telegram
    logger.info("telegram module: %s", telegram.__name__)
    logger.info("python-telegram-bot version: %s", getattr(telegram, "__version__", "unknown"))
except Exception as e:
    logger.exception("Failed to inspect telegram package: %s", e)
from pathlib import Path
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# Configure logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Read token from environment
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is not set")

UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Respond to /start"""
    user = update.effective_user
    name = user.first_name if user else "there"
    await update.message.reply_text(
        f"Hi {name}. Send a photo of a past exam and I'll save it for the archive.\n"
        "Make sure you only upload exams that are allowed to be shared."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Respond to /help"""
    await update.message.reply_text(
        "Commands:\n"
        "/start - Start the bot\n"
        "/help - Show this message\n\n"
        "Just send a photo to upload a past exam. Files are stored on the bot host."
    )


async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Save the highest-resolution photo to disk."""
    if not update.message or not update.message.photo:
        # This should not normally happen because the handler filters photos,
        # but guard defensively.
        return

    try:
        photo_sizes = update.message.photo
        largest_photo = photo_sizes[-1]  # highest resolution
        file = await largest_photo.get_file()

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        user_id = update.effective_user.id if update.effective_user else "anon"
        filename = f"{user_id}_{timestamp}.jpg"
        save_path = UPLOAD_DIR / filename

        # download_to_drive is async in PTB v20+; provide path as str
        await file.download_to_drive(str(save_path))

        logger.info("Saved photo from user %s to %s", user_id, save_path)
        await update.message.reply_text(
            f"Saved your photo as `{filename}`.\n"
            "Thanks — make sure this is a past/allowed exam before sharing."
        )
    except Exception as e:
        logger.exception("Failed to save photo: %s", e)
        await update.message.reply_text("Sorry — I couldn't save that file. Try again.")


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Simple fallback for text messages."""
    await update.message.reply_text(
        "Send a photo of a past exam to upload it. Use /help for more info."
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log errors raised by handlers."""
    logger.exception("Exception while handling an update: %s", context.error)


def main() -> None:
    """Start the bot using Application (PTB v20+)."""
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    # Commands
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))

    # Photo uploads: use filters.PHOTO
    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))

    # Fallback text handler
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

    # Error handler
    app.add_error_handler(error_handler)

    # Start polling (blocking)
    logger.info("Bot starting (polling)...")
    app.run_polling(stop_signals=None)  # default signals are fine; override if needed


if __name__ == "__main__":
    main()
