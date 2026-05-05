from __future__ import annotations

import random
import secrets
import string
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    GamePhase,
    GameStatus,
    LobbyStatus,
    PlayerStatus,
    WebBunkerCard,
    WebGame,
    WebGameEvent,
    WebGamePlayer,
    WebLobby,
    WebLobbyMember,
    WebPlayer,
    WebPlayerCard,
    WebVote,
)
from app.services.cards import generate_bunker_cards, generate_character_cards
from app.services.game_service import _next_alive_seat
from app.services.vote_rules import seats_in_bunker, votes_in_round

MIN_PLAYERS = 4
MAX_PLAYERS = 16


class WebGameError(Exception):
    pass


class NotFound(WebGameError):
    pass


class Forbidden(WebGameError):
    pass


class BadState(WebGameError):
    pass


@dataclass(frozen=True)
class LobbyMemberInfo:
    player_id: int
    display_name: str
    is_ready: bool


@dataclass(frozen=True)
class LobbyView:
    id: int
    code: str
    owner_player_id: int
    status: LobbyStatus
    members: list[LobbyMemberInfo]
    active_game_id: int | None


@dataclass(frozen=True)
class PlayerInfo:
    seat_no: int
    player_id: int
    display_name: str
    status: PlayerStatus


@dataclass(frozen=True)
class OpenBunkerResult:
    opened: WebBunkerCard
    game: WebGame
    players: list[PlayerInfo]


@dataclass(frozen=True)
class RevealResult:
    revealed: WebPlayerCard
    game: WebGame
    players: list[PlayerInfo]
    circle_completed: bool
    voting_started: bool
    next_round_started: bool


@dataclass(frozen=True)
class VotingStart:
    game: WebGame
    players: list[PlayerInfo]
    voter_seats: list[int]
    candidate_seats: list[int]


@dataclass(frozen=True)
class VoteCastResult:
    game: WebGame
    players: list[PlayerInfo]
    all_votes_collected: bool
    tie: bool
    tie_candidate_seats: list[int] | None
    exiled_seat: int | None
    round_ended: bool
    game_finished: bool


def _generate_code(length: int = 6) -> str:
    alphabet = string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _clean_display_name(display_name: str) -> str:
    cleaned = " ".join(display_name.strip().split())
    if not cleaned:
        raise BadState("Введите имя игрока")
    return cleaned[:128]


async def create_player(session: AsyncSession, display_name: str) -> WebPlayer:
    player = WebPlayer(display_name=_clean_display_name(display_name))
    session.add(player)
    await session.flush()
    return player


async def get_player(session: AsyncSession, player_id: int | None) -> WebPlayer | None:
    if player_id is None:
        return None
    return await session.get(WebPlayer, player_id)


async def update_player_name(session: AsyncSession, player_id: int, display_name: str) -> WebPlayer:
    player = await session.get(WebPlayer, player_id)
    if player is None:
        raise NotFound("Игрок не найден")
    player.display_name = _clean_display_name(display_name)
    session.add(player)
    await session.flush()
    return player


async def create_lobby(session: AsyncSession, owner_player_id: int) -> WebLobby:
    player = await session.get(WebPlayer, owner_player_id)
    if player is None:
        raise NotFound("Игрок не найден")

    for _ in range(20):
        code = _generate_code()
        exists = await session.scalar(select(WebLobby.id).where(WebLobby.code == code))
        if exists is None:
            break
    else:
        raise RuntimeError("Failed to generate unique web lobby code")

    lobby = WebLobby(
        code=code,
        owner_player_id=owner_player_id,
        status=LobbyStatus.OPEN,
    )
    session.add(lobby)
    await session.flush()

    member = WebLobbyMember(lobby_id=lobby.id, player_id=owner_player_id, is_ready=False)
    session.add(member)
    await session.flush()
    return lobby


async def get_lobby_by_code(session: AsyncSession, code: str) -> WebLobby | None:
    return await session.scalar(select(WebLobby).where(WebLobby.code == code.strip()))


async def add_member(session: AsyncSession, lobby_id: int, player_id: int) -> WebLobbyMember:
    lobby = await session.get(WebLobby, lobby_id)
    if lobby is None:
        raise NotFound("Лобби не найдено")
    if lobby.status != LobbyStatus.OPEN:
        raise BadState("Это лобби уже не принимает игроков")

    existing = await session.scalar(
        select(WebLobbyMember).where(
            WebLobbyMember.lobby_id == lobby_id,
            WebLobbyMember.player_id == player_id,
        )
    )
    if existing is not None:
        return existing

    members_count = await session.scalar(
        select(func.count(WebLobbyMember.id)).where(WebLobbyMember.lobby_id == lobby_id)
    )
    if int(members_count or 0) >= MAX_PLAYERS:
        raise BadState("В лобби уже максимум игроков")

    member = WebLobbyMember(lobby_id=lobby_id, player_id=player_id, is_ready=False)
    session.add(member)
    await session.flush()
    return member


async def join_lobby_by_code(session: AsyncSession, code: str, player_id: int) -> WebLobby:
    lobby = await get_lobby_by_code(session, code)
    if lobby is None:
        raise NotFound("Лобби с таким кодом не найдено")
    await add_member(session, lobby.id, player_id)
    return lobby


async def toggle_ready(session: AsyncSession, lobby_id: int, player_id: int) -> bool:
    member = await session.scalar(
        select(WebLobbyMember).where(
            WebLobbyMember.lobby_id == lobby_id,
            WebLobbyMember.player_id == player_id,
        )
    )
    if member is None:
        raise Forbidden("Вы не участник этого лобби")
    member.is_ready = not member.is_ready
    session.add(member)
    await session.flush()
    return member.is_ready


async def lobby_view(session: AsyncSession, lobby_id: int) -> LobbyView:
    lobby = await session.get(WebLobby, lobby_id)
    if lobby is None:
        raise NotFound("Лобби не найдено")

    rows = (
        await session.execute(
            select(WebLobbyMember.player_id, WebPlayer.display_name, WebLobbyMember.is_ready)
            .join(WebPlayer, WebPlayer.id == WebLobbyMember.player_id)
            .where(WebLobbyMember.lobby_id == lobby_id)
            .order_by(WebLobbyMember.joined_at.asc(), WebLobbyMember.id.asc())
        )
    ).all()

    game_id = await session.scalar(
        select(WebGame.id)
        .where(WebGame.lobby_id == lobby_id)
        .order_by(WebGame.created_at.desc())
        .limit(1)
    )

    members = [
        LobbyMemberInfo(player_id=int(r[0]), display_name=str(r[1]), is_ready=bool(r[2]))
        for r in rows
    ]
    return LobbyView(
        id=lobby.id,
        code=lobby.code,
        owner_player_id=lobby.owner_player_id,
        status=lobby.status,
        members=members,
        active_game_id=int(game_id) if game_id is not None else None,
    )


async def _get_game_locked(session: AsyncSession, game_id: int) -> WebGame:
    game = await session.scalar(select(WebGame).where(WebGame.id == game_id).with_for_update())
    if game is None:
        raise NotFound("Партия не найдена")
    return game


async def _get_players(session: AsyncSession, game_id: int) -> list[PlayerInfo]:
    rows = (
        await session.execute(
            select(
                WebGamePlayer.seat_no,
                WebGamePlayer.player_id,
                WebPlayer.display_name,
                WebGamePlayer.status,
            )
            .join(WebPlayer, WebPlayer.id == WebGamePlayer.player_id)
            .where(WebGamePlayer.game_id == game_id)
            .order_by(WebGamePlayer.seat_no.asc())
        )
    ).all()
    return [
        PlayerInfo(
            seat_no=int(r[0]),
            player_id=int(r[1]),
            display_name=str(r[2]),
            status=r[3],
        )
        for r in rows
    ]


async def start_game(session: AsyncSession, lobby_id: int, initiator_player_id: int) -> WebGame:
    lobby = await session.get(WebLobby, lobby_id)
    if lobby is None:
        raise NotFound("Лобби не найдено")
    if lobby.status != LobbyStatus.OPEN:
        raise BadState("Лобби уже не открыто")
    if lobby.owner_player_id != initiator_player_id:
        raise Forbidden("Начать игру может только владелец лобби")

    members = (
        await session.execute(
            select(WebLobbyMember.player_id, WebLobbyMember.is_ready, WebPlayer.display_name)
            .join(WebPlayer, WebPlayer.id == WebLobbyMember.player_id)
            .where(WebLobbyMember.lobby_id == lobby_id)
            .order_by(WebLobbyMember.joined_at.asc(), WebLobbyMember.id.asc())
        )
    ).all()

    if len(members) < MIN_PLAYERS or len(members) > MAX_PLAYERS:
        raise BadState("Для игры нужно от 4 до 16 игроков")
    if any(not bool(member[1]) for member in members):
        raise BadState("Не все игроки готовы")

    players_count = len(members)
    bunker_seats = seats_in_bunker(players_count)
    game = WebGame(
        lobby_id=lobby_id,
        status=GameStatus.ACTIVE,
        phase=GamePhase.BUNKER_CHOICE,
        players_count=players_count,
        seats_in_bunker=bunker_seats,
        round_no=1,
        active_seat=1,
        turn_seat=1,
        vote_no=0,
        vote_attempt=0,
        vote_candidate_seats=None,
        last_exiled_seat=None,
    )
    session.add(game)
    await session.flush()

    for seat_no, row in enumerate(members, start=1):
        session.add(
            WebGamePlayer(
                game_id=game.id,
                player_id=int(row[0]),
                seat_no=seat_no,
                status=PlayerStatus.ALIVE,
            )
        )

    seed = secrets.randbits(64)
    rng = random.Random(seed)

    per_seat = generate_character_cards(players_count, rng=rng)
    for seat_no, cards in per_seat.items():
        for card in cards:
            session.add(
                WebPlayerCard(
                    game_id=game.id,
                    seat_no=seat_no,
                    category=card.category,
                    title=card.title,
                    body=card.body,
                    is_revealed=False,
                    revealed_round=None,
                    revealed_at=None,
                )
            )

    for bunker_card in generate_bunker_cards(rng=rng):
        session.add(
            WebBunkerCard(
                game_id=game.id,
                slot_no=bunker_card.slot_no,
                title=bunker_card.title,
                body=bunker_card.body,
                is_opened=False,
                opened_round=None,
                opened_at=None,
            )
        )

    lobby.status = LobbyStatus.IN_GAME
    session.add(lobby)
    session.add(
        WebGameEvent(
            game_id=game.id,
            type="game_started",
            payload={"players_count": players_count, "seats_in_bunker": bunker_seats, "seed": seed},
        )
    )

    await session.flush()
    return game


async def open_bunker_card(
    session: AsyncSession, game_id: int, actor_player_id: int, slot_no: int
) -> OpenBunkerResult:
    game = await _get_game_locked(session, game_id)
    if game.status != GameStatus.ACTIVE or game.phase != GamePhase.BUNKER_CHOICE:
        raise BadState("Сейчас нельзя открывать карту бункера")

    players = await _get_players(session, game_id)
    actor = next((p for p in players if p.player_id == actor_player_id), None)
    if actor is None:
        raise Forbidden("Вы не участник этой партии")
    if actor.status != PlayerStatus.ALIVE:
        raise Forbidden("Изгнанные игроки не открывают карты бункера")
    if actor.seat_no != game.active_seat:
        raise Forbidden("Карту бункера открывает активный игрок")

    card = await session.scalar(
        select(WebBunkerCard)
        .where(WebBunkerCard.game_id == game_id, WebBunkerCard.slot_no == slot_no)
        .with_for_update()
    )
    if card is None:
        raise NotFound("Карта бункера не найдена")
    if card.is_opened:
        raise BadState("Эта карта бункера уже открыта")

    card.is_opened = True
    card.opened_round = game.round_no
    card.opened_at = datetime.now(tz=timezone.utc)
    session.add(card)

    game.phase = GamePhase.REVEAL_TURN
    game.turn_seat = game.active_seat
    session.add(game)
    session.add(
        WebGameEvent(
            game_id=game.id,
            type="bunker_opened",
            payload={
                "slot_no": slot_no,
                "title": card.title,
                "body": card.body,
                "round_no": game.round_no,
                "by_seat": actor.seat_no,
            },
        )
    )
    await session.flush()
    return OpenBunkerResult(opened=card, game=game, players=players)


async def reveal_card(
    session: AsyncSession, game_id: int, actor_player_id: int, category: Optional[str]
) -> RevealResult:
    game = await _get_game_locked(session, game_id)
    if game.status != GameStatus.ACTIVE or game.phase != GamePhase.REVEAL_TURN:
        raise BadState("Сейчас нельзя раскрывать карты")

    players = await _get_players(session, game_id)
    actor = next((p for p in players if p.player_id == actor_player_id), None)
    if actor is None:
        raise Forbidden("Вы не участник этой партии")
    if actor.status != PlayerStatus.ALIVE:
        raise Forbidden("Изгнанные игроки не раскрывают карты до финала")
    if actor.seat_no != game.turn_seat:
        raise Forbidden("Сейчас ход другого игрока")

    if game.round_no == 1:
        category = "profession"
    if category is None:
        raise BadState("Выберите карту")

    card = await session.scalar(
        select(WebPlayerCard)
        .where(
            WebPlayerCard.game_id == game_id,
            WebPlayerCard.seat_no == actor.seat_no,
            WebPlayerCard.category == category,
        )
        .with_for_update()
    )
    if card is None:
        raise NotFound("Карта не найдена")
    if card.is_revealed:
        raise BadState("Эта карта уже раскрыта")

    card.is_revealed = True
    card.revealed_round = game.round_no
    card.revealed_at = datetime.now(tz=timezone.utc)
    session.add(card)
    session.add(
        WebGameEvent(
            game_id=game.id,
            type="card_revealed",
            payload={
                "seat_no": actor.seat_no,
                "category": card.category,
                "title": card.title,
                "body": card.body,
                "round_no": game.round_no,
            },
        )
    )

    alive_seats = sorted(p.seat_no for p in players if p.status == PlayerStatus.ALIVE)
    next_seat = _next_alive_seat(alive_seats, actor.seat_no)

    circle_completed = False
    voting_started = False
    next_round_started = False

    if next_seat == game.active_seat:
        circle_completed = True
        vcount = votes_in_round(game.players_count, game.round_no)
        if vcount == 0:
            if game.round_no >= 5:
                game.status = GameStatus.FINISHED
                game.phase = GamePhase.FINISHED
                game.finished_at = datetime.now(tz=timezone.utc)
                session.add(
                    WebGameEvent(
                        game_id=game.id,
                        type="game_finished",
                        payload={"alive_seats": alive_seats},
                    )
                )
            else:
                game.round_no += 1
                game.active_seat = _next_alive_seat(alive_seats, game.active_seat)
                game.turn_seat = game.active_seat
                game.phase = GamePhase.BUNKER_CHOICE
                next_round_started = True
                session.add(
                    WebGameEvent(
                        game_id=game.id,
                        type="round_started",
                        payload={"round_no": game.round_no, "active_seat": game.active_seat},
                    )
                )
        else:
            game.phase = GamePhase.VOTING
            game.vote_no = 1
            game.vote_attempt = 1
            game.vote_candidate_seats = None
            voting_started = True
            session.add(
                WebGameEvent(
                    game_id=game.id,
                    type="voting_started",
                    payload={"round_no": game.round_no, "vote_no": game.vote_no},
                )
            )
    else:
        game.turn_seat = next_seat

    session.add(game)
    await session.flush()
    return RevealResult(
        revealed=card,
        game=game,
        players=players,
        circle_completed=circle_completed,
        voting_started=voting_started,
        next_round_started=next_round_started,
    )


async def voting_start_info(session: AsyncSession, game_id: int) -> VotingStart:
    game = await session.get(WebGame, game_id)
    if game is None:
        raise NotFound("Партия не найдена")
    if game.phase != GamePhase.VOTING:
        raise BadState("Голосование сейчас не активно")

    players = await _get_players(session, game_id)
    alive_seats = [p.seat_no for p in players if p.status == PlayerStatus.ALIVE]
    candidate_seats = game.vote_candidate_seats or alive_seats

    voter_seats = list(alive_seats)
    if game.last_exiled_seat is not None:
        voter_seats.append(game.last_exiled_seat)

    return VotingStart(
        game=game,
        players=players,
        voter_seats=sorted(set(voter_seats)),
        candidate_seats=sorted(candidate_seats),
    )


async def cast_vote(
    session: AsyncSession, game_id: int, actor_player_id: int, target_seat: int
) -> VoteCastResult:
    game = await _get_game_locked(session, game_id)
    if game.status != GameStatus.ACTIVE or game.phase != GamePhase.VOTING:
        raise BadState("Сейчас не идёт голосование")

    players = await _get_players(session, game_id)
    actor = next((p for p in players if p.player_id == actor_player_id), None)
    if actor is None:
        raise Forbidden("Вы не участник этой партии")

    alive_seats = [p.seat_no for p in players if p.status == PlayerStatus.ALIVE]
    candidate_seats = game.vote_candidate_seats or alive_seats

    voter_seats = list(alive_seats)
    if game.last_exiled_seat is not None:
        voter_seats.append(game.last_exiled_seat)
    voter_seats = sorted(set(voter_seats))

    if actor.seat_no not in voter_seats:
        raise Forbidden("Вы не можете голосовать сейчас")
    if target_seat not in candidate_seats:
        raise BadState("Нельзя голосовать за этого кандидата")
    if target_seat not in alive_seats:
        raise BadState("Этот игрок уже изгнан")

    existing_vote = await session.scalar(
        select(WebVote.id).where(
            WebVote.game_id == game.id,
            WebVote.round_no == game.round_no,
            WebVote.vote_no == game.vote_no,
            WebVote.attempt == game.vote_attempt,
            WebVote.voter_seat == actor.seat_no,
        )
    )
    if existing_vote is not None:
        raise BadState("Ваш голос уже принят")

    session.add(
        WebVote(
            game_id=game.id,
            round_no=game.round_no,
            vote_no=game.vote_no,
            attempt=game.vote_attempt,
            voter_seat=actor.seat_no,
            target_seat=target_seat,
        )
    )
    session.add(
        WebGameEvent(
            game_id=game.id,
            type="vote_cast",
            payload={
                "round_no": game.round_no,
                "vote_no": game.vote_no,
                "attempt": game.vote_attempt,
                "voter_seat": actor.seat_no,
                "target_seat": target_seat,
            },
        )
    )
    await session.flush()

    votes_count = await session.scalar(
        select(func.count(WebVote.id)).where(
            WebVote.game_id == game.id,
            WebVote.round_no == game.round_no,
            WebVote.vote_no == game.vote_no,
            WebVote.attempt == game.vote_attempt,
        )
    )
    all_votes_collected = int(votes_count or 0) == len(voter_seats)

    tie = False
    tie_candidate_seats: list[int] | None = None
    exiled_seat: int | None = None
    round_ended = False
    game_finished = False

    if all_votes_collected:
        result = await _finalize_vote(session, game, candidate_seats)
        tie = bool(result["tie"])
        tie_candidate_seats = cast(list[int] | None, result.get("tie_candidates"))
        exiled_seat = cast(int | None, result.get("exiled_seat"))
        round_ended = bool(result.get("round_ended", False))
        game_finished = bool(result.get("game_finished", False))

    await session.flush()
    return VoteCastResult(
        game=game,
        players=players,
        all_votes_collected=all_votes_collected,
        tie=tie,
        tie_candidate_seats=tie_candidate_seats,
        exiled_seat=exiled_seat,
        round_ended=round_ended,
        game_finished=game_finished,
    )


async def _finalize_vote(
    session: AsyncSession, game: WebGame, candidate_seats: list[int]
) -> dict[str, object]:
    rows = (
        await session.execute(
            select(WebVote.target_seat, func.count(WebVote.id))
            .where(
                WebVote.game_id == game.id,
                WebVote.round_no == game.round_no,
                WebVote.vote_no == game.vote_no,
                WebVote.attempt == game.vote_attempt,
            )
            .group_by(WebVote.target_seat)
        )
    ).all()

    counts = {int(r[0]): int(r[1]) for r in rows if int(r[0]) in candidate_seats}
    if not counts:
        raise BadState("Нет голосов для подсчёта")

    max_votes = max(counts.values())
    top = sorted(seat for seat, count in counts.items() if count == max_votes)

    if len(top) > 1:
        if game.vote_attempt == 1:
            game.vote_attempt = 2
            game.vote_candidate_seats = top
            session.add(game)
            session.add(
                WebGameEvent(
                    game_id=game.id,
                    type="vote_tie",
                    payload={"round_no": game.round_no, "vote_no": game.vote_no, "candidates": top},
                )
            )
            return {"tie": True, "tie_candidates": top}

        chosen = random.choice(top)
        await _exile_player(session, game, chosen)
        return await _after_exile(session, game)

    chosen = top[0]
    await _exile_player(session, game, chosen)
    return await _after_exile(session, game)


async def _exile_player(session: AsyncSession, game: WebGame, seat_no: int) -> None:
    player = await session.scalar(
        select(WebGamePlayer)
        .where(WebGamePlayer.game_id == game.id, WebGamePlayer.seat_no == seat_no)
        .with_for_update()
    )
    if player is None:
        raise NotFound("Игрок не найден")
    if player.status != PlayerStatus.ALIVE:
        raise BadState("Игрок уже изгнан")

    player.status = PlayerStatus.EXILED
    player.exiled_at = datetime.now(tz=timezone.utc)
    session.add(player)

    game.last_exiled_seat = seat_no
    session.add(game)
    session.add(
        WebGameEvent(
            game_id=game.id,
            type="player_exiled",
            payload={"seat_no": seat_no, "round_no": game.round_no, "vote_no": game.vote_no},
        )
    )


async def _after_exile(session: AsyncSession, game: WebGame) -> dict[str, object]:
    game.vote_candidate_seats = None
    game.vote_attempt = 1

    vcount = votes_in_round(game.players_count, game.round_no)
    if game.vote_no < vcount:
        game.vote_no += 1
        game.vote_attempt = 1
        game.vote_candidate_seats = None
        game.phase = GamePhase.VOTING
        session.add(game)
        session.add(
            WebGameEvent(
                game_id=game.id,
                type="voting_next",
                payload={"round_no": game.round_no, "vote_no": game.vote_no},
            )
        )
        return {
            "tie": False,
            "exiled_seat": game.last_exiled_seat,
            "round_ended": False,
            "game_finished": False,
        }

    players = await _get_players(session, game.id)
    alive_seats = sorted(p.seat_no for p in players if p.status == PlayerStatus.ALIVE)

    game.vote_no = 0
    game.vote_attempt = 0
    game.vote_candidate_seats = None

    if game.round_no >= 5:
        game.status = GameStatus.FINISHED
        game.phase = GamePhase.FINISHED
        game.finished_at = datetime.now(tz=timezone.utc)
        session.add(game)
        session.add(
            WebGameEvent(
                game_id=game.id, type="game_finished", payload={"alive_seats": alive_seats}
            )
        )
        return {
            "tie": False,
            "exiled_seat": game.last_exiled_seat,
            "round_ended": True,
            "game_finished": True,
        }

    game.round_no += 1
    game.active_seat = _next_alive_seat(alive_seats, game.active_seat)
    game.turn_seat = game.active_seat
    game.phase = GamePhase.BUNKER_CHOICE
    session.add(game)
    session.add(
        WebGameEvent(
            game_id=game.id,
            type="round_started",
            payload={"round_no": game.round_no, "active_seat": game.active_seat},
        )
    )
    return {
        "tie": False,
        "exiled_seat": game.last_exiled_seat,
        "round_ended": True,
        "game_finished": False,
    }


async def get_player_cards(
    session: AsyncSession, game_id: int, player_id: int
) -> list[WebPlayerCard]:
    seat_no = await session.scalar(
        select(WebGamePlayer.seat_no).where(
            WebGamePlayer.game_id == game_id,
            WebGamePlayer.player_id == player_id,
        )
    )
    if seat_no is None:
        raise Forbidden("Вы не участник этой партии")

    return list(
        (
            await session.execute(
                select(WebPlayerCard)
                .where(WebPlayerCard.game_id == game_id, WebPlayerCard.seat_no == seat_no)
                .order_by(WebPlayerCard.id.asc())
            )
        )
        .scalars()
        .all()
    )


async def get_bunker_cards(session: AsyncSession, game_id: int) -> list[WebBunkerCard]:
    return list(
        (
            await session.execute(
                select(WebBunkerCard)
                .where(WebBunkerCard.game_id == game_id)
                .order_by(WebBunkerCard.slot_no.asc())
            )
        )
        .scalars()
        .all()
    )


async def get_revealed_cards(session: AsyncSession, game_id: int) -> list[WebPlayerCard]:
    return list(
        (
            await session.execute(
                select(WebPlayerCard)
                .where(WebPlayerCard.game_id == game_id, WebPlayerCard.is_revealed.is_(True))
                .order_by(WebPlayerCard.seat_no.asc(), WebPlayerCard.id.asc())
            )
        )
        .scalars()
        .all()
    )


async def get_all_player_cards(session: AsyncSession, game_id: int) -> list[WebPlayerCard]:
    return list(
        (
            await session.execute(
                select(WebPlayerCard)
                .where(WebPlayerCard.game_id == game_id)
                .order_by(WebPlayerCard.seat_no.asc(), WebPlayerCard.id.asc())
            )
        )
        .scalars()
        .all()
    )


async def get_game_players_full(session: AsyncSession, game_id: int) -> list[PlayerInfo]:
    return await _get_players(session, game_id)


async def get_game_events(
    session: AsyncSession, game_id: int, limit: int = 50
) -> list[WebGameEvent]:
    return list(
        (
            await session.execute(
                select(WebGameEvent)
                .where(WebGameEvent.game_id == game_id)
                .order_by(WebGameEvent.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def get_game_by_lobby(session: AsyncSession, lobby_id: int) -> WebGame | None:
    return await session.scalar(
        select(WebGame).where(WebGame.lobby_id == lobby_id).order_by(WebGame.created_at.desc())
    )


async def get_player_active_game(session: AsyncSession, player_id: int) -> WebGame | None:
    game_id = await session.scalar(
        select(WebGamePlayer.game_id)
        .join(WebGame, WebGame.id == WebGamePlayer.game_id)
        .where(WebGamePlayer.player_id == player_id, WebGame.status == GameStatus.ACTIVE)
        .order_by(WebGame.created_at.desc())
        .limit(1)
    )
    if game_id is None:
        return None
    return await session.get(WebGame, game_id)


async def get_player_seat(session: AsyncSession, game_id: int, player_id: int) -> int | None:
    seat = await session.scalar(
        select(WebGamePlayer.seat_no).where(
            WebGamePlayer.game_id == game_id,
            WebGamePlayer.player_id == player_id,
        )
    )
    return int(seat) if seat is not None else None


async def finish_game(session: AsyncSession, game_id: int, actor_player_id: int) -> WebGame:
    game = await _get_game_locked(session, game_id)
    if game.status == GameStatus.FINISHED:
        return game
    if game.lobby_id is None:
        raise BadState("Партия не связана с лобби")
    lobby = await session.get(WebLobby, game.lobby_id)
    if lobby is None:
        raise NotFound("Лобби не найдено")
    if lobby.owner_player_id != actor_player_id:
        raise Forbidden("Завершить партию может только владелец")

    players = await _get_players(session, game_id)
    alive_seats = sorted(p.seat_no for p in players if p.status == PlayerStatus.ALIVE)
    game.status = GameStatus.FINISHED
    game.phase = GamePhase.FINISHED
    game.finished_at = datetime.now(tz=timezone.utc)
    session.add(game)
    session.add(
        WebGameEvent(
            game_id=game.id,
            type="game_finished",
            payload={"alive_seats": alive_seats, "manual": True},
        )
    )
    await session.flush()
    return game
