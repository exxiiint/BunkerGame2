import pytest
from sqlalchemy import func, select

from app.db.base import session_scope
from app.db.models import GamePhase, PlayerStatus, WebPlayerCard
from app.services import web_game_service
from app.services.vote_rules import seats_in_bunker


@pytest.mark.asyncio
@pytest.mark.integration
async def test_web_lobby_game_cards_and_voting_flow() -> None:
    async with session_scope() as session:
        players = [
            await web_game_service.create_player(session, name)
            for name in ("Анна", "Борис", "Вера", "Глеб")
        ]

        lobby = await web_game_service.create_lobby(session, players[0].id)
        assert lobby.owner_player_id == players[0].id

        for player in players[1:]:
            await web_game_service.add_member(session, lobby.id, player.id)

        view = await web_game_service.lobby_view(session, lobby.id)
        assert view.code == lobby.code
        assert [member.display_name for member in view.members] == [
            "Анна",
            "Борис",
            "Вера",
            "Глеб",
        ]

        for player in players:
            assert await web_game_service.toggle_ready(session, lobby.id, player.id) is True

        game = await web_game_service.start_game(session, lobby.id, players[0].id)
        assert game.players_count == 4
        assert game.seats_in_bunker == seats_in_bunker(4)
        assert game.phase == GamePhase.BUNKER_CHOICE

        game_players = await web_game_service.get_game_players_full(session, game.id)
        assert len(game_players) == 4
        assert all(player.status == PlayerStatus.ALIVE for player in game_players)

        own_cards = await web_game_service.get_player_cards(session, game.id, players[0].id)
        bunker_cards = await web_game_service.get_bunker_cards(session, game.id)
        assert len(own_cards) == 5
        assert len(bunker_cards) == 5

        all_cards = await web_game_service.get_all_player_cards(session, game.id)
        assert len(all_cards) == 20
        assert {card.category for card in all_cards} == {
            "profession",
            "health",
            "hobby",
            "trait",
            "inventory",
        }

    async with session_scope() as session:
        await web_game_service.open_bunker_card(session, game.id, players[0].id, slot_no=1)
        for player in players:
            await web_game_service.reveal_card(session, game.id, player.id, category=None)
        g = await session.get(web_game_service.WebGame, game.id)
        assert g is not None
        assert g.round_no == 2
        assert g.phase == GamePhase.BUNKER_CHOICE

    async with session_scope() as session:
        await web_game_service.open_bunker_card(session, game.id, players[1].id, slot_no=2)
        for player in (players[1], players[2], players[3], players[0]):
            await web_game_service.reveal_card(session, game.id, player.id, category="health")
        g = await session.get(web_game_service.WebGame, game.id)
        assert g is not None
        assert g.round_no == 3
        assert g.phase == GamePhase.BUNKER_CHOICE

    async with session_scope() as session:
        await web_game_service.open_bunker_card(session, game.id, players[2].id, slot_no=3)
        for player in (players[2], players[3], players[0], players[1]):
            await web_game_service.reveal_card(session, game.id, player.id, category="hobby")
        g = await session.get(web_game_service.WebGame, game.id)
        assert g is not None
        assert g.round_no == 4
        assert g.phase == GamePhase.BUNKER_CHOICE

    async with session_scope() as session:
        await web_game_service.open_bunker_card(session, game.id, players[3].id, slot_no=4)
        for player in (players[3], players[0], players[1], players[2]):
            await web_game_service.reveal_card(session, game.id, player.id, category="trait")

        g = await session.get(web_game_service.WebGame, game.id)
        assert g is not None
        assert g.phase == GamePhase.VOTING

        await web_game_service.cast_vote(session, game.id, players[0].id, target_seat=1)
        await web_game_service.cast_vote(session, game.id, players[1].id, target_seat=1)
        await web_game_service.cast_vote(session, game.id, players[2].id, target_seat=1)
        result = await web_game_service.cast_vote(session, game.id, players[3].id, target_seat=2)

        assert result.all_votes_collected is True
        assert result.exiled_seat == 1

        cards_count = await session.scalar(
            select(func.count(WebPlayerCard.id)).where(WebPlayerCard.game_id == game.id)
        )
        assert cards_count == 20
