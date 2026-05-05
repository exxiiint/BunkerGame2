# Бункер Онлайн

Проект содержит два отдельных режима игры «Бункер»:

- **Telegram-бот** на Aiogram: лобби, готовность, раунды, карты, голосования и история партии через Telegram.
- **Web-версия** на FastAPI: отдельные браузерные лобби, отдельные игроки, карточный интерфейс в браузере.

Telegram и Web не являются кроссплатформенными режимами. Игроки из Telegram не попадают в web-лобби, web-игроки не используют `tg_user_id`, а состояния партий хранятся в разных таблицах.

> Тексты карточек в проекте самописные. Официальные дизайн, логотипы и тексты игры не копируются.

## Быстрый Старт

Создайте `.env`:

```bash
cp .env.example .env
```

Для Telegram-бота укажите `BOT_TOKEN`, полученный через @BotFather.

Запуск всех сервисов:

```bash
docker compose up --build
```

После запуска доступны:

- Telegram-бот: сервис `bot`, команда `python -m app`
- Web-версия: [http://localhost:8000](http://localhost:8000)
- PostgreSQL: сервис `postgres`

## Запуск Telegram-Бота

Telegram-бот запускается отдельным compose-сервисом:

```bash
docker compose up --build bot postgres
```

Основной сценарий:

1. Откройте бота в Telegram и нажмите `/start`.
2. Создайте лобби или присоединитесь по 6-значному коду.
3. Все игроки отмечают готовность.
4. Владелец запускает игру.
5. Бот ведёт 5 раундов, раскрытие карт и голосования.

Полезные команды:

- `/cards` — показать свои карты
- `/history` — последние события активной партии

## Запуск Web-Версии

Web-приложение запускается отдельным compose-сервисом:

```bash
docker compose up --build web postgres
```

Откройте [http://localhost:8000](http://localhost:8000).

В браузере можно:

- создать web-лобби;
- присоединиться по коду;
- отметить готовность;
- начать игру владельцем лобби;
- смотреть свои карты;
- открывать карты бункера;
- раскрывать карты персонажа;
- голосовать за изгнание;
- смотреть историю событий партии.

Сложной авторизации нет: web-игрок определяется signed-cookie `web_player_id`.

## Архитектура

Основной стек:

- Python 3.11
- Aiogram 3.x
- FastAPI
- Jinja2
- PostgreSQL 16
- SQLAlchemy async + asyncpg
- Docker Compose
- pytest + pytest-asyncio

Контейнеры:

- `postgres` — общая PostgreSQL база данных.
- `bot` — Telegram-бот и Telegram handlers.
- `web` — FastAPI/Jinja2 браузерная версия.

Telegram-режим использует существующие таблицы:

- `users`
- `lobbies`, `lobby_members`
- `games`, `game_players`
- `player_cards`, `bunker_cards`
- `votes`
- `game_events`

Web-режим использует отдельные таблицы:

- `web_players`
- `web_lobbies`, `web_lobby_members`
- `web_games`, `web_game_players`
- `web_player_cards`, `web_bunker_cards`
- `web_votes`
- `web_game_events`

Общими остаются безопасные части доменной логики: генерация карточек (`app/services/cards.py`) и таблица голосований (`app/services/vote_rules.py`).

## Структура Проекта

```text
app/
  bot.py
  db/
    base.py
    models.py
  handlers/
    common.py
    lobby.py
    game.py
  services/
    cards.py
    lobby_service.py
    game_service.py
    web_game_service.py
    vote_rules.py
  web/
    main.py
    routes.py
    schemas.py
    templates/
    static/
tests/
  unit/
  integration/
```

## Тесты

Unit-тесты:

```bash
docker compose run --rm bot pytest -q tests/unit
```

Интеграционные тесты с PostgreSQL:

```bash
docker compose up -d postgres
docker compose run --rm bot pytest -q tests/integration
```

Все тесты:

```bash
docker compose run --rm bot pytest -q
```

Локальная проверка форматирования и типов:

```bash
docker compose run --rm bot ruff check .
docker compose run --rm bot black --check .
docker compose run --rm bot mypy
```
