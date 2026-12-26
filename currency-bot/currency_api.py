"""Async Currency API client: official CBR (ЦБ РФ) + Open Exchange Rates (160+ currencies) with caching."""

from __future__ import annotations

import re
import time
from typing import Any

import aiohttp

CBR_URL = "https://www.cbr-xml-daily.ru/daily_json.js"
ER_API_URL = "https://open.er-api.com/v6/latest/USD"

ALIASES: dict[str, str] = {
    # RUB
    "rub": "RUB", "rur": "RUB", "₽": "RUB",
    "руб": "RUB", "рубль": "RUB", "рубля": "RUB", "рублей": "RUB", "рубли": "RUB", "рублях": "RUB", "рубл": "RUB",
    # USD
    "usd": "USD", "$": "USD",
    "доллар": "USD", "доллара": "USD", "долларов": "USD", "доллары": "USD", "долларах": "USD",
    "бакс": "USD", "бакса": "USD", "баксов": "USD", "баксы": "USD", "дол": "USD",
    # EUR
    "eur": "EUR", "€": "EUR",
    "евро": "EUR", "еврик": "EUR", "евриков": "EUR",
    # CNY
    "cny": "CNY", "¥": "CNY",
    "юань": "CNY", "юаня": "CNY", "юаней": "CNY", "юани": "CNY",
    # BYN
    "byn": "BYN", "бел": "BYN", "белруб": "BYN", "зайчик": "BYN",
    # KZT
    "kzt": "KZT", "₸": "KZT", "тенге": "KZT",
    # GBP
    "gbp": "GBP", "£": "GBP", "фунт": "GBP", "фунта": "GBP", "фунтов": "GBP", "фунты": "GBP",
    # TRY
    "try": "TRY", "₺": "TRY", "лира": "TRY", "лиры": "TRY", "лир": "TRY",
    # UAH
    "uah": "UAH", "₴": "UAH", "гривна": "UAH", "гривны": "UAH", "гривен": "UAH",
    # JPY
    "jpy": "JPY", "иена": "JPY", "иены": "JPY", "иен": "JPY", "йена": "JPY", "йены": "JPY", "йен": "JPY",
    # CHF
    "chf": "CHF", "франк": "CHF", "франка": "CHF", "франков": "CHF",
    # PLN
    "pln": "PLN", "злотый": "PLN", "злотых": "PLN", "злотые": "PLN",
    # AED
    "aed": "AED", "дирхам": "AED", "дирхама": "AED", "дирхамов": "AED",
    # GEL / AMD / UZS / THB / KRW
    "gel": "GEL", "лари": "GEL",
    "amd": "AMD", "драм": "AMD", "драмов": "AMD",
    "uzs": "UZS", "сум": "UZS", "сумов": "UZS",
    "thb": "THB", "бат": "THB", "батта": "THB", "батов": "THB",
    "krw": "KRW", "вона": "KRW", "воны": "KRW", "вон": "KRW",
    "cad": "CAD", "aud": "AUD", "czk": "CZK", "rsd": "RSD",
}

CURRENCY_NAMES_RU: dict[str, tuple[str, str]] = {
    "RUB": ("🇷🇺", "Российский рубль"),
    "USD": ("🇺🇸", "Доллар США"),
    "EUR": ("🇪🇺", "Евро"),
    "CNY": ("🇨🇳", "Китайский юань"),
    "BYN": ("🇧🇾", "Белорусский рубль"),
    "KZT": ("🇰🇿", "Казахстанский тенге"),
    "GBP": ("🇬🇧", "Фунт стерлингов"),
    "TRY": ("🇹🇷", "Турецкая лира"),
    "JPY": ("🇯🇵", "Японская иена"),
    "CHF": ("🇨🇭", "Швейцарский франк"),
    "PLN": ("🇵🇱", "Польский злотый"),
    "AED": ("🇦🇪", "Дирхам ОАЭ"),
    "UAH": ("🇺🇦", "Гривна"),
    "GEL": ("🇬🇪", "Грузинский лари"),
    "THB": ("🇹🇭", "Тайский бат"),
    "KRW": ("🇰🇷", "Южнокорейская вона"),
}


def resolve_currency(token: str, known_codes: set[str] | None = None) -> str | None:
    clean = token.strip().lower().replace(".", "")
    if not clean:
        return None
    if clean in ALIASES:
        return ALIASES[clean]
    upper = clean.upper()
    if len(upper) == 3 and upper.isalpha():
        if known_codes is None or upper in known_codes:
            return upper
    return None


def parse_quick_query(text: str, known_codes: set[str] | None = None) -> tuple[float, str, str] | None:
    """Parse one-line conversion queries like '100 usd rub', '50 евро в рубли', 'доллар рубль'."""
    t = text.strip().replace(",", ".")
    # Separate attached symbols like 100$ or 50€
    t = re.sub(r"([$€₽£₺₴₸¥])", r" \1 ", t)
    tokens = [x for x in re.split(r"[\s/→>-]+", t) if x]
    # Drop filler words
    skip = {"в", "к", "to", "in", "курс", "переведи", "сколько", "будет", "из"}
    filtered = [x for x in tokens if x.lower() not in skip]
    if len(filtered) < 2:
        return None

    amount = 1.0
    idx = 0
    try:
        amount = float(filtered[0])
        idx = 1
    except ValueError:
        pass

    rest = filtered[idx:]
    if len(rest) < 2:
        return None

    c1 = resolve_currency(rest[0], known_codes)
    c2 = resolve_currency(rest[1], known_codes)
    if c1 and c2:
        return amount, c1, c2
    return None


class CurrencyClient:
    def __init__(self, proxy_url: str | None = None, cache_ttl: int = 600, force_cooldown: int = 60):
        self.proxy_url = proxy_url or None
        self.cache_ttl = cache_ttl
        self.force_cooldown = force_cooldown
        self._session: aiohttp.ClientSession | None = None
        self._er_cache: tuple[float, dict[str, Any]] | None = None
        self._cbr_cache: tuple[float, dict[str, Any]] | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12))
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def get_er_rates(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        ttl = self.force_cooldown if force else self.cache_ttl
        if self._er_cache and (now - self._er_cache[0]) < ttl:
            return self._er_cache[1]
        session = await self._get_session()
        async with session.get(ER_API_URL, proxy=self.proxy_url) as resp:
            data = await resp.json(content_type=None)
            if resp.status != 200 or data.get("result") != "success":
                raise RuntimeError(f"ExchangeRate API error: HTTP {resp.status}")
            self._er_cache = (now, data)
            return data

    async def get_cbr_rates(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        ttl = self.force_cooldown if force else self.cache_ttl
        if self._cbr_cache and (now - self._cbr_cache[0]) < ttl:
            return self._cbr_cache[1]
        session = await self._get_session()
        async with session.get(CBR_URL, proxy=self.proxy_url) as resp:
            data = await resp.json(content_type=None)
            if resp.status != 200 or "Valute" not in data:
                raise RuntimeError(f"CBR API error: HTTP {resp.status}")
            self._cbr_cache = (now, data)
            return data

    async def convert(self, amount: float, src: str, dst: str, force: bool = False) -> dict[str, Any]:
        data = await self.get_er_rates(force=force)
        rates = data["rates"]
        if src not in rates:
            raise ValueError(f"Неизвестная валюта: {src}")
        if dst not in rates:
            raise ValueError(f"Неизвестная валюта: {dst}")
        unit_rate = rates[dst] / rates[src]
        converted = amount * unit_rate
        return {
            "amount": amount,
            "src": src,
            "dst": dst,
            "unit_rate": unit_rate,
            "result": converted,
            "updated": data.get("time_last_update_utc", ""),
        }


def fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-9:
        return f"{int(round(val)):,}".replace(",", " ")
    if val >= 100:
        return f"{val:,.2f}".replace(",", " ")
    if val >= 1:
        return f"{val:.4f}".rstrip("0").rstrip(".")
    return f"{val:.6f}".rstrip("0").rstrip(".")


def format_conversion(res: dict[str, Any]) -> str:
    src, dst = res["src"], res["dst"]
    f1, n1 = CURRENCY_NAMES_RU.get(src, ("💱", src))
    f2, n2 = CURRENCY_NAMES_RU.get(dst, ("💱", dst))
    return (
        f"💱 <b>Конвертация валют</b>\n\n"
        f"{f1} <b>{fmt_num(res['amount'])} {src}</b> = {f2} <b>{fmt_num(res['result'])} {dst}</b>\n\n"
        f"📊 Курс: <code>1 {src} = {fmt_num(res['unit_rate'])} {dst}</code>\n"
        f"<i>{n1} → {n2}</i>"
    )


def format_cbr_summary(data: dict[str, Any]) -> str:
    valutes = data.get("Valute") or {}
    date_str = (data.get("Date") or "")[:10]
    order = ["USD", "EUR", "CNY", "BYN", "KZT", "GBP", "TRY", "JPY", "CHF"]
    lines = [f"🏦 <b>Официальные курсы ЦБ РФ</b> ({date_str})\n"]
    for code in order:
        v = valutes.get(code)
        if not v:
            continue
        nom = v["Nominal"]
        val = float(v["Value"])
        prev = float(v["Previous"])
        diff = val - prev
        arrow = "📈" if diff > 0.001 else ("📉" if diff < -0.001 else "➖")
        flag = CURRENCY_NAMES_RU.get(code, ("💱", code))[0]
        nom_prefix = f"{nom} " if nom != 1 else "1 "
        lines.append(f"{flag} <b>{nom_prefix}{code}</b> = <b>{val:.2f} ₽</b> ({arrow} {diff:+.2f})")
    return "\n".join(lines)
