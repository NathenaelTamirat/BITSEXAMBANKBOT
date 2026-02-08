import os
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters
)

BOT_TOKEN = os.getenv("BOT_TOKEN")  # Railway will use this

CHANNEL_ID = "@BITSexamBank"
PROGRAM, BATCH, EXAM_YEAR, COURSE, EXAM_TYPE, TEACHER, CREDITS, PHOTOS = range(8)

# Step 1: Choose Department
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [[
        InlineKeyboardButton("Software", callback_data="Software"),
        InlineKeyboardButton("ITS", callback_data="ITS"),
    ]]
    await update.message.reply_text(
        "Choose the department of the Exam you are sending:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return PROGRAM

# Step 2: Program Choice
async def program_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["program"] = q.data
    keyboard = [
        [InlineKeyboardButton("1st", callback_data="1st"), InlineKeyboardButton("2nd", callback_data="2nd")],
        [InlineKeyboardButton("3rd", callback_data="3rd"), InlineKeyboardButton("4th", callback_data="4th"), InlineKeyboardButton("5th", callback_data="5th")]
    ]
    await q.edit_message_text(
        "Choose the BATCH Year you are on:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return BATCH

# Step 3: Batch Choice
async def batch_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["batch"] = q.data
    await q.edit_message_text("Input the year of the exam you take:")
    return EXAM_YEAR

# Step 4: Exam Year
async def exam_year(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["exam_year"] = update.message.text
    await update.message.reply_text("Input the course name of the exam:")
    return COURSE

# Step 5: Course Name
async def course_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["course"] = update.message.text
    keyboard = [
        [InlineKeyboardButton("Final Exam", callback_data="Final Exam"),
         InlineKeyboardButton("Mid Exam", callback_data="Mid Exam"),
         InlineKeyboardButton("Assignment", callback_data="Assignment")]
    ]
    await update.message.reply_text(
        "Select the type of exam:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return EXAM_TYPE

# Step 6: Exam Type
async def exam_type_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["exam_type"] = q.data
    await q.edit_message_text("Teacher's name? (if you remember, else type N/A):")
    return TEACHER

# Step 7: Teacher Name
async def teacher_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["teacher"] = update.message.text
    keyboard = [[InlineKeyboardButton("Yes", callback_data="Yes"), InlineKeyboardButton("No", callback_data="No")]]
    await update.message.reply_text(
        "Do you want credits?",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return CREDITS

# Step 8: Credits
async def credits_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data["credits"] = q.data
    context.user_data["photos"] = []
    await q.edit_message_text("Send exam photos. Send /done when finished.")
    return PHOTOS

# Step 9: Collect Photos
async def collect_photos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["photos"].append(update.message.photo[-1].file_id)
    await update.message.reply_text("Photo received. Send more or /done.")

# Step 10: Done
async def done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    d = context.user_data
    caption = (
        f"📝 Exam Submission\n"
        f"Department: {d['program']}\n"
        f"Batch Year: {d['batch']}\n"
        f"Exam Year: {d['exam_year']}\n"
        f"Course: {d['course']}\n"
        f"Exam Type: {d['exam_type']}\n"
        f"Teacher: {d['teacher']}"
    )
    if d["credits"] == "Yes":
        user_info = update.message.from_user.username or update.message.from_user.id
        caption += f"\nCredits: {user_info}"

    if not d["photos"]:
        await update.message.reply_text("No photos sent. Submission canceled.")
        return ConversationHandler.END

    media = [InputMediaPhoto(d["photos"][0], caption=caption)]
    for p in d["photos"][1:]:
        media.append(InputMediaPhoto(p))

    await context.bot.send_media_group(CHANNEL_ID, media)
    await update.message.reply_text("Submitted successfully.")
    context.user_data.clear()
    return ConversationHandler.END

# Fallback cancel
async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Submission canceled.")
    return ConversationHandler.END

# Main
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
            PHOTOS: [MessageHandler(filters.PHOTO, collect_photos), CommandHandler("done", done)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(conv)

    # ✅ This replaces Updater completely
    app.run_polling()

if __name__ == "__main__":
    main()
