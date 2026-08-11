"""Checkpoint 관리 (이 프로그램의 가장 중요한 부분).

Start Point 와 Checkpoint 는 반드시 구분한다.
    Start Point : 최초에 "어디서부터 수집을 시작할지" 사용자가 정한 기준 (거의 안 바뀜)
    Checkpoint  : "지금까지 어디까지 처리했는지" 프로그램이 기억하는 위치 (매 수집마다 갱신)

Checkpoint 는 SQLite 를 정본으로 하고, 사람이 눈으로 확인할 수 있도록
data/checkpoints.json 에도 함께 기록한다.

안전 규칙
    - 메시지를 화면에서 읽은 즉시 갱신하지 않는다.
    - 원문이 DB 에 정상 저장(commit)된 사실을 확인한 뒤에만 갱신한다.
    - 번역 성공/실패는 Checkpoint 갱신 조건이 아니다.
      (원문만 저장되면 다음 실행에서 NAVER WORKS 를 다시 읽을 필요가 없다)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from data.database import Database
from data.models import ChatRoom, Checkpoint, Message, RawMessage, now_iso
from utils.logger import get_logger
from utils.paths import ensure_parent

logger = get_logger(__name__)


class CheckpointManager:
    """채팅방별 Checkpoint 조회/갱신."""

    def __init__(self, db: Database, json_path: str | Path = "data/checkpoints.json") -> None:
        self.db = db
        self.json_path = ensure_parent(json_path)

    # -- 조회 -------------------------------------------------------------
    def get(self, chat_room_id: int) -> Checkpoint | None:
        return self.db.get_checkpoint(chat_room_id)

    def describe(self, chat_room_id: int) -> str:
        cp = self.get(chat_room_id)
        if not cp or not cp.is_set():
            return "(없음 - 최초 수집)"
        return f"{cp.last_datetime} / {cp.last_sender}"

    # -- 갱신 -------------------------------------------------------------
    def update_from_message(self, room: ChatRoom, message: Message) -> Checkpoint | None:
        """DB 에 저장된 메시지를 기준으로 Checkpoint 를 갱신한다.

        저장이 실제로 완료되었는지 다시 한 번 확인한 뒤 갱신한다.
        """
        if room.id is None:
            return None
        if not self.db.hash_exists(message.message_hash):
            logger.error(
                "Checkpoint 갱신 취소: 마지막 메시지가 DB 에 없습니다 (%s)", message.message_hash[:12]
            )
            return None

        cp = Checkpoint(
            chat_room_id=room.id,
            chat_room_name=room.name,
            last_message_id=message.message_id,
            last_message_hash=message.message_hash,
            last_datetime=message.datetime,
            last_sender=message.sender,
            last_text=message.original_text,
            last_processed_at=now_iso(),
        )
        self.db.save_checkpoint(cp)
        self.sync_json()
        logger.info(
            "Checkpoint 업데이트 완료 | room=%s last=%s", room.name, cp.last_datetime
        )
        return cp

    def update_from_raw(self, room: ChatRoom, raw: RawMessage) -> Checkpoint | None:
        """화면에서 읽은 메시지를 기준점으로 지정한다(수동 지정용).

        DB 저장 여부와 무관하게 '여기까지 처리한 것으로 간주'하는 사용자 조작이므로
        별도 경로로 둔다.
        """
        if room.id is None:
            return None
        cp = Checkpoint(
            chat_room_id=room.id,
            chat_room_name=room.name,
            last_message_id=raw.message_id,
            last_message_hash=raw.hash,
            last_datetime=raw.datetime_str,
            last_sender=raw.sender,
            last_text=raw.text,
            last_processed_at=now_iso(),
        )
        self.db.save_checkpoint(cp)
        self.sync_json()
        logger.warning("Checkpoint 를 수동으로 지정했습니다 | room=%s at=%s", room.name, cp.last_datetime)
        return cp

    def set_manual_datetime(self, room: ChatRoom, dt_text: str) -> Checkpoint | None:
        """특정 날짜/시간을 마지막 처리 지점으로 지정한다.

        hash 를 모르므로 시간 기준으로만 동작한다(수집 시 datetime 비교로 필터링됨).
        """
        if room.id is None:
            return None
        cp = Checkpoint(
            chat_room_id=room.id,
            chat_room_name=room.name,
            last_message_id="",
            last_message_hash="",
            last_datetime=dt_text,
            last_sender="",
            last_text="",
            last_processed_at=now_iso(),
        )
        self.db.save_checkpoint(cp)
        self.sync_json()
        logger.warning("Checkpoint 시간 수동 설정 | room=%s at=%s", room.name, dt_text)
        return cp

    def reset(self, room: ChatRoom) -> None:
        if room.id is None:
            return
        self.db.delete_checkpoint(room.id)
        self.sync_json()
        logger.warning("Checkpoint 를 초기화했습니다 | room=%s", room.name)

    def rebuild_from_db(self, room: ChatRoom) -> Checkpoint | None:
        """DB 에 저장된 가장 마지막 메시지로 Checkpoint 를 복구한다.

        checkpoints.json 이 유실되었거나 사용자가 초기화한 뒤 다시 맞출 때 사용한다.
        """
        if room.id is None:
            return None
        recent = self.db.recent_messages(limit=1, chat_room_id=room.id)
        if not recent:
            return None
        return self.update_from_message(room, recent[-1])

    # -- JSON 미러 --------------------------------------------------------
    def sync_json(self) -> Path:
        """SQLite 의 Checkpoint 전체를 data/checkpoints.json 으로 내보낸다."""
        payload: dict[str, Any] = {
            "updated_at": now_iso(),
            "description": "채팅방별 마지막 처리 지점. 정본은 data/messages.db 이며 이 파일은 확인용 사본입니다.",
            "checkpoints": [cp.to_dict() for cp in self.db.all_checkpoints()],
        }
        try:
            tmp = self.json_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.json_path)
        except OSError as exc:
            logger.warning("checkpoints.json 기록 실패(동작에는 영향 없음): %s", exc)
        return self.json_path

    def load_json(self) -> dict[str, Any]:
        if not self.json_path.exists():
            return {}
        try:
            return json.loads(self.json_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("checkpoints.json 을 읽지 못했습니다: %s", exc)
            return {}
