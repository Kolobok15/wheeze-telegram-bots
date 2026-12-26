# Telegram Bots Collection — Weather & Currency (aiogram 3)

Два асинхронных Telegram-бота на Python (`aiogram 3` + `aiohttp`), переработанные и доведённые до продакшн-состояния с поддержкой FSM, кэширования, прокси и локального хранения настроек.

Author: **wheeze**

---

## 1. Weather Bot (`weather-bot/`)

<img src="assets/weather_bot_avatar.jpg" width="96" alt="Weather Bot Avatar" />

### Возможности
- 🌤️ Актуальная погода на русском языке (OpenWeatherMap API): температура, ощущается как, скорость и направление ветра, влажность, давление в мм рт. ст., рассвет и закат.
- 🧥 Умная рекомендация **«Как одеться»** с учётом ощущаемой температуры, ветра и осадков.
- 📅 **Прогноз на 5 дней вперёд** (`/forecast Москва` или по inline-кнопке).
- 📍 Определение погоды по **геолокации**.
- ⭐ **Избранный город** для каждого пользователя (хранится в SQLite).
- 🔄 Поддержка резервного API-ключа и опционального HTTP/SOCKS5-прокси (`PROXY_URL`).

---

## 2. Currency Bot (`currency-bot/`)

<img src="assets/currency_bot_avatar.jpg" width="96" alt="Currency Bot Avatar" />

### Возможности
- 🏦 **Официальные курсы ЦБ РФ** (`/cbr`) с отображением дневной динамики (`📈/📉`).
- 💱 **Конвертация 160+ валют мира** через открытый API (`open.er-api.com`) с кэшированием на 10 минут.
- ⚡ **Быстрый ввод в одну строку** с пониманием русских названий и символов валют:
  - `100 usd rub`
  - `50 евро в рубли`
  - `10000 тенге в доллары`
  - `50$ руб`
- 🎛️ Пошаговый интерактивный режим на inline-кнопках (FSM) и реверс пары `⇄` в один клик.

---

## Быстрый запуск

Требуется Python 3.11+.

### Weather Bot
```bash
cd weather-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Укажите BOT_TOKEN (из @BotFather) и OWM_API_KEY (из openweathermap.org) в .env
python bot.py
```

### Currency Bot
```bash
cd currency-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Укажите BOT_TOKEN (из @BotFather) в .env
python bot.py
```

### Самопроверка API (без токена Telegram)
```bash
python bot.py --selftest
```

---

## Структура репозитория
```text
.
├── assets/
│   ├── weather_bot_avatar.jpg
│   └── currency_bot_avatar.jpg
├── weather-bot/
│   ├── bot.py
│   ├── weather_api.py
│   ├── requirements.txt
│   └── .env.example
└── currency-bot/
    ├── bot.py
    ├── currency_api.py
    ├── requirements.txt
    └── .env.example
```
