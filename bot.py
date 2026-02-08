# bot.py
import os
import logging
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

# ---------- Config (read from env) ----------
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID")  # e.g. @BITSexamBank

if not BOT_TOKEN:
    raise SystemExit("ERROR: BOT_TOKEN environment variable is not set.")
if not CHANNEL_ID:
    raise SystemExit("ERROR: CHANNEL_ID environment variable is not set.")

# ---------- Logging ----------
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# ---------- States ----------
PROGRAM, BATCH, EXAM_YEAR, COURSE, EXAM_TYPE, TEACHER, CREDITS, PHOTOS = range(8)

# ---------- Handlers ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [
            InlineKeyboardButton("Software", callback_data="Software"),
            InlineKeyboardButton("ITS", callback_data="ITS"),
        ]
    ]
    await update.message.reply_text(
        "Choose the department of the Exam you are sending:",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return PROGRAM


async def program_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["program"] = q.data
    keyboard = [
        [
            InlineKeyboardButton("1st", callback_data="1st"),
            InlineKeyboardButton("2nd", callback_data="2nd"),
        ],
        [
            InlineKeyboardButton("3rd", callback_data="3rd"),
            InlineKeyboardButton("4th", callback_data="4th"),
            InlineKeyboardButton("5th", callback_data="5th"),
        ],
    ]
    await q.edit_message_text(
        "Choose the BATCH Year you are on:", reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return BATCH


async def batch_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["batch"] = q.data
    await q.edit_message_text("Input the year of the exam you take (e.g. 2024):")
    return EXAM_YEAR


async def exam_year(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    # basic validation: numeric and reasonable length
    if not text.isdigit() or not (1900 < int(text) < 2100):
        await update.message.reply_text("Please enter a valid year (e.g. 2024).")
        return EXAM_YEAR
    context.user_data["exam_year"] = text
    await update.message.reply_text("Input the course name of the exam:")
    return COURSE


async def course_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["course"] = update.message.text.strip()
    keyboard = [
        [
            InlineKeyboardButton("Final Exam", callback_data="Final Exam"),
            InlineKeyboardButton("Mid Exam", callback_data="Mid Exam"),
            InlineKeyboardButton("Assignment", callback_data="Assignment"),
        ]
    ]
    await update.message.reply_text(
        "Select the type of exam:",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return EXAM_TYPE


async def exam_type_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["exam_type"] = q.data
    await q.edit_message_text("Teacher's name? (if you remember, else type N/A):")
    return TEACHER


async def teacher_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["teacher"] = update.message.text.strip()
    keyboard = [
        [InlineKeyboardButton("Yes", callback_data="Yes"), InlineKeyboardButton("No", callback_data="No")]
    ]
    await update.message.reply_text(
        "Do you want credits?",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return CREDITS


async def credits_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["credits"] = q.data
    context.user_data["photos"] = []
    await q.edit_message_text("Send exam photos. Send /done when finished.")
    return PHOTOS


async def collect_photos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.photo:
        await update.message.reply_text("Please send a photo file (image).")
        return PHOTOS
    # store highest-resolution file_id
    context.user_data.setdefault("photos", []).append(update.message.photo[-1].file_id)
    await update.message.reply_text("Photo received. Send more or /done.")


async def done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    d = context.user_data
    # build caption
    caption_lines = [
        "📝 Exam Submission",
        f"Department: {d.get('program', 'N/A')}",
        f"Batch Year: {d.get('batch', 'N/A')}",
        f"Exam Year: {d.get('exam_year', 'N/A')}",
        f"Course: {d.get('course', 'N/A')}",
        f"Exam Type: {d.get('exam_type', 'N/A')}",
        f"Teacher: {d.get('teacher', 'N/A')}",
    ]
    if d.get("credits") == "Yes":
        user = update.message.from_user
        user_id_or_name = f"@{user.username}" if user.username else str(user.id)
        caption_lines.append(f"Credits: {user_id_or_name}")
    caption = "\n".join(caption_lines)

    photos = d.get("photos", [])
    if not photos:
        await update.message.reply_text("No photos sent. Submission canceled.")
        context.user_data.clear()
        return ConversationHandler.END

    # prepare media group (Telegram allows up to 10)
    media = []
    # first photo carries the caption
    media.append(InputMediaPhoto(media=photos[0], caption=caption))
    for fid in photos[1:10]:
        media.append(InputMediaPhoto(media=fid))

    try:
        await context.bot.send_media_group(chat_id=CHANNEL_ID, media=media)
        await update.message.reply_text("Submitted successfully.")
        logger.info("Submission posted to channel %s", CHANNEL_ID)
    except Exception as e:
        logger.exception("Failed to post submission to channel: %s", e)
        await update.message.reply_text("Failed to post to channel. Contact admin.")
    finally:
        context.user_data.clear()

    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Submission canceled.")
    return ConversationHandler.END


# ---------- Main ----------
def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            PROGRAM: [CallbackQueryHandler(program_choice)],
            BATCH: [CallbackQueryHandler(batch_choice)],
            EXAM_YEAR: [MessageHandler(filters.TEXT & ~filters.COMMAND, exam_year)],
            COURSE: [MessageHandler(filters.TEXT & ~filters.COMMAND, course_name)],
            EXAM_TYPE: [CallbackQueryHandler(exam_type_choice)],
            TEACHER: [MessageHandler(filters.TEXT & ~filters.COMMAND, teacher_name)],
            CREDITS: [CallbackQueryHandler(credits_choice)],
            PHOTOS: [
                MessageHandler(filters.PHOTO, collect_photos),
                CommandHandler("done", done),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=True,  # avoids the PTBUserWarning about per_message=False
    )

    app.add_handler(conv)

    logger.info("Bot starting polling.")
    app.run_polling()


if __name__ == "__main__":
    main()
