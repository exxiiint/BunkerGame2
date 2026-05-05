from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.db.models import GamePhase, GameStatus, LobbyStatus, PlayerStatus


@dataclass(frozen=True)
class CategoryView:
    code: str
    title: str
    icon: str
    css_class: str


CATEGORY_VIEWS = {
    "profession": CategoryView("profession", "Профессия", "🧰", "cat-profession"),
    "health": CategoryView("health", "Здоровье", "❤️", "cat-health"),
    "hobby": CategoryView("hobby", "Хобби", "🎲", "cat-hobby"),
    "trait": CategoryView("trait", "Черта характера", "🧠", "cat-trait"),
    "inventory": CategoryView("inventory", "Багаж", "🎒", "cat-inventory"),
    "bunker": CategoryView("bunker", "Бункер", "⚙️", "cat-bunker"),
}

DEFAULT_CATEGORY = CategoryView("unknown", "Карта", "◼", "cat-default")

PHASE_LABELS = {
    GamePhase.BUNKER_CHOICE: "Открытие бункера",
    GamePhase.REVEAL_TURN: "Раскрытие карт",
    GamePhase.VOTING: "Голосование",
    GamePhase.FINISHED: "Финал",
}

GAME_STATUS_LABELS = {
    GameStatus.ACTIVE: "Идёт игра",
    GameStatus.FINISHED: "Игра завершена",
}

LOBBY_STATUS_LABELS = {
    LobbyStatus.OPEN: "Открыто",
    LobbyStatus.IN_GAME: "Игра началась",
    LobbyStatus.CLOSED: "Закрыто",
}

PLAYER_STATUS_LABELS = {
    PlayerStatus.ALIVE: "в игре",
    PlayerStatus.EXILED: "изгнан",
}

EVENT_LABELS = {
    "game_started": "Партия началась",
    "bunker_opened": "Открыта карта бункера",
    "card_revealed": "Игрок раскрыл карту",
    "voting_started": "Началось голосование",
    "vote_cast": "Голос принят",
    "vote_tie": "Ничья в голосовании",
    "player_exiled": "Игрок изгнан",
    "voting_next": "Следующее голосование",
    "round_started": "Начался новый раунд",
    "game_finished": "Партия завершена",
}


def category_view(category: str | None, title: str | None = None) -> CategoryView:
    if category == "bunker" or title == "Бункер":
        return CATEGORY_VIEWS["bunker"]
    if category and category in CATEGORY_VIEWS:
        return CATEGORY_VIEWS[category]
    return DEFAULT_CATEGORY


def phase_label(phase: GamePhase | str) -> str:
    try:
        phase_value = phase if isinstance(phase, GamePhase) else GamePhase(str(phase))
    except ValueError:
        return str(phase)
    return PHASE_LABELS.get(phase_value, phase_value.value)


def game_status_label(status: GameStatus | str) -> str:
    try:
        status_value = status if isinstance(status, GameStatus) else GameStatus(str(status))
    except ValueError:
        return str(status)
    return GAME_STATUS_LABELS.get(status_value, status_value.value)


def lobby_status_label(status: LobbyStatus | str) -> str:
    try:
        status_value = status if isinstance(status, LobbyStatus) else LobbyStatus(str(status))
    except ValueError:
        return str(status)
    return LOBBY_STATUS_LABELS.get(status_value, status_value.value)


def player_status_label(status: PlayerStatus | str) -> str:
    try:
        status_value = status if isinstance(status, PlayerStatus) else PlayerStatus(str(status))
    except ValueError:
        return str(status)
    return PLAYER_STATUS_LABELS.get(status_value, status_value.value)


def event_label(event_type: str) -> str:
    return EVENT_LABELS.get(event_type, event_type)


def event_details(event_type: str, payload: dict[str, Any] | None) -> str:
    data = payload or {}
    if event_type == "bunker_opened":
        return f"Слот #{data.get('slot_no')}: {data.get('title')} — {data.get('body')}"
    if event_type == "card_revealed":
        return f"Игрок #{data.get('seat_no')}: {data.get('title')} — {data.get('body')}"
    if event_type == "vote_cast":
        return f"Игрок #{data.get('voter_seat')} выбрал игрока #{data.get('target_seat')}"
    if event_type == "vote_tie":
        candidates = ", ".join(f"#{seat}" for seat in data.get("candidates", []))
        return f"Кандидаты на переголосование: {candidates}"
    if event_type == "player_exiled":
        return f"Изгнан игрок #{data.get('seat_no')}"
    if event_type == "round_started":
        return f"Раунд {data.get('round_no')}, активный игрок #{data.get('active_seat')}"
    if event_type == "game_started":
        return (
            f"Игроков: {data.get('players_count')}, мест в бункере: "
            f"{data.get('seats_in_bunker')}"
        )
    if event_type == "game_finished":
        seats = ", ".join(f"#{seat}" for seat in data.get("alive_seats", []))
        if data.get("manual"):
            return f"Партия завершена владельцем. В бункер проходят: {seats or 'никто'}"
        return f"В бункер проходят: {seats or 'никто'}"
    return ""
