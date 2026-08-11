"""채팅방 등록/관리.

사용자가 원하는 채팅방(ENIG, V2E, V2B, 품질, 설비, 개발, 생산관리 ...)을 등록하고,
등록된 채팅방을 순차적으로 자동 확인할 수 있게 한다.
"""

from __future__ import annotations

from datetime import date as date_cls
from datetime import datetime
from typing import Any

from data.database import Database
from data.models import (
    START_MODE_ALL,
    START_MODE_CURRENT_VIEW,
    START_MODE_DATE,
    START_MODE_DATETIME,
    START_MODE_TODAY,
    ChatRoom,
)
from naverworks.connector import NaverWorksConnector
from naverworks.message_reader import DummyMessageReader
from naverworks.navigator import ChatNavigator
from utils.config import Settings, load_settings
from utils.logger import get_logger

logger = get_logger(__name__)

START_MODE_LABELS: dict[str, str] = {
    START_MODE_CURRENT_VIEW: "현재 화면부터",
    START_MODE_TODAY: "오늘부터",
    START_MODE_DATE: "특정 날짜부터",
    START_MODE_DATETIME: "특정 날짜/시간부터",
    START_MODE_ALL: "전체 (권장하지 않음)",
}


class ChatRoomManager:
    """등록된 채팅방 CRUD + NAVER WORKS 화면에서 방 이름 가져오기."""

    def __init__(
        self,
        db: Database,
        settings: Settings | None = None,
        connector: NaverWorksConnector | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or load_settings()
        self.connector = connector or NaverWorksConnector(self.settings)
        self.navigator = ChatNavigator(self.settings)

    # ------------------------------------------------------------------
    def register(
        self,
        name: str,
        room_key: str = "",
        department: str = "",
        process: str = "",
        main_members: str = "",
        language: str = "auto",
        enabled: bool = True,
        start_mode: str = START_MODE_TODAY,
        start_datetime: str = "",
        max_scroll: int = 0,
    ) -> ChatRoom:
        """채팅방을 등록(또는 갱신)한다."""
        name = name.strip()
        if not name:
            raise ValueError("채팅방 이름은 비워 둘 수 없습니다.")

        room = ChatRoom(
            room_key=(room_key or name).strip(),
            name=name,
            department=department.strip(),
            process=process.strip(),
            main_members=main_members.strip(),
            language=language or "auto",
            enabled=enabled,
            start_mode=start_mode,
            start_datetime=normalize_start_datetime(start_mode, start_datetime),
            max_scroll=max_scroll,
        )
        return self.db.upsert_chat_room(room)

    def update(self, room: ChatRoom) -> ChatRoom:
        room.start_datetime = normalize_start_datetime(room.start_mode, room.start_datetime)
        return self.db.upsert_chat_room(room)

    def unregister(self, chat_room_id: int) -> None:
        """등록만 해제한다. 수집된 메시지 원문은 절대 삭제하지 않는다."""
        self.db.delete_chat_room(chat_room_id)

    def list_rooms(self, enabled_only: bool = False) -> list[ChatRoom]:
        return self.db.list_chat_rooms(enabled_only=enabled_only)

    def get(self, chat_room_id: int) -> ChatRoom | None:
        return self.db.get_chat_room(chat_room_id)

    def set_enabled(self, chat_room_id: int, enabled: bool) -> None:
        room = self.db.get_chat_room(chat_room_id)
        if room is None:
            return
        room.enabled = enabled
        self.db.upsert_chat_room(room)

    # ------------------------------------------------------------------
    def discover_room_names(self) -> list[str]:
        """NAVER WORKS 화면(또는 샘플 데이터)에서 채팅방 이름 목록을 가져온다."""
        if bool(self.settings.get("app.dummy_mode", False)):
            reader = DummyMessageReader(self.settings)
            return reader.available_rooms

        status = self.connector.check()
        if not status.is_ready:
            logger.warning("채팅방 목록을 읽을 수 없습니다: %s", status.display_text)
            return []
        try:
            window = self.connector.ensure_window(activate=True)
        except RuntimeError as exc:
            logger.warning("%s", exc)
            return []
        return self.navigator.list_room_names(window)

    # ------------------------------------------------------------------
    def summary_rows(self) -> list[dict[str, Any]]:
        """GUI 표에 그대로 넣을 수 있는 요약 정보."""
        rows: list[dict[str, Any]] = []
        for room in self.list_rooms():
            stats = self.db.room_stats(room.id) if room.id else {}
            checkpoint = self.db.get_checkpoint(room.id) if room.id else None
            rows.append(
                {
                    "id": room.id,
                    "room_key": room.room_key,
                    "name": room.name,
                    "department": room.department,
                    "process": room.process,
                    "enabled": room.enabled,
                    "start_mode": START_MODE_LABELS.get(room.start_mode, room.start_mode),
                    "start_datetime": room.start_datetime,
                    "last_checked_at": room.last_checked_at or "-",
                    "checkpoint": checkpoint.last_datetime if checkpoint else "",
                    "total": stats.get("total", 0),
                    "pending": stats.get("pending", 0),
                    "failed": stats.get("failed", 0),
                }
            )
        return rows


def normalize_start_datetime(start_mode: str, value: str) -> str:
    """시작 위치 문자열을 'YYYY-MM-DD HH:MM:SS' 형태로 정리한다."""
    value = (value or "").strip()
    if start_mode == START_MODE_TODAY:
        return datetime.combine(date_cls.today(), datetime.min.time()).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    if start_mode not in (START_MODE_DATE, START_MODE_DATETIME):
        return ""
    if not value:
        return ""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(value, fmt)
            if fmt == "%Y-%m-%d" and start_mode == START_MODE_DATE:
                parsed = datetime.combine(parsed.date(), datetime.min.time())
            return parsed.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    logger.warning("시작 위치 형식을 인식하지 못했습니다: %s", value)
    return value
