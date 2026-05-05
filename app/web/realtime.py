from __future__ import annotations

from collections import defaultdict
from typing import Any, Hashable

from fastapi import WebSocket


class ConnectionManager:
    def __init__(self) -> None:
        self._connections: dict[Hashable, set[WebSocket]] = defaultdict(set)

    async def connect(self, key: Hashable, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections[key].add(websocket)

    def disconnect(self, key: Hashable, websocket: WebSocket) -> None:
        connections = self._connections.get(key)
        if not connections:
            return
        connections.discard(websocket)
        if not connections:
            self._connections.pop(key, None)

    async def broadcast(self, key: Hashable, payload: dict[str, Any]) -> None:
        connections = list(self._connections.get(key, set()))
        stale: list[WebSocket] = []
        for websocket in connections:
            try:
                await websocket.send_json(payload)
            except RuntimeError:
                stale.append(websocket)

        for websocket in stale:
            self.disconnect(key, websocket)


game_connections = ConnectionManager()
lobby_connections = ConnectionManager()
