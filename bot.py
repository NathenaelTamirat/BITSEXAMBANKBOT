# bot.py
import os
import logging
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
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
(
    PROGRAM,
    BATCH,
    EXAM_YEAR,
    COURSE,
    EXAM_TYPE,
    EXAM_TYPE_OTHER,
    TEACHER,
    CREDITS,
    REMARK_OPTION,
    REMARK_TEXT,
    PHOTOS,
) = range(11)

# ---------- Handlers ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data:
        logger.info(
            "Restarting submission for user %s: previous progress cleared.",
            update.message.from_user.id,
        )
        context.user_data.clear()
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
        ],
        [
            InlineKeyboardButton("Assignment", callback_data="Assignment"),
            InlineKeyboardButton("Quiz", callback_data="Quiz"),
            InlineKeyboardButton("Other", callback_data="Other"),
        ],
    ]
    await update.message.reply_text(
        "Select the type of exam:",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return EXAM_TYPE


async def exam_type_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "Other":
        await q.edit_message_text(
            "Input the type of exam (up to 1000 characters):"
        )
        return EXAM_TYPE_OTHER
    context.user_data["exam_type"] = q.data
    await q.edit_message_text("Teacher's name? (if you remember, else type N/A):")
    return TEACHER


async def exam_type_other(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if len(text) > 1000:
        await update.message.reply_text(
            f"Exam type too long ({len(text)} characters). Maximum is 1000 characters."
        )
        return EXAM_TYPE_OTHER
    context.user_data["exam_type"] = text
    await update.message.reply_text("Teacher's name? (if you remember, else type N/A):")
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
    keyboard = [
        [
            InlineKeyboardButton("Add Remark", callback_data="add_remark"),
            InlineKeyboardButton("No Remark", callback_data="no_remark"),
        ]
    ]
    await q.edit_message_text(
        "Do you want to add a remark?", reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return REMARK_OPTION


async def remark_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "add_remark":
        await q.edit_message_text(
            "Send your remark (up to 5000 characters), or /skip to continue:"
        )
        return REMARK_TEXT
    context.user_data["photos"] = []
    await q.edit_message_text("Send exam photos. Send /done when finished.")
    return PHOTOS


async def remark_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if len(text) > 5000:
        await update.message.reply_text(
            f"Remark too long ({len(text)} characters). Maximum is 5000 characters."
        )
        return REMARK_TEXT
    context.user_data["remark"] = text
    context.user_data["photos"] = []
    await update.message.reply_text("Send exam photos. Send /done when finished.")
    return PHOTOS


async def remark_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["photos"] = []
    await update.message.reply_text("Send exam photos. Send /done when finished.")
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

    # Remark (up to 5000 chars). Telegram captions cap at 1024 chars,
    # so overlong remarks are posted to the channel as a separate message.
    remark = d.get("remark", "")
    remark_separate = False
    if remark:
        if len(caption) + len("\nRemark: ") + len(remark) <= 1024:
            caption += f"\nRemark: {remark}"
        else:
            remark_separate = True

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
        if remark_separate:
            await context.bot.send_message(
                chat_id=CHANNEL_ID, text=f"📝 Remark:\n{remark}"
            )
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
def build_app():
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            PROGRAM: [CallbackQueryHandler(program_choice)],
            BATCH: [CallbackQueryHandler(batch_choice)],
            EXAM_YEAR: [MessageHandler(filters.TEXT & ~filters.COMMAND, exam_year)],
            COURSE: [MessageHandler(filters.TEXT & ~filters.COMMAND, course_name)],
            EXAM_TYPE: [CallbackQueryHandler(exam_type_choice)],
            EXAM_TYPE_OTHER: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, exam_type_other)
            ],
            TEACHER: [MessageHandler(filters.TEXT & ~filters.COMMAND, teacher_name)],
            CREDITS: [CallbackQueryHandler(credits_choice)],
            REMARK_OPTION: [CallbackQueryHandler(remark_choice)],
            REMARK_TEXT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, remark_text),
                CommandHandler("skip", remark_skip),
            ],
            PHOTOS: [
                MessageHandler(filters.PHOTO, collect_photos),
                CommandHandler("done", done),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    app.add_handler(conv)
    return app


class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()

    def log_message(self, format, *args):
        # Silence HTTP access logs to keep log output clean
        pass


def start_health_check_server():
    port_str = os.getenv("PORT", "8080")
    try:
        port = int(port_str)
    except ValueError:
        port = 8080

    def serve():
        try:
            server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
            logger.info(f"Health check server listening on 0.0.0.0:{port}")
            server.serve_forever()
        except Exception as e:
            logger.warning(f"Health check server error: {e}")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()


def main():
    start_health_check_server()
    logger.info("Bot starting polling.")
    build_app().run_polling()


if __name__ == "__main__":
    main()
