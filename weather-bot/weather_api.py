"""Async OpenWeatherMap client with TTL caching, backup key, 5-day forecast, and clothing advice."""

from __future__ import annotations

import time
from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp

OWM_BASE = "https://api.openweathermap.org/data/2.5"

WEATHER_EMOJI = {
    "Clear": "☀️",
    "Clouds": "☁️",
    "Rain": "🌧️",
    "Drizzle": "🌦️",
    "Thunderstorm": "⛈️",
    "Snow": "❄️",
    "Mist": "🌫️",
    "Fog": "🌫️",
    "Haze": "🌫️",
    "Smoke": "🌫️",
    "Dust": "💨",
    "Squall": "💨",
    "Tornado": "🌪️",
}

WEEKDAYS_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def fmt_temp_1(val: float) -> str:
    r = round(val, 1)
    if r == 0:
        return "0.0"
    return f"{r:+.1f}"


def fmt_temp_int(val: float) -> str:
    r = round(val)
    if r == 0:
        return "0"
    return f"{r:+d}"


def wind_direction(deg: float | None) -> str:
    if deg is None:
        return ""
    dirs = ["С", "СВ", "В", "ЮВ", "Ю", "ЮЗ", "З", "СЗ"]
    return dirs[int((deg + 22.5) // 45) % 8]


def outfit_advice(temp_c: float, feels_c: float, wind_ms: float, main_cond: str) -> str:
    t = feels_c
    if t <= -15:
        base = "Тёплый пуховик, шапка, шарф, перчатки и термобельё — на улице мороз."
    elif t <= -5:
        base = "Зимняя куртка, шапка и перчатки."
    elif t <= 3:
        base = "Тёплая демисезонная или лёгкая зимняя куртка, шарф не помешает."
    elif t <= 11:
        base = "Куртка или ветровка поверх худи/свитера."
    elif t <= 18:
        base = "Кофта, худи или лёгкая ветровка."
    elif t <= 25:
        base = "Футболка или рубашка — комфортная погода."
    else:
        base = "Лёгкая светлая одежда, головной убор и вода с собой."

    extras = []
    if main_cond in ("Rain", "Drizzle", "Thunderstorm"):
        extras.append("возьми зонт или дождевик ☂️")
    elif main_cond == "Snow":
        extras.append("обувь с нескользящей подошвой ❄️")
    if wind_ms >= 8:
        extras.append("ветрено, лучше с капюшоном 💨")

    return f"{base} Дополнительно: {', '.join(extras)}." if extras else base


class WeatherClient:
    def __init__(
        self,
        api_key: str,
        backup_key: str = "",
        proxy_url: str | None = None,
        cache_ttl: int = 600,
        force_cooldown: int = 60,
        max_cache_entries: int = 500,
    ):
        self.keys = [k for k in (api_key, backup_key) if k]
        self.proxy_url = proxy_url or None
        self.cache_ttl = cache_ttl
        self.force_cooldown = force_cooldown
        self.max_cache_entries = max_cache_entries
        self._session: aiohttp.ClientSession | None = None
        # Bounded LRU TTL cache: key -> (timestamp, data)
        self._cache: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=12)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def _cache_get(self, key: tuple[Any, ...], force: bool = False) -> dict[str, Any] | None:
        entry = self._cache.get(key)
        if not entry:
            return None
        ts, data = entry
        age = time.time() - ts
        # Even on forced refresh, enforce minimum cooldown to protect API quota
        ttl = self.force_cooldown if force else self.cache_ttl
        if age < ttl:
            self._cache.move_to_end(key)
            return data
        return None

    def _cache_set(self, key: tuple[Any, ...], data: dict[str, Any]) -> None:
        self._cache[key] = (time.time(), data)
        self._cache.move_to_end(key)
        while len(self._cache) > self.max_cache_entries:
            self._cache.popitem(last=False)

    async def _request(self, endpoint: str, params: dict[str, Any], cache_key: tuple[Any, ...], force: bool = False) -> dict[str, Any]:
        cached = self._cache_get(cache_key, force=force)
        if cached is not None:
            return cached

        session = await self._get_session()
        last_err: Exception | None = None
        for key in self.keys:
            q = {**params, "appid": key, "units": "metric", "lang": "ru"}
            try:
                async with session.get(f"{OWM_BASE}/{endpoint}", params=q, proxy=self.proxy_url) as resp:
                    data = await resp.json(content_type=None)
                    if resp.status == 200:
                        self._cache_set(cache_key, data)
                        return data
                    if resp.status == 404:
                        res = {"cod": 404, "message": "city not found"}
                        # Short cache (60s) on unknown city to stop repeated spam lookups
                        self._cache_set(cache_key, res)
                        return res
                    if resp.status in (401, 429):
                        last_err = RuntimeError(f"OWM HTTP {resp.status}: {data.get('message')}")
                        continue
                    return {"cod": resp.status, "message": data.get("message", "API error")}
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"Не удалось получить данные от OpenWeatherMap: {last_err}")

    async def current_by_city(self, city: str, force: bool = False) -> dict[str, Any]:
        norm = city.strip().lower()
        return await self._request("weather", {"q": city.strip()}, ("weather", norm), force=force)

    async def current_by_coords(self, lat: float, lon: float, force: bool = False) -> dict[str, Any]:
        key = ("weather_geo", round(lat, 2), round(lon, 2))
        return await self._request("weather", {"lat": lat, "lon": lon}, key, force=force)

    async def forecast_by_city(self, city: str, force: bool = False) -> dict[str, Any]:
        norm = city.strip().lower()
        return await self._request("forecast", {"q": city.strip()}, ("forecast", norm), force=force)

    async def forecast_by_coords(self, lat: float, lon: float, force: bool = False) -> dict[str, Any]:
        key = ("forecast_geo", round(lat, 2), round(lon, 2))
        return await self._request("forecast", {"lat": lat, "lon": lon}, key, force=force)


def format_current_weather(data: dict[str, Any]) -> str:
    name = data.get("name") or "Выбранное место"
    country = (data.get("sys") or {}).get("country", "")
    title = f"{name}, {country}" if country else name

    w0 = (data.get("weather") or [{}])[0]
    main_cond = w0.get("main", "")
    desc = (w0.get("description") or main_cond or "нет данных").capitalize()
    emoji = WEATHER_EMOJI.get(main_cond, "🌤️")

    main = data.get("main") or {}
    temp = float(main.get("temp", 0.0))
    feels = float(main.get("feels_like", temp))
    humidity = main.get("humidity", "—")
    pressure_hpa = main.get("pressure")
    pressure_mm = round(pressure_hpa * 0.750062) if pressure_hpa else "—"

    wind = data.get("wind") or {}
    wind_speed = float(wind.get("speed", 0.0))
    w_dir = wind_direction(wind.get("deg"))
    wind_str = f"{wind_speed:.1f} м/с" + (f" ({w_dir})" if w_dir else "")

    tz_offset = int(data.get("timezone", 0))
    tz = timezone(timedelta(seconds=tz_offset))
    sys_info = data.get("sys") or {}
    sun_line = ""
    if sys_info.get("sunrise") and sys_info.get("sunset"):
        sr = datetime.fromtimestamp(sys_info["sunrise"], tz).strftime("%H:%M")
        ss = datetime.fromtimestamp(sys_info["sunset"], tz).strftime("%H:%M")
        sun_line = f"\n🌅 Рассвет: <b>{sr}</b> · 🌇 Закат: <b>{ss}</b>"

    advice = outfit_advice(temp, feels, wind_speed, main_cond)

    return (
        f"{emoji} <b>Погода: {title}</b>\n"
        f"<i>{desc}</i>\n\n"
        f"🌡️ Температура: <b>{fmt_temp_1(temp)}°C</b> (ощущается как <b>{fmt_temp_1(feels)}°C</b>)\n"
        f"💨 Ветер: <b>{wind_str}</b>\n"
        f"💧 Влажность: <b>{humidity}%</b> · 🧭 Давление: <b>{pressure_mm} мм рт. ст.</b>"
        f"{sun_line}\n\n"
        f"🧥 <b>Как одеться:</b> {advice}"
    )


def format_forecast_5d(data: dict[str, Any]) -> str:
    city_info = data.get("city") or {}
    name = city_info.get("name") or "Город"
    country = city_info.get("country", "")
    title = f"{name}, {country}" if country else name
    tz = timezone(timedelta(seconds=int(city_info.get("timezone", 0))))

    days: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in data.get("list") or []:
        dt = datetime.fromtimestamp(item["dt"], tz)
        days[dt.strftime("%Y-%m-%d")].append({"dt": dt, "item": item})

    lines = [f"📅 <b>Прогноз на 5 дней: {title}</b>\n"]
    for date_key in sorted(days.keys())[:5]:
        entries = days[date_key]
        dt0 = entries[0]["dt"]
        wd = WEEKDAYS_RU[dt0.weekday()]
        date_label = f"{wd}, {dt0.strftime('%d.%m')}"

        temps = [e["item"]["main"]["temp"] for e in entries]
        t_min, t_max = min(temps), max(temps)
        winds = [e["item"].get("wind", {}).get("speed", 0.0) for e in entries]
        max_wind = max(winds) if winds else 0.0

        mid = min(entries, key=lambda e: abs(e["dt"].hour - 13))["item"]
        w0 = (mid.get("weather") or [{}])[0]
        emoji = WEATHER_EMOJI.get(w0.get("main", ""), "🌤️")
        desc = (w0.get("description") or "").capitalize()

        lines.append(
            f"{emoji} <b>{date_label}</b>: <b>{fmt_temp_int(t_min)}°…{fmt_temp_int(t_max)}°C</b> · {desc} · 💨 {max_wind:.1f} м/с"
        )

    return "\n".join(lines)
