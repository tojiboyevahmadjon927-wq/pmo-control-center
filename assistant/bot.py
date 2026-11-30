"""Telegram-бот: личный агент Ahmadjon (Google + PMO Control Center). Запуск: python bot.py"""
import asyncio
import logging
import os
from datetime import time

from dotenv import load_dotenv

load_dotenv(os.path.join(os.getenv("SECRETS_DIR") or os.path.dirname(os.path.abspath(__file__)), ".env"))

from telegram import Update  # noqa: E402
from telegram.constants import ChatAction  # noqa: E402
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters  # noqa: E402

import agent  # noqa: E402
import google_services as gs  # noqa: E402
import pmo_client as pmo  # noqa: E402

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # чтобы токен бота не попадал в лог
log = logging.getLogger("agent")

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
ALLOWED_ID = int(os.getenv("ALLOWED_TELEGRAM_USER_ID", "0") or 0)
MORNING_TIME = os.getenv("MORNING_TIME", "08:30")

conversations: dict[int, agent.Conversation] = {}


def is_owner(update: Update) -> bool:
    return ALLOWED_ID != 0 and update.effective_user is not None and update.effective_user.id == ALLOWED_ID


def split_message(text: str, limit: int = 4000) -> list[str]:
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > 0 else limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    parts.append(text)
    return parts


async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Доступно всем: нужно, чтобы узнать свой ID при настройке.
    await update.message.reply_text(f"Ваш Telegram ID: {update.effective_user.id}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    await update.message.reply_text(
        "Я ваш личный помощник. Спросите, например:\n"
        "• что у меня сегодня?\n"
        "• есть ли просьбы о доступе к таблицам?\n"
        "• найди таблицу заявок на установку и покажи задержки\n"
        + ("• какие задачи просрочены в PMO?\n"
           "• создай задачу «Новые тарифы» для Алии Ю., дедлайн 2027-01-15\n"
           "• переведи задачу 12 в работу, прогресс 30%\n" if pmo.enabled() else "")
        + "\n/brief — утренняя сводка сейчас\n"
        + ("/pmo — сводка дашборда PMO\n" if pmo.enabled() else "")
        + "/reset — забыть разговор"
    )


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    conversations.pop(update.effective_chat.id, None)
    await update.message.reply_text("Начинаем разговор заново.")


async def answer(chat_id: int, text: str, context: ContextTypes.DEFAULT_TYPE):
    await context.bot.send_chat_action(chat_id, ChatAction.TYPING)
    conv = conversations.setdefault(chat_id, agent.Conversation())
    try:
        reply = await asyncio.to_thread(conv.ask, text)
    except Exception as e:
        log.exception("Ошибка агента")
        if getattr(e, "code", None) == 429:
            reply = "Лимит Gemini исчерпан, повторы не помогли. Попробуйте через несколько минут; если не поможет, закончился дневной лимит."
        else:
            reply = f"Что-то пошло не так: {type(e).__name__}. Подробности в логе бота."
    for part in split_message(reply):
        await context.bot.send_message(chat_id, part)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        log.warning("Сообщение от чужого пользователя %s проигнорировано", update.effective_user.id)
        return
    await answer(update.effective_chat.id, update.message.text, context)


async def brief(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    await answer(update.effective_chat.id, agent.MORNING_PROMPT, context)


async def pmo_summary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    if not pmo.enabled():
        await update.message.reply_text("Дашборд не подключён: заполните PMO_URL, PMO_USERNAME и PMO_PASSWORD в .env.")
        return
    await answer(update.effective_chat.id,
                 "Коротко: что в PMO Control Center требует внимания сегодня? Просрочки, дедлайны недели, "
                 "продукты под риском, кто перегружен.", context)


async def morning_job(context: ContextTypes.DEFAULT_TYPE):
    # В личном чате chat_id совпадает с user_id.
    await answer(ALLOWED_ID, agent.MORNING_PROMPT, context)


def main():
    if ALLOWED_ID == 0:
        log.warning("ALLOWED_TELEGRAM_USER_ID не задан: бот отвечает только на /whoami.")
    gs.get_credentials()  # при первом запуске откроет браузер для входа в Google
    log.info("PMO Control Center: %s", f"подключён ({pmo.PMO_URL})" if pmo.enabled() else "не подключён")

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("whoami", whoami))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("brief", brief))
    app.add_handler(CommandHandler("pmo", pmo_summary))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    if ALLOWED_ID:
        hh, mm = (int(x) for x in MORNING_TIME.split(":"))
        app.job_queue.run_daily(morning_job, time(hh, mm, tzinfo=gs.TZ), days=(1, 2, 3, 4, 5))
        log.info("Утренняя сводка: пн–пт в %s (%s)", MORNING_TIME, gs.TZ)

    log.info("Бот запущен. Остановить: Ctrl+C")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
