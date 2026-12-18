import asyncio

from fastapi import WebSocket

from app.schemas.chat import WebSocketEnvelope


class ConnectionManager:
    def __init__(self) -> None:
        self._rooms: dict[str, dict[int, set[WebSocket]]] = {}
        self._lock: asyncio.Lock = asyncio.Lock()

    async def connect(
        self, websocket: WebSocket, activity_id: str, user_id: int
    ) -> None:
        async with self._lock:
            if activity_id not in self._rooms:
                self._rooms[activity_id] = {}
            if user_id not in self._rooms[activity_id]:
                self._rooms[activity_id][user_id] = set()
            self._rooms[activity_id][user_id].add(websocket)

    async def disconnect(
        self, websocket: WebSocket, activity_id: str, user_id: int
    ) -> None:
        async with self._lock:
            self._remove_socket(websocket, activity_id, user_id)

    def _remove_socket(
        self, websocket: WebSocket, activity_id: str, user_id: int
    ) -> None:
        if activity_id not in self._rooms:
            return

        if user_id in self._rooms[activity_id]:
            self._rooms[activity_id][user_id].discard(websocket)
            if not self._rooms[activity_id][user_id]:
                del self._rooms[activity_id][user_id]

        if not self._rooms[activity_id]:
            del self._rooms[activity_id]

    async def broadcast_to_room(
        self, activity_id: str, envelope: WebSocketEnvelope
    ) -> None:
        async with self._lock:
            sockets_to_send = [
                (ws, user_id)
                for user_id, sockets in self._rooms.get(activity_id, {}).items()
                for ws in sockets
            ]

        if not sockets_to_send:
            return

        data = envelope.model_dump_json()
        dead: list[tuple[WebSocket, int]] = []
        for ws, user_id in sockets_to_send:
            try:
                await ws.send_text(data)
            except Exception:
                dead.append((ws, user_id))

        if dead:
            async with self._lock:
                for ws, user_id in dead:
                    self._remove_socket(ws, activity_id, user_id)

    async def get_room_connection_count(self, activity_id: str) -> int:
        async with self._lock:
            return sum(
                len(websockets)
                for websockets in self._rooms.get(activity_id, {}).values()
            )

    async def get_room_user_count(self, activity_id: str) -> int:
        async with self._lock:
            return len(self._rooms.get(activity_id, {}))

    async def has_user_connections(self, activity_id: str, user_id: int) -> bool:
        async with self._lock:
            return user_id in self._rooms.get(activity_id, {})

    async def disconnect_user(
        self,
        activity_id: str,
        user_id: int,
        code: int = 4003,
        reason: str = "Kicked from activity",
    ) -> None:
        async with self._lock:
            sockets_to_close = list(
                self._rooms.get(activity_id, {}).get(user_id, set())
            )
            for ws in sockets_to_close:
                self._remove_socket(ws, activity_id, user_id)

        for ws in sockets_to_close:
            try:
                await ws.close(code=code, reason=reason)
            except Exception:
                pass

    async def disconnect_user_globally(
        self,
        user_id: int,
        code: int = 4001,
        reason: str = "Account banned",
    ) -> None:
        async with self._lock:
            user_rooms_sockets = [
                (activity_id, ws)
                for activity_id, users_dict in self._rooms.items()
                for ws in users_dict.get(user_id, set())
            ]
            for activity_id, ws in user_rooms_sockets:
                self._remove_socket(ws, activity_id, user_id)

        for _, ws in user_rooms_sockets:
            try:
                await ws.close(code=code, reason=reason)
            except Exception:
                pass


connection_manager = ConnectionManager()
