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
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "nati_tamirat_fg").lstrip("@").lower()
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()
if ADMIN_CHAT_ID and not ADMIN_CHAT_ID.lstrip("-").isdigit():
    # A username was given (e.g. @name): bots can't message usernames, so
    # treat it as the admin's username and learn the ID when they message us.
    ADMIN_USERNAME = ADMIN_CHAT_ID.lstrip("@").lower()
    ADMIN_CHAT_ID = ""
ADMIN_CHAT_ID = int(ADMIN_CHAT_ID) if ADMIN_CHAT_ID else None
# Users who can never submit, as comma-separated IDs. Users banned with the
# "Delete and ban" button are also kept in DATA_FILE.
BANNED_USER_IDS = {
    int(x) for x in os.getenv("BANNED_USER_IDS", "").replace(" ", "").split(",") if x
}
# Recent posts (for the delete buttons), bans and the admin's chat ID.
# Survives restarts, but Ethio Deploy wipes files on every deploy.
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
    CREDITS,
    REMARK_OPTION,
    REMARK_TEXT,
    FILES,
) = range(13)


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
    """Credit line, added as the last line of the post if the sender wants it."""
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
        await context.bot.send_message(
            chat.id,
            "✅ Admin alerts are on: I'll message you here about every new post.\n\n"
            f"Your chat ID is {chat.id}. Save it as ADMIN_CHAT_ID in Ethio Deploy, "
            "or I'll forget it on the next deploy and you'll need to message me again.",
        )


def admin_chat(context):
    return ADMIN_CHAT_ID or context.bot_data.get("admin_chat_id")


def is_admin(update, context):
    chat = admin_chat(context)
    return chat is not None and str(update.effective_user.id) == str(chat)


def is_banned(context, user_id):
    return user_id in BANNED_USER_IDS or user_id in context.bot_data.get("banned", set())


async def send_batch(bot, chat_id, kind, batch, caption):
    """Post up to 10 items of one kind; returns the IDs of the messages sent."""
    if len(batch) == 1:  # albums need at least 2 items
        send = bot.send_photo if kind == "photo" else bot.send_document
        return [(await send(chat_id, batch[0], caption=caption)).message_id]
    media_type = InputMediaPhoto if kind == "photo" else InputMediaDocument
    media = [media_type(batch[0], caption=caption)]
    media += [media_type(fid) for fid in batch[1:]]
    return [m.message_id for m in await bot.send_media_group(chat_id, media)]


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
        ids = await send_batch(
            bot, chat_id, kind, batch, entry["caption"] if sent == 0 else None
        )
        progress.setdefault("message_ids", []).extend(ids)
        progress["files_sent"] = sent + len(batch)
    if entry["remark_separate"] and not progress.get("remark_sent"):
        message = await bot.send_message(chat_id, f"📝 Remark:\n{entry['remark']}")
        progress.setdefault("message_ids", []).append(message.message_id)
        progress["remark_sent"] = True


MAX_TRACKED_POSTS = 300  # how many recent posts the delete buttons remember


async def alert_admin(context, sid, entry):
    """Tell the admin who posted what, with buttons to undo it. Never fails the post."""
    chat_id = admin_chat(context)
    if not chat_id:
        logger.warning(
            "No admin to alert: @%s must send /start to the bot, or set ADMIN_CHAT_ID.",
            ADMIN_USERNAME,
        )
        return
    who = f'<a href="tg://user?id={entry["user_id"]}">{html.escape(entry["name"])}</a>'
    if entry["username"]:
        who += f" (@{html.escape(entry['username'])})"
    lines = [
        f"📥 <b>New {entry['kind'].lower()} posted to "
        f"{html.escape(str(entry['channel']))}</b>",
        f"From: {who}",
        f"User ID: <code>{entry['user_id']}</code>",
        f"Credits on post: {entry['credits']}",
        f"Files: {len(entry['files'])}",
    ]
    link = post_link(entry["channel"], (entry.get("message_ids") or [None])[0])
    if link:
        lines.append(f'<a href="{link}">Open the post</a>')
    details = entry["caption"]
    if entry["remark_separate"]:
        details += "\nRemark: " + entry["remark"]
    if tg_len(details) > 3000:
        details = details[:3000] + "…"
    lines += ["", html.escape(details)]
    buttons = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🗑 Delete post", callback_data=f"mod:delete:{sid}"),
                InlineKeyboardButton("🚫 Delete and ban", callback_data=f"mod:ban:{sid}"),
            ]
        ]
    )
    try:
        await context.bot.send_message(
            chat_id,
            "\n".join(lines),
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=buttons,
        )
    except Exception as e:
        logger.warning("Could not alert admin: %s", e)


async def on_moderate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin buttons under an alert: delete the post, optionally banning the sender."""
    q = update.callback_query
    if not is_admin(update, context):
        await q.answer("Only the admin can do this.", show_alert=True)
        return
    _, action, sid = q.data.split(":", 2)
    post = context.bot_data.get("posts", {}).get(sid)
    if post is None:
        await q.answer(
            "This post is no longer tracked (bot redeployed, or already deleted). "
            "Delete it in the channel by hand.",
            show_alert=True,
        )
        await q.edit_message_reply_markup(None)
        return
    try:
        await context.bot.delete_messages(post["channel"], post["message_ids"])
    except Exception as e:
        logger.warning("Could not delete post %s: %s", sid, e)
        await q.answer(
            f"Could not delete it: {e}. Check that the bot can delete messages "
            "in the channel, or delete it by hand.",
            show_alert=True,
        )
        return
    result = "🗑 Post deleted"
    if action == "ban":
        context.bot_data.setdefault("banned", set()).add(post["user_id"])
        result = "🚫 Post deleted, and the user is banned"
        logger.info("Banned user %s", post["user_id"])
    del context.bot_data["posts"][sid]
    await q.answer()
    await q.edit_message_text(
        f"{q.message.text_html}\n\n<b>{result}</b>",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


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
# -> credits? -> remark -> files -> /done. Posts go out immediately and the
# admin gets a private alert saying who sent each one.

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
        "Do you want credits?", reply_markup=keyboard("credits", ["Yes", "No"])
    )
    return CREDITS


async def credits_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["credits"] = choice(q)
    await q.edit_message_text(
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
    credit_line = f"\n{credit(user)}" if d.get("credits") == "Yes" else ""
    if remark:
        if tg_len(f"{caption}\nRemark: {remark}{credit_line}") <= MAX_CAPTION:
            caption += f"\nRemark: {remark}"
        else:
            remark_separate = True
    caption += credit_line  # credits always come last

    entry = {
        "kind": d["kind"],
        "channel": channel_for(d),
        "caption": caption,
        "remark": remark,
        "remark_separate": remark_separate,
        "files": files,
        "credits": d.get("credits", "No"),
        "user_id": user.id,
        "name": user.full_name,
        "username": user.username,
    }
    # Progress is kept in user_data, so retrying /done after a failure
    # continues where it stopped instead of posting duplicates.
    progress = d.setdefault("progress", {})
    try:
        await post_entry(context.bot, entry["channel"], entry, progress)
    except Exception as e:
        logger.exception("Failed to post submission to %s: %s", entry["channel"], e)
        await update.message.reply_text(
            "Failed to post to the channel. Your submission is saved: wait a minute "
            "and send /done to retry, or /cancel. If it keeps failing, contact admin."
        )
        return FILES

    entry["message_ids"] = progress.get("message_ids", [])
    sid = uuid.uuid4().hex[:12]
    posts = context.bot_data.setdefault("posts", {})
    posts[sid] = {
        "channel": entry["channel"],
        "message_ids": entry["message_ids"],
        "user_id": user.id,
    }
    while len(posts) > MAX_TRACKED_POSTS:  # dicts keep insertion order: drop oldest
        del posts[next(iter(posts))]
    context.user_data.clear()
    logger.info("Submission from user %s posted to %s", user.id, entry["channel"])
    await update.message.reply_text("Submitted successfully. Send /start to add another.")
    await alert_admin(context, sid, entry)
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Submission canceled.")
    return ConversationHandler.END


HELP_TEXT = (
    "This bot collects past exams and study materials for BITS students.\n\n"
    f"Exams are posted to {CHANNEL_ID} and study materials to {SOURCE_CHANNEL_ID}.\n\n"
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
            CREDITS: [CallbackQueryHandler(credits_choice, pattern="^credits:")],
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
    app.add_handler(CommandHandler("unban", unban_command))
    app.add_handler(CallbackQueryHandler(on_moderate, pattern="^mod:"))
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
    if ADMIN_CHAT_ID:
        logger.info("Admin alerts go to chat %s", ADMIN_CHAT_ID)
    else:
        logger.info("Admin alerts start once @%s messages the bot", ADMIN_USERNAME)
    logger.info("Bot starting polling.")
    build_app().run_polling(
        timeout=50,  # long polls: far fewer requests while idle
        bootstrap_retries=-1,  # keep trying if the network is down at startup
        # skips edited messages, which the handlers can't process
        allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY],
    )


if __name__ == "__main__":
    main()
