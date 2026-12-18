# bot.py
import os
import re
import html
import uuid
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
    InputMediaDocument,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    PicklePersistence,
    PersistenceInput,
    TypeHandler,
    ContextTypes,
    filters,
)

# ---------- Config (read from env) ----------
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID")  # exams, e.g. @BITSexamBank
# Study materials go here. The bot must be an admin of both channels.
SOURCE_CHANNEL_ID = os.getenv("SOURCE_CHANNEL_ID", "@BITSSOURCE")
# Who gets a private message for every submission. Bots can't message a
# username, only a chat ID: set ADMIN_CHAT_ID (send /myid to the bot to get it),
# or the bot learns it when ADMIN_USERNAME sends it any message.
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "nati_tamirat_fg").lstrip("@").lower()
# Users who can never submit, as comma-separated IDs. Users banned with the
# review button are also kept in DATA_FILE.
BANNED_USER_IDS = {
    int(x) for x in os.getenv("BANNED_USER_IDS", "").replace(" ", "").split(",") if x
}
# Pending reviews, bans and the admin's chat ID. Survives restarts, but
# Ethio Deploy wipes files on every deploy.
DATA_FILE = os.getenv("DATA_FILE", "bot_data.pickle")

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
# Course + type + teacher must fit in Telegram's 1024-character caption.
MAX_FIELD = 200
# Telegram messages stop at 4096 characters; leave room for the heading.
MAX_REMARK = 4000
MAX_CAPTION = 1024
ALBUM_SIZE = 10  # Telegram's maximum per album
MAX_FILES = 30

# Only used when KEEP_ALIVE_URL is set. Ethio Deploy's free web services
# sleep after 30 minutes without traffic, so ping well inside that.
KEEP_ALIVE_SECONDS = 20 * 60

# ---------- Choices ----------
EXAM, SOURCE = "Exam", "Study material"
COMMON_COURSE = "Common Course"
DEPARTMENTS = [COMMON_COURSE, "Software", "ITS"]
BATCHES = ["1st Year", "2nd Year", "3rd Year", "4th Year", "5th Year"]
EXAM_YEARS = [f"{y} GC" for y in range(2020, 2027)]
EXAM_TYPES = ["Final Exam", "Mid Exam", "Assignment", "Quiz", "Other"]
SOURCE_TYPES = ["Notes", "Slides", "Book", "Worksheet", "Other"]

# ---------- States ----------
(
    KIND,
    PROGRAM,
    BATCH,
    EXAM_YEAR,
    EXAM_YEAR_OTHER,
    COURSE,
    TYPE,
    TYPE_OTHER,
    TEACHER,
    REMARK_OPTION,
    REMARK_TEXT,
    FILES,
) = range(12)


# ---------- Helpers ----------

def tg_len(text):
    """Length as Telegram counts it (UTF-16 units, so most emoji count as 2)."""
    return len(text.encode("utf-16-le")) // 2


def button(step, value, label=None):
    """Button tagged with its question, so stale or double taps can't answer another."""
    return InlineKeyboardButton(label or value, callback_data=f"{step}:{value}")


def keyboard(step, values, per_row=3):
    rows = [values[i : i + per_row] for i in range(0, len(values), per_row)]
    return InlineKeyboardMarkup([[button(step, v) for v in row] for row in rows])


def choice(q):
    return q.data.split(":", 1)[1]


def is_source(d):
    return d.get("kind") == SOURCE


def channel_for(d):
    return SOURCE_CHANNEL_ID if is_source(d) else CHANNEL_ID


async def read_text(update, label, limit=MAX_FIELD):
    """Return the stripped text, or None (after telling the user) if it is too long."""
    text = update.message.text.strip()
    if tg_len(text) > limit:
        await update.message.reply_text(
            f"{label} is too long. Maximum is {limit} characters. Please try again:"
        )
        return None
    return text


def tag(text):
    """Turn text into a searchable hashtag, e.g. "Final Exam" -> "#Final_Exam"."""
    word = re.sub(r"\W+", "_", text).strip("_")[:40]
    return f"#{word}" if word else ""


def hashtags(d):
    tags = [d.get("program"), d.get("type"), d.get("course")]
    tags.append(d.get("batch"))
    if d.get("exam_year"):
        tags.append(f"Year {d['exam_year'].split()[0]}")
    return " ".join(t for t in (tag(x) for x in tags if x) if t)


def build_caption(d, user):
    lines = ["📚 Study Material" if is_source(d) else "📝 Exam Submission"]
    lines.append(f"Department: {d.get('program', 'N/A')}")
    if d.get("batch"):
        lines.append(f"Batch Year: {d['batch']}")
    if d.get("exam_year"):
        lines.append(f"Exam Year: {d['exam_year']}")
    lines += [
        f"Course: {d.get('course', 'N/A')}",
        f"{'Material' if is_source(d) else 'Exam'} Type: {d.get('type', 'N/A')}",
        f"Teacher: {d.get('teacher', 'N/A')}",
    ]
    lines.append(hashtags(d))
    return "\n".join(lines)


def credit(user):
    """Every post credits its sender on the last line."""
    return f"Credits: @{user.username}" if user.username else f"Credits: {user.full_name}"


def post_link(channel, message_id):
    """Public link to a channel post, if the channel has a @username."""
    if message_id and str(channel).startswith("@"):
        return f"https://t.me/{channel[1:]}/{message_id}"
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


def admin_chat(context):
    return ADMIN_CHAT_ID or context.bot_data.get("admin_chat_id")


def is_admin(update, context):
    chat = admin_chat(context)
    return chat is not None and str(update.effective_user.id) == str(chat)


def is_banned(context, user_id):
    return user_id in BANNED_USER_IDS or user_id in context.bot_data.get("banned", set())


async def send_batch(bot, chat_id, kind, batch, caption):
    """Post up to 10 items of one kind; returns the first message's ID."""
    if len(batch) == 1:  # albums need at least 2 items
        send = bot.send_photo if kind == "photo" else bot.send_document
        return (await send(chat_id, batch[0], caption=caption)).message_id
    media_type = InputMediaPhoto if kind == "photo" else InputMediaDocument
    media = [media_type(batch[0], caption=caption)]
    media += [media_type(fid) for fid in batch[1:]]
    return (await bot.send_media_group(chat_id, media))[0].message_id


async def post_entry(bot, chat_id, entry, progress):
    """Post a submission's files, caption and remark to chat_id.

    Progress is saved in `progress` after each message, so calling again after a
    failure continues where it stopped instead of posting duplicates. Photos and
    files can't share an album, so each run of one kind is posted separately.
    """
    files = entry["files"]
    while progress.get("files_sent", 0) < len(files):
        sent = progress.get("files_sent", 0)
        kind = files[sent][0]
        batch = []
        for k, fid in files[sent : sent + ALBUM_SIZE]:
            if k != kind:
                break
            batch.append(fid)
        # the very first item carries the caption
        first_id = await send_batch(
            bot, chat_id, kind, batch, entry["caption"] if sent == 0 else None
        )
        if sent == 0:
            progress["post_id"] = first_id
        progress["files_sent"] = sent + len(batch)
    if entry["remark_separate"] and not progress.get("remark_sent"):
        await bot.send_message(chat_id, f"📝 Remark:\n{entry['remark']}")
        progress["remark_sent"] = True


def review_card(entry):
    who = f'<a href="tg://user?id={entry["user_id"]}">{html.escape(entry["name"])}</a>'
    if entry["username"]:
        who += f" (@{html.escape(entry['username'])})"
    return (
        f"🕵️ <b>Review: new {entry['kind'].lower()} for "
        f"{html.escape(str(entry['channel']))}</b>\n"
        f"From: {who}\n"
        f"User ID: <code>{entry['user_id']}</code>\n"
        f"Files: {len(entry['files'])}\n\n"
        "The post above is exactly what will be published."
    )


async def send_review(bot, chat_id, sid, entry):
    """Show the admin the post as it will appear, with approve/reject buttons."""
    await post_entry(bot, chat_id, entry, {})
    buttons = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"review:approve:{sid}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"review:reject:{sid}"),
            ],
            [InlineKeyboardButton("🚫 Reject and ban user", callback_data=f"review:ban:{sid}")],
        ]
    )
    await bot.send_message(chat_id, review_card(entry), parse_mode="HTML", reply_markup=buttons)


async def tell_user(bot, user_id, text):
    try:
        await bot.send_message(user_id, text, disable_web_page_preview=True)
    except Exception as e:  # e.g. they blocked the bot
        logger.info("Could not message user %s: %s", user_id, e)


async def on_review(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin(update, context):
        await q.answer("Only the admin can review submissions.", show_alert=True)
        return
    _, action, sid = q.data.split(":", 2)
    pending = context.bot_data.setdefault("pending", {})
    entry = pending.get(sid)
    if entry is None:
        await q.answer("Already handled, or lost when the bot was redeployed.", show_alert=True)
        await q.edit_message_reply_markup(None)
        return

    if action == "approve":
        try:
            await post_entry(context.bot, entry["channel"], entry, entry)
        except Exception as e:
            logger.exception("Failed to post approved submission %s", sid)
            await q.answer(f"Posting failed: {e}. Tap Approve to retry.", show_alert=True)
            return
        link = post_link(entry["channel"], entry.get("post_id"))
        result = "✅ Approved and posted"
        if link:
            result += f': <a href="{link}">open post</a>'
        await tell_user(
            context.bot,
            entry["user_id"],
            "✅ Your submission was approved and posted." + (f"\n{link}" if link else ""),
        )
    else:
        result = "❌ Rejected"
        if action == "ban":
            context.bot_data.setdefault("banned", set()).add(entry["user_id"])
            result = "🚫 Rejected, and the user is banned"
            logger.info("Banned user %s", entry["user_id"])
        await tell_user(context.bot, entry["user_id"], "❌ Your submission was not approved.")

    del pending[sid]
    await q.answer()
    await q.edit_message_text(
        f"{q.message.text_html}\n\n<b>{result}</b>",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def pending_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: show every submission still waiting for review."""
    if not is_admin(update, context):
        return await unexpected(update, context)
    pending = context.bot_data.get("pending", {})
    if not pending:
        await update.message.reply_text("No submissions are waiting for review.")
        return
    await update.message.reply_text(f"{len(pending)} waiting for review:")
    for sid, entry in list(pending.items()):
        await send_review(context.bot, update.effective_chat.id, sid, entry)


async def unban_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /unban <user id>"""
    if not is_admin(update, context):
        return await unexpected(update, context)
    try:
        user_id = int(context.args[0])
    except (IndexError, ValueError):
        await update.message.reply_text("Usage: /unban <user id>")
        return
    context.bot_data.setdefault("banned", set()).discard(user_id)
    note = " (also remove them from BANNED_USER_IDS)" if user_id in BANNED_USER_IDS else ""
    await update.message.reply_text(f"Unbanned {user_id}{note}.")


# ---------- Conversation ----------
# /start -> exam or study material -> department -> batch year
# -> exam year (exams only) -> course -> type -> teacher
# -> remark -> files -> /done (the sender is credited automatically)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    if is_banned(context, update.effective_user.id):
        await update.message.reply_text("You are not allowed to submit to this bot.")
        return ConversationHandler.END
    markup = InlineKeyboardMarkup(
        [
            [button("kind", EXAM, f"📝 Exam → {CHANNEL_ID}")],
            [button("kind", SOURCE, f"📚 Study material → {SOURCE_CHANNEL_ID}")],
        ]
    )
    await update.message.reply_text("What are you sending?", reply_markup=markup)
    return KIND


async def kind_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["kind"] = choice(q)
    await q.edit_message_text(
        "Choose the department:", reply_markup=keyboard("program", DEPARTMENTS)
    )
    return PROGRAM


async def program_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["program"] = choice(q)
    await q.edit_message_text(
        "Choose the batch year you are on:", reply_markup=keyboard("batch", BATCHES)
    )
    return BATCH


async def ask_year_or_course(message, context):
    """After department details: exams ask the exam year, materials go to the course."""
    if is_source(context.user_data):
        await message.reply_text("Input the course name:")
        return COURSE
    await message.reply_text(
        "Choose the year of the exam:",
        reply_markup=keyboard("year", EXAM_YEARS + ["Other"], per_row=4),
    )
    return EXAM_YEAR


async def batch_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["batch"] = choice(q)
    await q.edit_message_text(f"Batch Year: {choice(q)}")
    return await ask_year_or_course(q.message, context)


async def exam_year_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if choice(q) == "Other":
        await q.edit_message_text("Type the year of the exam in GC (e.g. 2018):")
        return EXAM_YEAR_OTHER
    context.user_data["exam_year"] = choice(q)
    await q.edit_message_text(f"Exam Year: {choice(q)}\n\nInput the course name of the exam:")
    return COURSE


async def exam_year_other(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip().upper().removesuffix("GC").strip()
    if not text.isdigit() or not (1990 <= int(text) <= 2100):
        await update.message.reply_text("Please enter a valid year in GC (e.g. 2018).")
        return EXAM_YEAR_OTHER
    context.user_data["exam_year"] = f"{text} GC"
    await update.message.reply_text("Input the course name of the exam:")
    return COURSE


async def course_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = await read_text(update, "Course name")
    if text is None:
        return COURSE
    context.user_data["course"] = text
    if is_source(context.user_data):
        prompt, options = "Select the type of material:", SOURCE_TYPES
    else:
        prompt, options = "Select the type of exam:", EXAM_TYPES
    await update.message.reply_text(prompt, reply_markup=keyboard("type", options))
    return TYPE


async def type_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if choice(q) == "Other":
        await q.edit_message_text(f"Type it in (up to {MAX_FIELD} characters):")
        return TYPE_OTHER
    context.user_data["type"] = choice(q)
    await q.edit_message_text("Teacher's name? (if you remember, else type N/A):")
    return TEACHER


async def type_other(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = await read_text(update, "Type")
    if text is None:
        return TYPE_OTHER
    context.user_data["type"] = text
    await update.message.reply_text("Teacher's name? (if you remember, else type N/A):")
    return TEACHER


async def teacher_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = await read_text(update, "Teacher's name")
    if text is None:
        return TEACHER
    context.user_data["teacher"] = text
    await update.message.reply_text(
        "Do you want to add a remark?",
        reply_markup=keyboard("remark", ["Add Remark", "No Remark"]),
    )
    return REMARK_OPTION


def files_prompt(d):
    if is_source(d):
        return "Send the material as photos or files (PDF, slides, ...). Send /done when finished."
    return "Send the exam as photos (or PDF files). Send /done when finished."


async def remark_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if choice(q) == "Add Remark":
        await q.edit_message_text(
            f"Send your remark (up to {MAX_REMARK} characters), or /skip to continue:"
        )
        return REMARK_TEXT
    await q.edit_message_text(files_prompt(context.user_data))
    return FILES


async def remark_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if tg_len(text) > MAX_REMARK:
        await update.message.reply_text(
            f"Remark too long. Maximum is {MAX_REMARK} characters. Please try again, or /skip:"
        )
        return REMARK_TEXT
    context.user_data["remark"] = text
    await update.message.reply_text(files_prompt(context.user_data))
    return FILES


async def remark_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(files_prompt(context.user_data))
    return FILES


async def collect_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    d = context.user_data
    files = d.setdefault("files", [])
    if len(files) >= MAX_FILES:
        await update.message.reply_text(
            f"Maximum is {MAX_FILES} files, so this one was not added. "
            "Send /done to submit, then /start again for the rest."
        )
        return FILES
    message = update.message
    if message.photo:  # highest resolution is last
        files.append(("photo", message.photo[-1].file_id))
    else:
        files.append(("document", message.document.file_id))
    # An album arrives as one message per item; reply only once per album.
    album = message.media_group_id
    if album is None or album != d.get("last_album"):
        await message.reply_text("Received. Send more or /done.")
    d["last_album"] = album
    return FILES


async def not_a_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Please send photos or files. Send /done when finished, or /cancel."
    )
    return FILES


async def done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    d = context.user_data
    files = d.get("files", [])
    if not files:
        await update.message.reply_text("Nothing received yet. " + files_prompt(d))
        return FILES

    user = update.message.from_user
    caption = build_caption(d, user)
    # Telegram captions cap at 1024 chars, so long remarks go in their own message.
    remark = d.get("remark", "")
    remark_separate = False
    if remark:
        if tg_len(f"{caption}\nRemark: {remark}\n{credit(user)}") <= MAX_CAPTION:
            caption += f"\nRemark: {remark}"
        else:
            remark_separate = True
    caption += f"\n{credit(user)}"

    sid = uuid.uuid4().hex[:12]
    entry = {
        "kind": d["kind"],
        "channel": channel_for(d),
        "caption": caption,
        "remark": remark,
        "remark_separate": remark_separate,
        "files": files,
        "user_id": user.id,
        "name": user.full_name,
        "username": user.username,
    }
    context.bot_data.setdefault("pending", {})[sid] = entry
    context.user_data.clear()
    logger.info("Submission %s from user %s queued for review", sid, user.id)
    await update.message.reply_text(
        "Thanks! Your submission was sent to the admin for review. "
        "You'll get a message here when it's posted. Send /start to add another."
    )

    admin = admin_chat(context)
    if not admin:
        logger.warning(
            "No admin to review %s: @%s must send /start to the bot, or set ADMIN_CHAT_ID.",
            sid,
            ADMIN_USERNAME,
        )
        return ConversationHandler.END
    try:
        await send_review(context.bot, admin, sid, entry)
    except Exception as e:
        logger.warning("Could not send review %s to admin (use /pending): %s", sid, e)
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Submission canceled.")
    return ConversationHandler.END


HELP_TEXT = (
    "This bot collects past exams and study materials for BITS students.\n\n"
    f"Exams are posted to {CHANNEL_ID} and study materials to {SOURCE_CHANNEL_ID}, "
    "after an admin reviews them.\n\n"
    "/start - submit something (answer a few questions, then send photos or files)\n"
    "/done - finish sending and submit\n"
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
            ("start", "Submit an exam or study material"),
            ("done", "Finish sending files"),
            ("skip", "Skip the remark"),
            ("cancel", "Stop the current submission"),
            ("help", "How to use this bot"),
        ]
    )


async def stale_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer("That button is no longer active.")


async def unexpected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Send /start to submit an exam or study material. If you already started, "
        "answer the last question (tap a button if it has them), or send /cancel to stop."
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled error", exc_info=context.error)


# ---------- Main ----------
def build_app():
    persistence = PicklePersistence(
        DATA_FILE,
        store_data=PersistenceInput(user_data=False, chat_data=False, callback_data=False),
        update_interval=30,
    )
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .persistence(persistence)
        .post_init(set_commands)
        .build()
    )
    # Runs first for every update, without stopping other handlers.
    app.add_handler(TypeHandler(Update, remember_admin), group=-1)

    text = filters.TEXT & ~filters.COMMAND
    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            KIND: [CallbackQueryHandler(kind_choice, pattern="^kind:")],
            PROGRAM: [CallbackQueryHandler(program_choice, pattern="^program:")],
            BATCH: [CallbackQueryHandler(batch_choice, pattern="^batch:")],
            EXAM_YEAR: [CallbackQueryHandler(exam_year_choice, pattern="^year:")],
            EXAM_YEAR_OTHER: [MessageHandler(text, exam_year_other)],
            COURSE: [MessageHandler(text, course_name)],
            TYPE: [CallbackQueryHandler(type_choice, pattern="^type:")],
            TYPE_OTHER: [MessageHandler(text, type_other)],
            TEACHER: [MessageHandler(text, teacher_name)],
            REMARK_OPTION: [CallbackQueryHandler(remark_choice, pattern="^remark:")],
            REMARK_TEXT: [
                MessageHandler(text, remark_text),
                CommandHandler("skip", remark_skip),
            ],
            FILES: [
                MessageHandler(filters.PHOTO | filters.Document.ALL, collect_file),
                CommandHandler("done", done),
                MessageHandler(~filters.COMMAND, not_a_file),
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
    app.add_handler(CommandHandler("pending", pending_command))
    app.add_handler(CommandHandler("unban", unban_command))
    app.add_handler(CallbackQueryHandler(on_review, pattern="^review:"))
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
