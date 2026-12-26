"""Modernized Weather Telegram Bot (aiogram 3 + FSM + SQLite favorites + 5-day forecast)."""

from __future__ import annotations

import asyncio
import html
import logging
import os
import sqlite3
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

from weather_api import WeatherClient, format_current_weather, format_forecast_5d

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("weather-bot")

DB_PATH = BASE_DIR / "data" / "users.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def init_db() -> None:
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                fav_city TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


def get_fav_city(user_id: int) -> str | None:
    with sqlite3.connect(DB_PATH) as con:
        row = con.execute("SELECT fav_city FROM users WHERE user_id=?", (user_id,)).fetchone()
        return row[0] if row and row[0] else None


def set_fav_city(user_id: int, city: str) -> None:
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            """
            INSERT INTO users (user_id, fav_city, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET fav_city=excluded.fav_city, updated_at=CURRENT_TIMESTAMP
            """,
            (user_id, city),
        )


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


class WeatherState(StatesGroup):
    waiting_city = State()


def main_reply_kb(fav_city: str | None = None) -> ReplyKeyboardMarkup:
    rows = []
    if fav_city:
        rows.append([KeyboardButton(text=f"⭐ {fav_city}")])
    rows.append([KeyboardButton(text="🌤️ Узнать погоду"), KeyboardButton(text="📍 По геолокации", request_location=True)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def weather_actions_kb(city_query: str, is_fav: bool = False) -> InlineKeyboardMarkup:
    safe_city = city_query[:48]
    fav_btn = (
        InlineKeyboardButton(text="✅ Мой город", callback_data="noop")
        if is_fav
        else InlineKeyboardButton(text="⭐ Сделать моим городом", callback_data=f"fav:{safe_city}")
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📅 Прогноз на 5 дней", callback_data=f"fc:{safe_city}"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data=f"now:{safe_city}"),
            ],
            [fav_btn],
        ]
    )


def quick_cities_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Лондон", callback_data="now:Лондон"),
                InlineKeyboardButton(text="Москва", callback_data="now:Москва"),
                InlineKeyboardButton(text="Санкт-Петербург", callback_data="now:Санкт-Петербург"),
            ],
            [
                InlineKeyboardButton(text="Казань", callback_data="now:Казань"),
                InlineKeyboardButton(text="Сочи", callback_data="now:Сочи"),
                InlineKeyboardButton(text="Минск", callback_data="now:Минск"),
            ],
        ]
    )


router = Router()
weather_client: WeatherClient


async def send_weather_for_city(target_msg: Message, user_id: int, city: str) -> None:
    try:
        data = await weather_client.current_by_city(city)
    except Exception as exc:
        log.exception("Weather fetch failed for %s", city)
        await target_msg.answer(f"⚠️ Не удалось получить погоду: {html.escape(str(exc))}")
        return

    if str(data.get("cod")) != "200":
        await target_msg.answer(
            f"❌ Город <b>{html.escape(city)}</b> не найден. Проверь написание и попробуй ещё раз (например: <code>Москва</code> или <code>London</code>)."
        )
        return

    resolved_name = data.get("name") or city
    fav = get_fav_city(user_id)
    text = format_current_weather(data)
    await target_msg.answer(text, reply_markup=weather_actions_kb(resolved_name, is_fav=(fav == resolved_name)))


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    fav = get_fav_city(message.from_user.id)
    text = (
        "👋 <b>Привет! Я бот прогноза погоды.</b>\n\n"
        "Что я умею:\n"
        "• 🌤️ Погода прямо сейчас + совет, как одеться\n"
        "• 📅 Прогноз на 5 дней вперёд\n"
        "• 📍 Погода по твоей геолокации\n"
        "• ⭐ Сохранение любимого города\n\n"
        "Просто <b>напиши название любого города</b> или выбери ниже:"
    )
    await message.answer(text, reply_markup=main_reply_kb(fav))
    await message.answer("Быстрый выбор города:", reply_markup=quick_cities_kb())


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "ℹ️ <b>Помощь:</b>\n"
        "• Просто напиши название города (например: <code>Москва</code>, <code>Москва</code>, <code>Токио</code>)\n"
        "• <code>/forecast Москва</code> — сразу прогноз на 5 дней\n"
        "• Или отправь геопозицию кнопкой «📍 По геолокации»."
    )


@router.message(Command("forecast"))
async def cmd_forecast(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)
    city = parts[1].strip() if len(parts) > 1 else get_fav_city(message.from_user.id)
    if not city:
        await message.answer("Напиши город после команды, например: <code>/forecast Москва</code>")
        return
    try:
        data = await weather_client.forecast_by_city(city)
    except Exception as exc:
        await message.answer(f"⚠️ Ошибка прогноза: {html.escape(str(exc))}")
        return
    if str(data.get("cod")) != "200":
        await message.answer(f"❌ Город <b>{html.escape(city)}</b> не найден.")
        return
    await message.answer(format_forecast_5d(data))


@router.message(F.location)
async def handle_location(message: Message, state: FSMContext) -> None:
    await state.clear()
    loc = message.location
    try:
        data = await weather_client.current_by_coords(loc.latitude, loc.longitude)
    except Exception as exc:
        await message.answer(f"⚠️ Ошибка получения погоды по геолокации: {html.escape(str(exc))}")
        return
    if str(data.get("cod")) != "200":
        await message.answer("❌ Не удалось определить погоду для этих координат.")
        return
    resolved = data.get("name") or f"{loc.latitude:.2f},{loc.longitude:.2f}"
    fav = get_fav_city(message.from_user.id)
    await message.answer(
        format_current_weather(data),
        reply_markup=weather_actions_kb(resolved, is_fav=(fav == resolved)),
    )


@router.message(F.text == "🌤️ Узнать погоду")
async def ask_city(message: Message, state: FSMContext) -> None:
    await state.set_state(WeatherState.waiting_city)
    await message.answer("✍️ Напиши название города (например: <code>Москва</code>):", reply_markup=quick_cities_kb())


@router.message(F.text.startswith("⭐ "))
async def handle_fav_button(message: Message, state: FSMContext) -> None:
    await state.clear()
    city = message.text[2:].strip()
    await send_weather_for_city(message, message.from_user.id, city)


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer("Этот город уже в избранном ⭐")


@router.callback_query(F.data.startswith("now:"))
async def cb_now(callback: CallbackQuery) -> None:
    city = callback.data[4:].strip()
    await callback.answer("Обновляю погоду...")
    try:
        data = await weather_client.current_by_city(city, force=True)
    except Exception as exc:
        await callback.message.answer(f"⚠️ Ошибка: {html.escape(str(exc))}")
        return
    if str(data.get("cod")) != "200":
        await callback.message.answer(f"❌ Город <b>{html.escape(city)}</b> не найден.")
        return
    resolved = data.get("name") or city
    fav = get_fav_city(callback.from_user.id)
    text = format_current_weather(data)
    kb = weather_actions_kb(resolved, is_fav=(fav == resolved))
    try:
        await callback.message.edit_text(text, reply_markup=kb)
    except Exception:
        pass


@router.callback_query(F.data.startswith("fc:"))
async def cb_forecast(callback: CallbackQuery) -> None:
    city = callback.data[3:].strip()
    await callback.answer("Загружаю прогноз на 5 дней...")
    try:
        data = await weather_client.forecast_by_city(city)
    except Exception as exc:
        await callback.message.answer(f"⚠️ Ошибка прогноза: {html.escape(str(exc))}")
        return
    if str(data.get("cod")) != "200":
        await callback.message.answer(f"❌ Прогноз для <b>{html.escape(city)}</b> не найден.")
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Погода сейчас", callback_data=f"now:{city}")]]
    )
    try:
        await callback.message.edit_text(format_forecast_5d(data), reply_markup=kb)
    except Exception:
        await callback.message.answer(format_forecast_5d(data), reply_markup=kb)


@router.callback_query(F.data.startswith("fav:"))
async def cb_fav(callback: CallbackQuery) -> None:
    city = callback.data[4:].strip()
    set_fav_city(callback.from_user.id, city)
    await callback.answer(f"⭐ {city} сохранён как твой город!")
    try:
        await callback.message.edit_reply_markup(reply_markup=weather_actions_kb(city, is_fav=True))
    except Exception:
        pass
    await callback.message.answer(f"⭐ Город <b>{html.escape(city)}</b> добавлен на быструю кнопку.", reply_markup=main_reply_kb(city))


@router.message(F.text)
async def handle_any_city_text(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if not text or text.startswith("/"):
        return
    await state.clear()
    await send_weather_for_city(message, message.from_user.id, text)


@router.message()
async def handle_non_text(message: Message) -> None:
    await message.answer("Напиши название города текстом или отправь геолокацию 📍")


async def run_selftest() -> int:
    owm_key = os.getenv("OWM_API_KEY", "").strip()
    owm_backup = os.getenv("OWM_API_KEY_BACKUP", "").strip()
    if not owm_key:
        raise SystemExit("Set OWM_API_KEY in .env before running --selftest")
    proxy = os.getenv("PROXY_URL") or os.getenv("HTTPS_PROXY")
    client = WeatherClient(owm_key, owm_backup, proxy)
    try:
        cur = await client.current_by_city("Москва")
        assert str(cur.get("cod")) == "200", f"Bad current weather response: {cur}"
        print(format_current_weather(cur))
        print("---")
        fc = await client.forecast_by_city("Москва")
        assert str(fc.get("cod")) == "200", f"Bad forecast response: {fc}"
        print(format_forecast_5d(fc))
        print("=== WEATHER BOT SELFTEST PASSED ===")
        return 0
    finally:
        await client.close()


async def main() -> None:
    global weather_client
    init_db()

    token = os.getenv("BOT_TOKEN", "").strip()
    if not token or token.startswith("REPLACE_"):
        log.error("BOT_TOKEN is not set in %s", BASE_DIR / ".env")
        sys.exit(2)

    owm_key = os.getenv("OWM_API_KEY", "").strip()
    owm_backup = os.getenv("OWM_API_KEY_BACKUP", "").strip()
    proxy_url = (os.getenv("PROXY_URL") or "").strip() or None

    weather_client = WeatherClient(owm_key, owm_backup, proxy_url)
    session = AiohttpSession(proxy=proxy_url) if proxy_url else AiohttpSession()
    bot = Bot(token=token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    throttle = ThrottleMiddleware(rate_limit=1.5)
    dp.message.middleware(throttle)
    dp.callback_query.middleware(throttle)
    dp.include_router(router)

    try:
        me = await bot.get_me()
        log.info("Starting Weather Bot @%s (id=%s) via proxy=%s", me.username, me.id, proxy_url or "direct")
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Главное меню"),
                BotCommand(command="forecast", description="Прогноз на 5 дней (/forecast Москва)"),
                BotCommand(command="help", description="Как пользоваться ботом"),
            ]
        )
        await dp.start_polling(bot)
    finally:
        await weather_client.close()
        await bot.session.close()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(asyncio.run(run_selftest()))
    asyncio.run(main())
