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
from aiogram.types import ErrorEvent
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO)

import notifier  # noqa: E402
import storage  # noqa: E402
import core  # noqa: E402
import h_account, h_actions, h_admin, h_ai, h_copilot, h_issues, h_notify, h_repos, h_social  # noqa: E402
from core import ADMINS, OWNERS, Access, ClearInput, esc, tf  # noqa: E402
from emoji import e  # noqa: E402
from logger import init as log_init, tlog, who  # noqa: E402

BOT_TOKEN = os.environ["BOT_TOKEN"]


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
    for r in (h_admin.router, h_account.router, core.router, h_repos.router, h_issues.router, h_actions.router,
              h_social.router, h_copilot.router, h_notify.router, h_ai.router):
        dp.include_router(r)
    dp.errors.register(on_error)

    if not OWNERS:
        logging.warning("ADMIN_IDS is not set — there is no owner admin")
    for uid in core.SEED_ALLOWED:
        storage.set_flag(uid, "allowed", True)
    log_init(bot)
    await core.probe_premium(bot)
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Bot started at %s", datetime.now())
    tlog(f"{e('fire')} <b>Bot started</b> (admins: {len(list(ADMINS))})")
    asyncio.create_task(notifier.run(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
