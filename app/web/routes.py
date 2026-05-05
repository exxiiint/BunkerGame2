from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy import select

from app.db.base import session_scope
from app.db.models import GamePhase, GameStatus, WebGame, WebLobby, WebVote
from app.services import web_game_service
from app.web.realtime import game_connections, lobby_connections
from app.web.schemas import (
    CATEGORY_VIEWS,
    category_view,
    event_details,
    event_label,
    game_status_label,
    lobby_status_label,
    phase_label,
    player_status_label,
)

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.globals.update(
    CATEGORY_VIEWS=CATEGORY_VIEWS,
    category_view=category_view,
    event_details=event_details,
    event_label=event_label,
    game_status_label=game_status_label,
    lobby_status_label=lobby_status_label,
    phase_label=phase_label,
    player_status_label=player_status_label,
)

COOKIE_NAME = "web_player_id"
FLASH_COOKIE_NAME = "web_flash"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30
serializer = URLSafeSerializer(
    os.getenv("WEB_SESSION_SECRET", "dev-bunker-web-session"),
    salt="bunker-web-player",
)
flash_serializer = URLSafeSerializer(
    os.getenv("WEB_SESSION_SECRET", "dev-bunker-web-session"),
    salt="bunker-web-flash",
)


def _read_player_id(request: Request) -> int | None:
    signed_value = request.cookies.get(COOKIE_NAME)
    if not signed_value:
        return None
    try:
        value = serializer.loads(signed_value)
    except BadSignature:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _set_player_cookie(response: RedirectResponse, player_id: int) -> None:
    response.set_cookie(
        COOKIE_NAME,
        serializer.dumps(str(player_id)),
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
    )


def _set_flash(response: RedirectResponse, message: str = "", error: str = "") -> None:
    if not message and not error:
        return
    response.set_cookie(
        FLASH_COOKIE_NAME,
        flash_serializer.dumps({"message": message, "error": error}),
        max_age=20,
        httponly=True,
        samesite="lax",
    )


def _read_flash(request: Request) -> dict[str, str]:
    signed_value = request.cookies.get(FLASH_COOKIE_NAME)
    if not signed_value:
        return {"message": "", "error": ""}
    try:
        value = flash_serializer.loads(signed_value)
    except BadSignature:
        return {"message": "", "error": ""}
    if not isinstance(value, dict):
        return {"message": "", "error": ""}
    return {
        "message": str(value.get("message") or ""),
        "error": str(value.get("error") or ""),
    }


def _template_response(
    request: Request,
    template_name: str,
    context: dict,
    status_code: int = 200,
):
    flash = _read_flash(request)
    context = dict(context)
    context.setdefault("message", flash["message"])
    context.setdefault("error", flash["error"])
    response = templates.TemplateResponse(template_name, context, status_code=status_code)
    if request.cookies.get(FLASH_COOKIE_NAME):
        response.delete_cookie(FLASH_COOKIE_NAME)
    return response


def _redirect(path: str, message: str = "", error: str = "") -> RedirectResponse:
    response = RedirectResponse(url=path, status_code=303)
    _set_flash(response, message=message, error=error)
    return response


def _lobby_redirect(code: str, message: str = "", error: str = "") -> RedirectResponse:
    return _redirect(f"/web/lobby/{code}", message=message, error=error)


def _game_redirect(game_id: int, message: str = "", error: str = "") -> RedirectResponse:
    return _redirect(f"/web/game/{game_id}", message=message, error=error)


async def _require_player_id(request: Request) -> int:
    player_id = _read_player_id(request)
    if player_id is None:
        raise web_game_service.Forbidden("Сначала создайте или войдите в web-лобби")
    return player_id


async def _broadcast_game_changed(game_id: int) -> None:
    await game_connections.broadcast(game_id, {"type": "game_changed", "game_id": game_id})


async def _broadcast_lobby_changed(code: str) -> None:
    await lobby_connections.broadcast(code, {"type": "lobby_changed", "code": code})


@router.get("/")
async def index(request: Request):
    return _template_response(request, "index.html", {"request": request})


@router.get("/rules")
@router.get("/web/rules")
async def rules(request: Request):
    return _template_response(request, "rules.html", {"request": request})


@router.get("/web/lobby/create")
async def create_lobby_form(request: Request):
    return _template_response(
        request,
        "join.html",
        {"request": request, "mode": "create", "title": "Создать игру"},
    )


@router.post("/web/lobby/create")
async def create_lobby(request: Request, display_name: str = Form(...)):
    async with session_scope() as session:
        try:
            player = await web_game_service.create_player(session, display_name)
            lobby = await web_game_service.create_lobby(session, player.id)
        except web_game_service.WebGameError as exc:
            return _template_response(
                request,
                "join.html",
                {
                    "request": request,
                    "mode": "create",
                    "title": "Создать игру",
                    "error": str(exc),
                    "display_name": display_name,
                },
                status_code=400,
            )

    response = _lobby_redirect(lobby.code, message="Лобби создано")
    _set_player_cookie(response, player.id)
    return response


@router.get("/web/lobby/join")
async def join_lobby_form(request: Request):
    return _template_response(
        request,
        "join.html",
        {"request": request, "mode": "join", "title": "Присоединиться по коду"},
    )


@router.post("/web/lobby/join")
async def join_lobby(
    request: Request,
    display_name: str = Form(...),
    code: str = Form(...),
):
    async with session_scope() as session:
        try:
            player = await web_game_service.create_player(session, display_name)
            lobby = await web_game_service.join_lobby_by_code(session, code.strip(), player.id)
        except web_game_service.WebGameError as exc:
            return _template_response(
                request,
                "join.html",
                {
                    "request": request,
                    "mode": "join",
                    "title": "Присоединиться по коду",
                    "error": str(exc),
                    "display_name": display_name,
                    "code": code,
                },
                status_code=400,
            )

    response = _lobby_redirect(lobby.code, message="Вы вошли в лобби")
    _set_player_cookie(response, player.id)
    await _broadcast_lobby_changed(lobby.code)
    return response


@router.get("/web/lobby/{code}")
async def lobby_page(
    request: Request,
    code: str,
):
    current_player_id = _read_player_id(request)
    async with session_scope() as session:
        lobby = await web_game_service.get_lobby_by_code(session, code)
        if lobby is None:
            raise HTTPException(status_code=404, detail="Лобби не найдено")
        view = await web_game_service.lobby_view(session, lobby.id)

    member = next((m for m in view.members if m.player_id == current_player_id), None)
    return _template_response(
        request,
        "lobby.html",
        {
            "request": request,
            "view": view,
            "current_player_id": current_player_id,
            "current_member": member,
            "is_owner": view.owner_player_id == current_player_id,
            "can_start": len(view.members) >= web_game_service.MIN_PLAYERS
            and all(m.is_ready for m in view.members)
            and view.status.value == "open",
            "min_players": web_game_service.MIN_PLAYERS,
            "max_players": web_game_service.MAX_PLAYERS,
        },
    )


@router.post("/web/lobby/{code}/ready")
async def lobby_ready(request: Request, code: str):
    try:
        player_id = await _require_player_id(request)
        async with session_scope() as session:
            lobby = await web_game_service.get_lobby_by_code(session, code)
            if lobby is None:
                raise web_game_service.NotFound("Лобби не найдено")
            await web_game_service.toggle_ready(session, lobby.id, player_id)
    except web_game_service.WebGameError as exc:
        return _lobby_redirect(code, error=str(exc))
    await _broadcast_lobby_changed(code)
    return _lobby_redirect(code)


@router.post("/web/lobby/{code}/start")
async def lobby_start(request: Request, code: str):
    try:
        player_id = await _require_player_id(request)
        async with session_scope() as session:
            lobby = await web_game_service.get_lobby_by_code(session, code)
            if lobby is None:
                raise web_game_service.NotFound("Лобби не найдено")
            game = await web_game_service.start_game(session, lobby.id, player_id)
    except web_game_service.WebGameError as exc:
        return _lobby_redirect(code, error=str(exc))
    await _broadcast_lobby_changed(code)
    return _game_redirect(game.id, message="Игра началась")


@router.get("/web/game/{game_id}")
async def game_page(
    request: Request,
    game_id: int,
):
    current_player_id = _read_player_id(request)
    async with session_scope() as session:
        game = await session.get(WebGame, game_id)
        if game is None:
            raise HTTPException(status_code=404, detail="Партия не найдена")

        lobby = await session.get(WebLobby, game.lobby_id) if game.lobby_id else None
        players = await web_game_service.get_game_players_full(session, game_id)
        bunker_cards = await web_game_service.get_bunker_cards(session, game_id)
        current_seat = (
            await web_game_service.get_player_seat(session, game_id, current_player_id)
            if current_player_id is not None
            else None
        )
        own_cards = (
            await web_game_service.get_player_cards(session, game_id, current_player_id)
            if current_player_id is not None and current_seat is not None
            else []
        )
        public_cards = (
            await web_game_service.get_all_player_cards(session, game_id)
            if game.status == GameStatus.FINISHED
            else await web_game_service.get_revealed_cards(session, game_id)
        )
        events = await web_game_service.get_game_events(session, game_id, limit=30)
        votes_info = None
        has_voted = False
        if game.phase == GamePhase.VOTING:
            votes_info = await web_game_service.voting_start_info(session, game_id)
            if current_seat is not None:
                existing_vote = await session.scalar(
                    select(WebVote.id).where(
                        WebVote.game_id == game.id,
                        WebVote.round_no == game.round_no,
                        WebVote.vote_no == game.vote_no,
                        WebVote.attempt == game.vote_attempt,
                        WebVote.voter_seat == current_seat,
                    )
                )
                has_voted = existing_vote is not None

    public_cards_by_seat = defaultdict(list)
    for card in public_cards:
        public_cards_by_seat[card.seat_no].append(card)

    player_by_seat = {player.seat_no: player for player in players}
    current_player = (
        next((player for player in players if player.player_id == current_player_id), None)
        if current_player_id is not None
        else None
    )
    latest_event = events[0] if events else None
    latest_exile_event = next((event for event in events if event.type == "player_exiled"), None)
    latest_event_id = events[0].id if events else 0

    return _template_response(
        request,
        "game.html",
        {
            "request": request,
            "game": game,
            "lobby": lobby,
            "players": players,
            "player_by_seat": player_by_seat,
            "bunker_cards": bunker_cards,
            "own_cards": own_cards,
            "public_cards_by_seat": public_cards_by_seat,
            "events": events,
            "current_player_id": current_player_id,
            "current_player": current_player,
            "current_seat": current_seat,
            "votes_info": votes_info,
            "has_voted": has_voted,
            "is_owner": bool(lobby and lobby.owner_player_id == current_player_id),
            "latest_event": latest_event,
            "latest_exile_event": latest_exile_event,
            "latest_event_id": latest_event_id,
        },
    )


@router.post("/web/game/{game_id}/open-bunker")
async def open_bunker(request: Request, game_id: int, slot_no: int = Form(...)):
    try:
        player_id = await _require_player_id(request)
        async with session_scope() as session:
            await web_game_service.open_bunker_card(session, game_id, player_id, slot_no)
    except web_game_service.WebGameError as exc:
        return _game_redirect(game_id, error=str(exc))
    await _broadcast_game_changed(game_id)
    return _game_redirect(game_id, message="Карта бункера открыта")


@router.post("/web/game/{game_id}/reveal")
async def reveal_card(request: Request, game_id: int, category: str = Form(...)):
    try:
        player_id = await _require_player_id(request)
        async with session_scope() as session:
            await web_game_service.reveal_card(session, game_id, player_id, category)
    except web_game_service.WebGameError as exc:
        return _game_redirect(game_id, error=str(exc))
    await _broadcast_game_changed(game_id)
    return _game_redirect(game_id, message="Карта раскрыта")


@router.post("/web/game/{game_id}/vote")
async def cast_vote(request: Request, game_id: int, target_seat: int = Form(...)):
    try:
        player_id = await _require_player_id(request)
        async with session_scope() as session:
            result = await web_game_service.cast_vote(session, game_id, player_id, target_seat)
    except web_game_service.WebGameError as exc:
        return _game_redirect(game_id, error=str(exc))

    await _broadcast_game_changed(game_id)
    if result.game_finished:
        return _game_redirect(game_id, message="Финальное голосование завершено")
    if result.tie:
        return _game_redirect(game_id, message="Ничья. Нужно переголосование")
    if result.exiled_seat is not None:
        return _game_redirect(game_id, message=f"Изгнан игрок #{result.exiled_seat}")
    return _game_redirect(game_id, message="Голос принят")


@router.post("/web/game/{game_id}/finish")
async def finish_game(request: Request, game_id: int, confirm_text: str = Form("")):
    if confirm_text.strip().upper() != "ЗАВЕРШИТЬ":
        return _game_redirect(game_id, error="Для завершения партии нужно явное подтверждение")
    try:
        player_id = await _require_player_id(request)
        async with session_scope() as session:
            await web_game_service.finish_game(session, game_id, player_id)
    except web_game_service.WebGameError as exc:
        return _game_redirect(game_id, error=str(exc))
    await _broadcast_game_changed(game_id)
    return _game_redirect(game_id, message="Партия завершена")


@router.get("/web/game/{game_id}/state")
async def game_state(game_id: int):
    async with session_scope() as session:
        game = await session.get(WebGame, game_id)
        if game is None:
            raise HTTPException(status_code=404, detail="Партия не найдена")
        events = await web_game_service.get_game_events(session, game_id, limit=1)
    latest_event_id = events[0].id if events else 0
    return JSONResponse(
        {
            "game_id": game.id,
            "round_no": game.round_no,
            "phase": game.phase.value,
            "status": game.status.value,
            "latest_event_id": latest_event_id,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.websocket("/web/lobby/{code}/ws")
async def lobby_websocket(websocket: WebSocket, code: str):
    await lobby_connections.connect(code, websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        lobby_connections.disconnect(code, websocket)


@router.websocket("/web/game/{game_id}/ws")
async def game_websocket(websocket: WebSocket, game_id: int):
    await game_connections.connect(game_id, websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        game_connections.disconnect(game_id, websocket)
