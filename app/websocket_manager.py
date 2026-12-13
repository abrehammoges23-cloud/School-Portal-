import logging
from typing import Dict, List, Optional, Tuple
from fastapi import WebSocket

logger = logging.getLogger("websocket_manager")


class ConnectionManager:
    def __init__(self):
        self.proctor_connections: List[WebSocket] = []
        self.student_connections: Dict[str, WebSocket] = {}
        self.session_exam_map: Dict[str, str] = {}
        self.live_class_rooms: Dict[str, List[Tuple[str, str, str, WebSocket]]] = {}

    async def connect_proctor(self, websocket: WebSocket):
        await websocket.accept()
        self.proctor_connections.append(websocket)

    def disconnect_proctor(self, websocket: WebSocket):
        if websocket in self.proctor_connections:
            self.proctor_connections.remove(websocket)

    async def connect_student(self, session_id: str, exam_id: str, websocket: WebSocket):
        await websocket.accept()
        self.student_connections[session_id] = websocket
        self.session_exam_map[session_id] = exam_id

    def disconnect_student(self, session_id: str, websocket: Optional[WebSocket] = None):
        if session_id in self.student_connections:
            del self.student_connections[session_id]
        if session_id in self.session_exam_map:
            del self.session_exam_map[session_id]

    async def broadcast_to_proctors(self, data: dict):
        dead_connections = []
        for connection in self.proctor_connections:
            try:
                await connection.send_json(data)
            except Exception:
                dead_connections.append(connection)
        for dc in dead_connections:
            self.disconnect_proctor(dc)

    async def broadcast_to_students(self, data: dict, exam_id: Optional[str] = None):
        dead_sessions = []
        for session_id, socket in list(self.student_connections.items()):
            target_exam = self.session_exam_map.get(session_id)
            if exam_id and exam_id != target_exam:
                continue
            try:
                await socket.send_json(data)
            except Exception:
                dead_sessions.append(session_id)
        for ds in dead_sessions:
            self.disconnect_student(ds)

    async def send_to_student(self, session_id: str, data: dict):
        socket = self.student_connections.get(session_id)
        if socket:
            try:
                await socket.send_json(data)
            except Exception:
                self.disconnect_student(session_id)

    async def connect_live_room(
        self,
        session_id: str,
        user_id: str,
        role: str,
        websocket: WebSocket,
        full_name: str = "",
    ):
        await websocket.accept()
        existing_peers = self.get_live_room_peers(session_id)
        room = self.live_class_rooms.setdefault(session_id, [])
        room.append((user_id, role, full_name or user_id, websocket))
        try:
            await websocket.send_json({
                "type": "room_peers",
                "peers": existing_peers,
            })
        except Exception:
            pass
        await self.broadcast_live_room(
            session_id,
            {
                "type": "peer_joined",
                "user_id": user_id,
                "role": role,
                "full_name": full_name or user_id,
            },
            exclude_ws=websocket,
        )

    def get_live_room_peers(self, session_id: str, exclude_ws: Optional[WebSocket] = None) -> List[dict]:
        room = list(self.live_class_rooms.get(session_id, []))
        peers = []
        seen = set()
        for uid, role, full_name, ws in room:
            if exclude_ws is not None and ws is exclude_ws:
                continue
            if uid in seen:
                continue
            seen.add(uid)
            peers.append({"user_id": uid, "role": role, "full_name": full_name})
        return peers

    def disconnect_live_room(self, session_id: str, websocket: WebSocket) -> Optional[str]:
        room = self.live_class_rooms.get(session_id)
        if not room:
            return None
        removed_uid = None
        remaining = []
        for item in room:
            if item[3] is websocket:
                removed_uid = item[0]
            else:
                remaining.append(item)
        if remaining:
            self.live_class_rooms[session_id] = remaining
        else:
            del self.live_class_rooms[session_id]
        return removed_uid

    async def broadcast_live_room(self, session_id: str, data: dict, exclude_ws: Optional[WebSocket] = None):
        room = list(self.live_class_rooms.get(session_id, []))
        dead = []
        for uid, role, full_name, ws in room:
            if exclude_ws is not None and ws is exclude_ws:
                continue
            try:
                await ws.send_json(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect_live_room(session_id, ws)

    async def send_to_live_user(self, session_id: str, target_user_id: str, data: dict):
        room = list(self.live_class_rooms.get(session_id, []))
        dead = []
        for uid, role, full_name, ws in room:
            if uid == target_user_id:
                try:
                    await ws.send_json(data)
                except Exception:
                    dead.append(ws)
        for ws in dead:
            self.disconnect_live_room(session_id, ws)


ws_manager = ConnectionManager()
