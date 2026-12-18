# bot.py
import os
import re
import html
import logging
import threading
import time
import urllib.request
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
    TypeHandler,
    ContextTypes,
    filters,
)

# ---------- Config (read from env) ----------
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID")  # e.g. @BITSexamBank
# Who gets a private message for every submission. Bots can't message a
# username, only a chat ID: set ADMIN_CHAT_ID (send /myid to the bot to get it),
# or the bot learns it when ADMIN_USERNAME sends it any message.
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "nati_tamirat_fg").lstrip("@").lower()

if not BOT_TOKEN:
    raise SystemExit("ERROR: BOT_TOKEN environment variable is not set.")
if not CHANNEL_ID:
    raise SystemExit("ERROR: CHANNEL_ID environment variable is not set.")

# ---------- Logging ----------
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO
)
# httpx logs full request URLs at INFO, and those contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# ---------- Limits ----------
# Course + exam type + teacher must fit in Telegram's 1024-character caption.
MAX_FIELD = 200
MAX_SECTION = 20
COMMON_COURSE = "Common Course"
# Telegram messages stop at 4096 characters; leave room for the heading.
MAX_REMARK = 4000
MAX_CAPTION = 1024
ALBUM_SIZE = 10  # Telegram's maximum per album
MAX_PHOTOS = 30

# Only used when KEEP_ALIVE_URL is set. Ethio Deploy's free web services
# sleep after 30 minutes without traffic, so ping well inside that.
KEEP_ALIVE_SECONDS = 20 * 60

# ---------- States ----------
(
    PROGRAM,
    BATCH,
    SECTION,
    EXAM_YEAR,
    COURSE,
    EXAM_TYPE,
    EXAM_TYPE_OTHER,
    TEACHER,
    CREDITS,
    REMARK_OPTION,
    REMARK_TEXT,
    PHOTOS,
) = range(12)

# ---------- Helpers ----------

def tg_len(text):
    """Length as Telegram counts it (UTF-16 units, so most emoji count as 2)."""
    return len(text.encode("utf-16-le")) // 2


def button(step, value):
    """Button tagged with its question, so stale or double taps can't answer another."""
    return InlineKeyboardButton(value, callback_data=f"{step}:{value}")


def choice(q):
    return q.data.split(":", 1)[1]


async def read_field(update, label):
    """Return the stripped text, or None (after telling the user) if it is too long."""
    text = update.message.text.strip()
    if tg_len(text) > MAX_FIELD:
        await update.message.reply_text(
            f"{label} is too long. Maximum is {MAX_FIELD} characters. Please try again:"
        )
        return None
    return text


def tag(text):
    """Turn text into a searchable hashtag, e.g. "Final Exam" -> "#Final_Exam"."""
    word = re.sub(r"\W+", "_", text).strip("_")[:40]
    return f"#{word}" if word else ""


def hashtags(d):
    tags = [d.get("program"), d.get("exam_type"), d.get("course")]
    batch = d.get("batch", "")
    tags.append(batch if batch == COMMON_COURSE else f"Batch {batch}")
    return " ".join(t for t in (tag(x) for x in tags if x) if t)


def post_link(message_id):
    """Public link to a channel post, if the channel has a @username."""
    if message_id and CHANNEL_ID.startswith("@"):
        return f"https://t.me/{CHANNEL_ID[1:]}/{message_id}"
    return None


async def remember_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Learn the admin's chat ID the first time they message the bot."""
    user = update.effective_user
    chat = update.effective_chat
    if ADMIN_CHAT_ID or not user or not chat or chat.type != "private":
        return
    if (user.username or "").lower() == ADMIN_USERNAME and context.bot_data.get(
        "admin_chat_id"
    ) != chat.id:
        context.bot_data["admin_chat_id"] = chat.id
        logger.info("Admin chat ID learned: %s (set ADMIN_CHAT_ID to keep it)", chat.id)


async def notify_admin(context, user, caption, d):
    """Tell the admin who submitted what. Never blocks the submission."""
    chat_id = ADMIN_CHAT_ID or context.bot_data.get("admin_chat_id")
    if not chat_id:
        logger.warning(
            "No admin to notify: @%s must send /start to the bot, or set ADMIN_CHAT_ID.",
            ADMIN_USERNAME,
        )
        return
    who = f'<a href="tg://user?id={user.id}">{html.escape(user.full_name)}</a>'
    if user.username:
        who += f" (@{html.escape(user.username)})"
    lines = [
        "📥 <b>New submission</b>",
        f"From: {who}",
        f"User ID: <code>{user.id}</code>",
        f"Name shown on post: {d.get('credits', 'No')}",
        f"Photos: {len(d.get('photos', []))}",
    ]
    link = post_link(d.get("post_id"))
    if link:
        lines.append(f'<a href="{link}">Open the channel post</a>')
    details = caption
    if d.get("remark") and d["remark"] not in caption:
        details += "\nRemark: " + d["remark"]
    if tg_len(details) > 3000:
        details = details[:3000] + "…"
    lines += ["", html.escape(details)]
    try:
        await context.bot.send_message(
            chat_id, "\n".join(lines), parse_mode="HTML", disable_web_page_preview=True
        )
    except Exception as e:
        logger.warning("Could not notify admin: %s", e)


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
            button("program", "Software"),
            button("program", "ITS"),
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
    context.user_data["program"] = choice(q)
    keyboard = [
        [
            button("batch", "1st"),
            button("batch", "2nd"),
        ],
        [
            button("batch", "3rd"),
            button("batch", "4th"),
            button("batch", "5th"),
        ],
    ]
    if choice(q) == "Software":
        keyboard.append([button("batch", COMMON_COURSE)])
    await q.edit_message_text(
        "Choose the BATCH Year you are on:", reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return BATCH


async def batch_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["batch"] = choice(q)
    if choice(q) == COMMON_COURSE:
        await q.edit_message_text("Which section is this exam from? (e.g. A or 1)")
        return SECTION
    await q.edit_message_text("Input the year of the exam you take (e.g. 2024):")
    return EXAM_YEAR


async def section(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if tg_len(text) > MAX_SECTION:
        await update.message.reply_text(
            f"Section is too long. Maximum is {MAX_SECTION} characters. Please try again:"
        )
        return SECTION
    context.user_data["section"] = text
    await update.message.reply_text("Input the year of the exam you take (e.g. 2024):")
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
    text = await read_field(update, "Course name")
    if text is None:
        return COURSE
    context.user_data["course"] = text
    keyboard = [
        [
            button("type", "Final Exam"),
            button("type", "Mid Exam"),
        ],
        [
            button("type", "Assignment"),
            button("type", "Quiz"),
            button("type", "Other"),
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
    if choice(q) == "Other":
        await q.edit_message_text(
            f"Input the type of exam (up to {MAX_FIELD} characters):"
        )
        return EXAM_TYPE_OTHER
    context.user_data["exam_type"] = choice(q)
    await q.edit_message_text("Teacher's name? (if you remember, else type N/A):")
    return TEACHER


async def exam_type_other(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = await read_field(update, "Exam type")
    if text is None:
        return EXAM_TYPE_OTHER
    context.user_data["exam_type"] = text
    await update.message.reply_text("Teacher's name? (if you remember, else type N/A):")
    return TEACHER


async def teacher_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = await read_field(update, "Teacher's name")
    if text is None:
        return TEACHER
    context.user_data["teacher"] = text
    keyboard = [
        [button("credits", "Yes"), button("credits", "No")]
    ]
    await update.message.reply_text(
        "Show your username on the channel post?\n"
        "(Either way, the bot admin can see who sent each submission.)",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return CREDITS


async def credits_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["credits"] = choice(q)
    keyboard = [
        [
            button("remark", "Add Remark"),
            button("remark", "No Remark"),
        ]
    ]
    await q.edit_message_text(
        "Do you want to add a remark?", reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return REMARK_OPTION


async def remark_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if choice(q) == "Add Remark":
        await q.edit_message_text(
            f"Send your remark (up to {MAX_REMARK} characters), or /skip to continue:"
        )
        return REMARK_TEXT
    context.user_data["photos"] = []
    await q.edit_message_text("Send exam photos. Send /done when finished.")
    return PHOTOS


async def remark_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if tg_len(text) > MAX_REMARK:
        await update.message.reply_text(
            f"Remark too long. Maximum is {MAX_REMARK} characters. Please try again, or /skip:"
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
    d = context.user_data
    photos = d.setdefault("photos", [])
    if len(photos) >= MAX_PHOTOS:
        await update.message.reply_text(
            f"Maximum is {MAX_PHOTOS} photos, so this one was not added. "
            "Send /done to submit, then /start again for the rest."
        )
        return PHOTOS
    # store highest-resolution file_id
    photos.append(update.message.photo[-1].file_id)
    # An album arrives as one message per photo; reply only once per album.
    album = update.message.media_group_id
    if album is None or album != d.get("last_album"):
        await update.message.reply_text("Photo received. Send more or /done.")
    d["last_album"] = album
    return PHOTOS


async def not_a_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Please send it as a photo, not as a file or text. Send /done when finished."
    )
    return PHOTOS


async def done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    d = context.user_data
    # build caption
    caption_lines = [
        "📝 Exam Submission",
        f"Department: {d.get('program', 'N/A')}",
        f"Batch Year: {d.get('batch', 'N/A')}",
    ]
    if d.get("section"):
        caption_lines.append(f"Section: {d['section']}")
    caption_lines += [
        f"Exam Year: {d.get('exam_year', 'N/A')}",
        f"Course: {d.get('course', 'N/A')}",
        f"Exam Type: {d.get('exam_type', 'N/A')}",
        f"Teacher: {d.get('teacher', 'N/A')}",
    ]
    if d.get("credits") == "Yes":
        user = update.message.from_user
        user_id_or_name = f"@{user.username}" if user.username else str(user.id)
        caption_lines.append(f"Credits: {user_id_or_name}")
    caption_lines.append(hashtags(d))
    caption = "\n".join(caption_lines)

    # Telegram captions cap at 1024 chars,
    # so overlong remarks are posted to the channel as a separate message.
    remark = d.get("remark", "")
    remark_separate = False
    if remark:
        if tg_len(f"{caption}\nRemark: {remark}") <= MAX_CAPTION:
            caption += f"\nRemark: {remark}"
        else:
            remark_separate = True

    photos = d.get("photos", [])
    if not photos:
        await update.message.reply_text(
            "No photos yet. Send at least one, or /cancel to stop."
        )
        return PHOTOS

    # Progress is saved after each post, so retrying /done after a failure
    # continues where it stopped instead of posting duplicates.
    try:
        while d.get("photos_sent", 0) < len(photos):
            sent = d.get("photos_sent", 0)
            batch = photos[sent : sent + ALBUM_SIZE]
            # the very first photo carries the caption
            text = caption if sent == 0 else None
            if len(batch) == 1:  # albums need at least 2 items
                posted = [await context.bot.send_photo(CHANNEL_ID, batch[0], caption=text)]
            else:
                media = [InputMediaPhoto(batch[0], caption=text)]
                media += [InputMediaPhoto(fid) for fid in batch[1:]]
                posted = await context.bot.send_media_group(chat_id=CHANNEL_ID, media=media)
            if sent == 0:
                d["post_id"] = posted[0].message_id
            d["photos_sent"] = sent + len(batch)
        if remark_separate:
            await context.bot.send_message(
                chat_id=CHANNEL_ID, text=f"📝 Remark:\n{remark}"
            )
    except Exception as e:
        logger.exception("Failed to post submission to channel: %s", e)
        await update.message.reply_text(
            "Failed to post to the channel. Your submission is saved: wait a minute "
            "and send /done to retry, or /cancel. If it keeps failing, contact admin."
        )
        return PHOTOS

    await notify_admin(context, update.message.from_user, caption, d)
    context.user_data.clear()
    logger.info("Submission posted to channel %s", CHANNEL_ID)
    await update.message.reply_text("Submitted successfully. Send /start to add another.")
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Submission canceled.")
    return ConversationHandler.END


HELP_TEXT = (
    "This bot collects past exams for the BITS exam bank channel.\n\n"
    "/start - submit an exam (answer a few questions, then send photos)\n"
    "/done - finish sending photos and submit\n"
    "/skip - skip the remark\n"
    "/cancel - stop the current submission\n"
    "/help - show this message"
)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP_TEXT)


async def my_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"Your chat ID is {update.effective_chat.id}", do_quote=True
    )


async def set_commands(app):
    await app.bot.set_my_commands(
        [
            ("start", "Submit an exam"),
            ("done", "Finish sending photos"),
            ("skip", "Skip the remark"),
            ("cancel", "Stop the current submission"),
            ("help", "How to use this bot"),
        ]
    )


async def stale_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer("That button is no longer active.")


async def unexpected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Send /start to submit an exam. If you already started, answer the last "
        "question (tap a button if it has them), or send /cancel to stop."
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled error", exc_info=context.error)


# ---------- Main ----------
def build_app():
    app = ApplicationBuilder().token(BOT_TOKEN).post_init(set_commands).build()
    # Runs first for every update, without stopping other handlers.
    app.add_handler(TypeHandler(Update, remember_admin), group=-1)

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            PROGRAM: [CallbackQueryHandler(program_choice, pattern="^program:")],
            BATCH: [CallbackQueryHandler(batch_choice, pattern="^batch:")],
            SECTION: [MessageHandler(filters.TEXT & ~filters.COMMAND, section)],
            EXAM_YEAR: [MessageHandler(filters.TEXT & ~filters.COMMAND, exam_year)],
            COURSE: [MessageHandler(filters.TEXT & ~filters.COMMAND, course_name)],
            EXAM_TYPE: [CallbackQueryHandler(exam_type_choice, pattern="^type:")],
            EXAM_TYPE_OTHER: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, exam_type_other)
            ],
            TEACHER: [MessageHandler(filters.TEXT & ~filters.COMMAND, teacher_name)],
            CREDITS: [CallbackQueryHandler(credits_choice, pattern="^credits:")],
            REMARK_OPTION: [CallbackQueryHandler(remark_choice, pattern="^remark:")],
            REMARK_TEXT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, remark_text),
                CommandHandler("skip", remark_skip),
            ],
            PHOTOS: [
                MessageHandler(filters.PHOTO, collect_photos),
                CommandHandler("done", done),
                MessageHandler(~filters.PHOTO & ~filters.COMMAND, not_a_photo),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=False,
        allow_reentry=True,
    )

    app.add_handler(conv)
    # Anything the conversation didn't accept ends up here.
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("myid", my_id))
    app.add_handler(CallbackQueryHandler(stale_button))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE, unexpected))
    app.add_error_handler(on_error)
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


def start_keep_alive():
    """Ping our own public URL so a sleeping-type web service stays awake.

    Not needed when deployed as a Background Worker: leave KEEP_ALIVE_URL unset.
    """
    url = os.getenv("KEEP_ALIVE_URL")
    if not url:
        return

    def ping():
        request = urllib.request.Request(url, headers={"User-Agent": "keep-alive"})
        while True:
            time.sleep(KEEP_ALIVE_SECONDS)
            try:
                with urllib.request.urlopen(request, timeout=60):
                    pass
            except Exception as e:
                logger.warning("Keep-alive ping failed: %s", e)

    threading.Thread(target=ping, daemon=True).start()
    logger.info("Keep-alive ping every %s seconds", KEEP_ALIVE_SECONDS)


def main():
    start_health_check_server()
    start_keep_alive()
    logger.info("Bot starting polling.")
    build_app().run_polling(
        timeout=50,  # long polls: far fewer requests while idle
        bootstrap_retries=-1,  # keep trying if the network is down at startup
        # skips edited messages, which the handlers can't process
        allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY],
    )


if __name__ == "__main__":
    main()
