"""Telegram GitHub Manager Bot — entry point (aiogram 3)."""
import asyncio
import logging
import os
import traceback
from datetime import datetime

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO)

from ghbot import notifier  # noqa: E402
from ghbot import storage  # noqa: E402
from ghbot import core  # noqa: E402
from ghbot.handlers import (account as h_account, actions as h_actions, admin as h_admin, agent as h_agent,  # noqa: E402
                            ai as h_ai, commands as h_commands, copilot as h_copilot, issues as h_issues,
                            notify as h_notify, repos as h_repos, social as h_social)
from ghbot.core import ADMINS, OWNERS, Access, ClearInput, esc  # noqa: E402
from ghbot.emoji import e  # noqa: E402
from ghbot.logger import init as log_init, tlog, who  # noqa: E402

BOT_TOKEN = os.environ["BOT_TOKEN"]

# Telegram's "/" menu
COMMANDS = [
    BotCommand(command="start", description="Home menu"),
    BotCommand(command="ai", description="Ask the AI agent to do something on GitHub"),
    BotCommand(command="repos", description="List my repositories"),
    BotCommand(command="new", description="Create a repository: /new name [public] [description]"),
    BotCommand(command="tree", description="Show all files of a repo"),
    BotCommand(command="issues", description="List issues of a repo"),
    BotCommand(command="prs", description="List pull requests of a repo"),
    BotCommand(command="runs", description="Latest GitHub Actions runs"),
    BotCommand(command="me", description="My GitHub account"),
    BotCommand(command="help", description="All commands"),
    BotCommand(command="cancel", description="Cancel the current action"),
]


async def on_error(event: ErrorEvent):
    ex = event.exception
    logging.exception("Unhandled error", exc_info=ex)
    upd = event.update
    user = None
    for part in (upd.message, upd.callback_query):
        if part and part.from_user:
            user = part.from_user
            break
    tb = "".join(traceback.format_exception_only(type(ex), ex)).strip()[:600]
    tlog(f"{e('alarm')} <b>ERROR</b> {who(user) if user else ''}\n<pre>{esc(tb)}</pre>")
    try:
        if upd.callback_query:
            await upd.callback_query.answer("⚠️ Error, please try again", show_alert=True)
        elif upd.message:
            await upd.message.answer("⚠️ Error, please try again. /start")
    except Exception:
        pass
    return True


async def main():
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True))
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(Access())
    dp.callback_query.outer_middleware(ClearInput())
    # order matters: admin first, account (/start, /cancel) before the generic input handler in core.router
    # h_commands before h_agent: the agent's plain-text catch-all must stay LAST
    for r in (h_admin.router, h_account.router, core.router, h_repos.router, h_issues.router, h_actions.router,
              h_social.router, h_copilot.router, h_notify.router, h_ai.router, h_commands.router, h_agent.router):
        dp.include_router(r)
    dp.errors.register(on_error)

    if not OWNERS:
        logging.warning("ADMIN_IDS is not set — there is no owner admin")
    for uid in core.SEED_ALLOWED:
        storage.set_flag(uid, "allowed", True)
    log_init(bot)
    await core.probe_premium(bot)
    await bot.delete_webhook(drop_pending_updates=True)
    await bot.set_my_commands(COMMANDS)
    logging.info("Bot started at %s", datetime.now())
    tlog(f"{e('fire')} <b>Bot started</b> (admins: {len(list(ADMINS))})")
    asyncio.create_task(notifier.run(bot))
    await dp.start_polling(bot)


def run():
    asyncio.run(main())


if __name__ == "__main__":
    run()
