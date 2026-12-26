"""Modernized Currency Converter Telegram Bot (aiogram 3 + FSM + CBR + 160+ world currencies)."""

from __future__ import annotations

import asyncio
import html
import logging
import os
import sys
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv

from currency_api import (
    CurrencyClient,
    format_cbr_summary,
    format_conversion,
    parse_quick_query,
    resolve_currency,
)

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("currency-bot")


class ThrottleMiddleware(BaseMiddleware):
    """Per-user anti-flood middleware (default 1.5s between requests)."""

    def __init__(self, rate_limit: float = 1.5, max_users: int = 2000):
        self.rate_limit = rate_limit
        self.max_users = max_users
        self._last_seen: OrderedDict[int, float] = OrderedDict()
        self._last_warn: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)
        uid = user.id
        now = time.monotonic()
        prev = self._last_seen.get(uid)
        if prev is not None and (now - prev) < self.rate_limit:
            if isinstance(event, CallbackQuery):
                await event.answer("⏳ Не так быстро, подожди пару секунд.", show_alert=False)
            elif isinstance(event, Message) and (now - self._last_warn.get(uid, 0.0)) > 8.0:
                self._last_warn[uid] = now
                await event.answer("⏳ Слишком часто! Подожди пару секунд между запросами.")
            return None
        self._last_seen[uid] = now
        self._last_seen.move_to_end(uid)
        while len(self._last_seen) > self.max_users:
            old_uid, _ = self._last_seen.popitem(last=False)
            self._last_warn.pop(old_uid, None)
        return await handler(event, data)


class ConvertState(StatesGroup):
    waiting_from = State()
    waiting_to = State()
    waiting_amount = State()


def main_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💱 Конвертировать"), KeyboardButton(text="🏦 Курсы ЦБ РФ")],
            [KeyboardButton(text="🇺🇸 USD → RUB"), KeyboardButton(text="🇪🇺 EUR → RUB")],
        ],
        resize_keyboard=True,
    )


def currency_picker_kb(prefix: str) -> InlineKeyboardMarkup:
    codes = [
        ("🇺🇸 USD", "USD"), ("🇪🇺 EUR", "EUR"), ("🇷🇺 RUB", "RUB"),
        ("🇨🇳 CNY", "CNY"), ("🇧🇾 BYN", "BYN"), ("🇰🇿 KZT", "KZT"),
        ("🇹🇷 TRY", "TRY"), ("🇬🇧 GBP", "GBP"), ("🇯🇵 JPY", "JPY"),
    ]
    rows = []
    for i in range(0, len(codes), 3):
        rows.append(
            [InlineKeyboardButton(text=label, callback_data=f"{prefix}:{code}") for label, code in codes[i : i + 3]]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def conv_actions_kb(amount: float, src: str, dst: str) -> InlineKeyboardMarkup:
    amt_str = str(int(amount)) if amount == int(amount) else f"{amount:.2f}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"⇄ {dst} → {src}", callback_data=f"swap:{amt_str}:{dst}:{src}"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data=f"swap:{amt_str}:{src}:{dst}"),
            ],
            [InlineKeyboardButton(text="🏦 Курсы ЦБ РФ", callback_data="cbr")],
        ]
    )


router = Router()
currency_client: CurrencyClient


async def reply_conversion(msg: Message, amount: float, src: str, dst: str) -> None:
    try:
        res = await currency_client.convert(amount, src, dst)
    except ValueError as exc:
        await msg.answer(f"❌ {html.escape(str(exc))}")
        return
    except Exception as exc:
        log.exception("Conversion failed %s %s->%s", amount, src, dst)
        await msg.answer(f"⚠️ Не удалось получить курс: {html.escape(str(exc))}")
        return
    await msg.answer(format_conversion(res), reply_markup=conv_actions_kb(amount, src, dst))


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    text = (
        "👋 <b>Привет! Я бот курсов и конвертации валют.</b>\n\n"
        "Что я умею:\n"
        "• 🏦 Официальные курсы <b>ЦБ РФ</b> с динамикой за день\n"
        "• 💱 Конвертация <b>160+ валют мира</b> (по кнопкам или в одну строку)\n\n"
        "Просто напиши, например:\n"
        "• <code>100 usd rub</code>\n"
        "• <code>50 евро в рубли</code>\n"
        "• <code>доллар юань</code>\n"
        "или нажми кнопку ниже:"
    )
    await message.answer(text, reply_markup=main_reply_kb())


@router.message(Command("cbr"))
@router.message(F.text == "🏦 Курсы ЦБ РФ")
async def cmd_cbr(message: Message, state: FSMContext) -> None:
    await state.clear()
    try:
        data = await currency_client.get_cbr_rates()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🔄 Обновить ЦБ РФ", callback_data="cbr_force")]]
        )
        await message.answer(format_cbr_summary(data), reply_markup=kb)
    except Exception as exc:
        await message.answer(f"⚠️ Не удалось загрузить курсы ЦБ РФ: {html.escape(str(exc))}")


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "ℹ️ <b>Как пользоваться:</b>\n"
        "• Пиши в одну строку: <code>100$ руб</code>, <code>250 eur rub</code>, <code>10000 тенге в доллары</code>\n"
        "• <code>/cbr</code> — официальные курсы ЦБ РФ\n"
        "• Или нажми <b>«💱 Конвертировать»</b> для пошагового выбора."
    )


@router.message(F.text == "🇺🇸 USD → RUB")
async def quick_usd_rub(message: Message, state: FSMContext) -> None:
    await state.clear()
    await reply_conversion(message, 1.0, "USD", "RUB")


@router.message(F.text == "🇪🇺 EUR → RUB")
async def quick_eur_rub(message: Message, state: FSMContext) -> None:
    await state.clear()
    await reply_conversion(message, 1.0, "EUR", "RUB")


@router.message(F.text == "💱 Конвертировать")
async def start_convert(message: Message, state: FSMContext) -> None:
    await state.set_state(ConvertState.waiting_from)
    await message.answer(
        "1️⃣ Выбери валюту, <b>из которой</b> переводим (или напиши код/название, например <code>USD</code> или <code>доллар</code>):",
        reply_markup=currency_picker_kb("from"),
    )


@router.callback_query(F.data == "cbr")
@router.callback_query(F.data == "cbr_force")
async def cb_cbr(callback: CallbackQuery) -> None:
    force = callback.data == "cbr_force"
    await callback.answer("Обновляю курсы ЦБ РФ...")
    try:
        data = await currency_client.get_cbr_rates(force=force)
        text = format_cbr_summary(data)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🔄 Обновить ЦБ РФ", callback_data="cbr_force")]]
        )
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except Exception:
            await callback.message.answer(text, reply_markup=kb)
    except Exception as exc:
        await callback.message.answer(f"⚠️ Ошибка ЦБ РФ: {html.escape(str(exc))}")


@router.callback_query(F.data.startswith("from:"))
async def cb_pick_from(callback: CallbackQuery, state: FSMContext) -> None:
    src = callback.data.split(":", 1)[1]
    await state.update_data(src=src)
    await state.set_state(ConvertState.waiting_to)
    await callback.answer()
    await callback.message.edit_text(
        f"2️⃣ Из <b>{src}</b> — выбери валюту, <b>в которую</b> переводим (или напиши текстом):",
        reply_markup=currency_picker_kb("to"),
    )


@router.callback_query(F.data.startswith("to:"))
async def cb_pick_to(callback: CallbackQuery, state: FSMContext) -> None:
    dst = callback.data.split(":", 1)[1]
    st = await state.get_data()
    src = st.get("src", "USD")
    await state.update_data(dst=dst)
    await state.set_state(ConvertState.waiting_amount)
    await callback.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1", callback_data=f"swap:1:{src}:{dst}"),
                InlineKeyboardButton(text="10", callback_data=f"swap:10:{src}:{dst}"),
                InlineKeyboardButton(text="100", callback_data=f"swap:100:{src}:{dst}"),
                InlineKeyboardButton(text="1000", callback_data=f"swap:1000:{src}:{dst}"),
            ]
        ]
    )
    await callback.message.edit_text(
        f"3️⃣ Введи сумму в <b>{src}</b> для перевода в <b>{dst}</b> (или выбери готовую):",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("swap:"))
async def cb_swap(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    _, amt_s, src, dst = callback.data.split(":", 3)
    await callback.answer("Считаю...")
    try:
        res = await currency_client.convert(float(amt_s), src, dst, force=True)
        text = format_conversion(res)
        kb = conv_actions_kb(float(amt_s), src, dst)
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except Exception:
            await callback.message.answer(text, reply_markup=kb)
    except Exception as exc:
        await callback.message.answer(f"⚠️ Ошибка: {html.escape(str(exc))}")


@router.message(ConvertState.waiting_from, F.text)
async def fsm_from(message: Message, state: FSMContext) -> None:
    # Allow one-line shortcut even inside FSM
    quick = parse_quick_query(message.text)
    if quick:
        await state.clear()
        await reply_conversion(message, *quick)
        return
    src = resolve_currency(message.text)
    if not src:
        await message.answer("❌ Не узнал валюту. Введи 3-буквенный код (например <code>USD</code>, <code>EUR</code>, <code>RUB</code>) или выбери кнопкой.", reply_markup=currency_picker_kb("from"))
        return
    await state.update_data(src=src)
    await state.set_state(ConvertState.waiting_to)
    await message.answer(f"2️⃣ Из <b>{src}</b> — теперь введи или выбери целевую валюту:", reply_markup=currency_picker_kb("to"))


@router.message(ConvertState.waiting_to, F.text)
async def fsm_to(message: Message, state: FSMContext) -> None:
    dst = resolve_currency(message.text)
    if not dst:
        await message.answer("❌ Не узнал валюту. Введи код (например <code>RUB</code>, <code>EUR</code>) или выбери кнопкой.", reply_markup=currency_picker_kb("to"))
        return
    st = await state.get_data()
    src = st.get("src", "USD")
    await state.clear()
    await reply_conversion(message, 1.0, src, dst)


@router.message(ConvertState.waiting_amount, F.text)
async def fsm_amount(message: Message, state: FSMContext) -> None:
    raw = message.text.strip().replace(",", ".").replace(" ", "")
    try:
        amount = float(raw)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ Введи положительное число, например: <code>150</code>")
        return
    st = await state.get_data()
    src, dst = st.get("src", "USD"), st.get("dst", "RUB")
    await state.clear()
    await reply_conversion(message, amount, src, dst)


@router.message(F.text)
async def handle_quick_text(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if not text or text.startswith("/"):
        return
    try:
        er = await currency_client.get_er_rates()
        known = set(er["rates"].keys())
    except Exception:
        known = None
    parsed = parse_quick_query(text, known)
    if parsed:
        await state.clear()
        await reply_conversion(message, *parsed)
        return
    # Single currency -> compare to RUB (or USD if RUB)
    single = resolve_currency(text, known)
    if single:
        await state.clear()
        dst = "USD" if single == "RUB" else "RUB"
        await reply_conversion(message, 1.0, single, dst)
        return
    await message.answer(
        "Не понял запрос 🤔 Напиши, например: <code>100 usd rub</code>, <code>50 евро в рубли</code> или нажми <b>«💱 Конвертировать»</b>."
    )


async def run_selftest() -> int:
    proxy = os.getenv("PROXY_URL") or os.getenv("HTTPS_PROXY")
    client = CurrencyClient(proxy)
    try:
        cbr = await client.get_cbr_rates()
        print(format_cbr_summary(cbr))
        print("---")
        for q in ("100 usd rub", "50 евро в рубли", "10000 тенге в доллары"):
            parsed = parse_quick_query(q)
            assert parsed is not None, f"Failed to parse: {q}"
            res = await client.convert(*parsed)
            print(f"Query: {q} -> {res['amount']} {res['src']} = {res['result']:.2f} {res['dst']}")
        print("=== CURRENCY BOT SELFTEST PASSED ===")
        return 0
    finally:
        await client.close()


async def main() -> None:
    global currency_client
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token or token.startswith("REPLACE_"):
        log.error("BOT_TOKEN is not set in %s", BASE_DIR / ".env")
        sys.exit(2)

    proxy_url = (os.getenv("PROXY_URL") or "").strip() or None
    currency_client = CurrencyClient(proxy_url)
    session = AiohttpSession(proxy=proxy_url) if proxy_url else AiohttpSession()
    bot = Bot(token=token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    throttle = ThrottleMiddleware(rate_limit=1.5)
    dp.message.middleware(throttle)
    dp.callback_query.middleware(throttle)
    dp.include_router(router)

    try:
        me = await bot.get_me()
        log.info("Starting Currency Bot @%s (id=%s) via proxy=%s", me.username, me.id, proxy_url or "direct")
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Главное меню"),
                BotCommand(command="cbr", description="Официальные курсы ЦБ РФ"),
                BotCommand(command="help", description="Примеры запросов"),
            ]
        )
        await dp.start_polling(bot)
    finally:
        await currency_client.close()
        await bot.session.close()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(asyncio.run(run_selftest()))
    asyncio.run(main())
