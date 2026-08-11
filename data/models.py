"""도메인 모델 (dataclass).

RawMessage : NAVER WORKS 화면에서 방금 읽어온 원본 (아직 DB 미저장)
Message    : DB 에 저장된 메시지 1건
ChatRoom   : 등록된 채팅방
Checkpoint : 채팅방별 마지막 처리 지점
Task       : 미완료 업무
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date as date_cls
from datetime import datetime
from typing import Any, Mapping

from utils.hashing import message_hash, normalize_text

# ---------------------------------------------------------------------------
# 상태 상수
# ---------------------------------------------------------------------------

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

ALL_STATUSES = (
    STATUS_PENDING,
    STATUS_PROCESSING,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_SKIPPED,
)

IMPORTANCE_LEVELS = ("Low", "Normal", "High", "Critical")

CATEGORIES = (
    "일반대화", "업무지시", "생산", "품질", "설비", "약품", "ENIG", "도금",
    "세정", "불량", "평가", "요청", "보고", "납기", "긴급사항",
)

TASK_STATUSES = ("Open", "In Progress", "Done")

# 최초 번역 시작 위치 모드
START_MODE_CURRENT_VIEW = "current_view"      # 현재 화면부터
START_MODE_TODAY = "today"                    # 오늘부터
START_MODE_DATE = "date"                      # 특정 날짜부터
START_MODE_DATETIME = "datetime"              # 특정 날짜/시간부터
START_MODE_ALL = "all"                        # 수집 가능한 전체 (권장하지 않음)

START_MODES = (
    START_MODE_CURRENT_VIEW,
    START_MODE_TODAY,
    START_MODE_DATE,
    START_MODE_DATETIME,
    START_MODE_ALL,
)


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


# ---------------------------------------------------------------------------
# RawMessage
# ---------------------------------------------------------------------------


@dataclass
class RawMessage:
    """화면에서 읽어온 메시지 원본.

    date/time 은 화면에 보이는 그대로가 아니라 정규화된 형태
    (date: YYYY-MM-DD, time: HH:MM 또는 HH:MM:SS)로 채운다.
    """

    chat_room: str
    sender: str
    text: str
    date: str = ""
    time: str = ""
    message_id: str = ""
    attachment_exists: bool = False
    attachment_name: str = ""
    source: str = "uia"  # uia | clipboard | ocr | dummy
    raw_line: str = ""

    def __post_init__(self) -> None:
        self.chat_room = _clean(self.chat_room)
        self.sender = _clean(self.sender)
        self.text = normalize_text(self.text)
        self.date = _clean(self.date)
        self.time = _clean(self.time)
        self.message_id = _clean(self.message_id)
        self.attachment_name = _clean(self.attachment_name)

    @property
    def datetime_str(self) -> str:
        """정렬/비교용 datetime 문자열."""
        if not self.date:
            return ""
        time_part = self.time or "00:00"
        if len(time_part) == 5:
            time_part = f"{time_part}:00"
        return f"{self.date} {time_part}"

    @property
    def datetime_obj(self) -> datetime | None:
        value = self.datetime_str
        if not value:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return datetime.strptime(value, fmt)
            except ValueError:
                continue
        return None

    @property
    def hash(self) -> str:
        return message_hash(self.chat_room, self.date, self.time, self.sender, self.text)

    def is_valid(self) -> bool:
        """저장할 가치가 있는 메시지인지."""
        return bool(self.text) or bool(self.attachment_name)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["hash"] = self.hash
        data["datetime"] = self.datetime_str
        return data


# ---------------------------------------------------------------------------
# ChatRoom
# ---------------------------------------------------------------------------


@dataclass
class ChatRoom:
    id: int | None = None
    room_key: str = ""            # 사용자 지정 ChatRoomID (고유)
    name: str = ""                # NAVER WORKS 화면에 표시되는 채팅방 이름
    department: str = ""
    process: str = ""
    main_members: str = ""
    language: str = "auto"
    enabled: bool = True
    start_mode: str = START_MODE_TODAY
    start_datetime: str = ""      # start_mode 가 date/datetime 일 때 사용
    max_scroll: int = 0           # 0 이면 전역 설정값 사용
    last_checked_at: str = ""
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)

    def __post_init__(self) -> None:
        self.name = _clean(self.name)
        self.room_key = _clean(self.room_key) or self.name
        self.language = _clean(self.language) or "auto"
        if self.start_mode not in START_MODES:
            self.start_mode = START_MODE_TODAY

    def start_boundary(self) -> datetime | None:
        """이 시점 이전 메시지는 수집/번역하지 않는다."""
        if self.start_mode == START_MODE_ALL:
            return None
        if self.start_mode == START_MODE_TODAY:
            return datetime.combine(date_cls.today(), datetime.min.time())
        if self.start_mode in (START_MODE_DATE, START_MODE_DATETIME) and self.start_datetime:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    return datetime.strptime(self.start_datetime, fmt)
                except ValueError:
                    continue
        # current_view: 화면에 보이는 범위만 쓰므로 시간 경계는 두지 않는다
        return None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "ChatRoom":
        return cls(
            id=row["id"],
            room_key=row["room_key"] or "",
            name=row["name"] or "",
            department=row["department"] or "",
            process=row["process"] or "",
            main_members=row["main_members"] or "",
            language=row["language"] or "auto",
            enabled=bool(row["enabled"]),
            start_mode=row["start_mode"] or START_MODE_TODAY,
            start_datetime=row["start_datetime"] or "",
            max_scroll=int(row["max_scroll"] or 0),
            last_checked_at=row["last_checked_at"] or "",
            created_at=row["created_at"] or "",
            updated_at=row["updated_at"] or "",
        )


# ---------------------------------------------------------------------------
# Message
# ---------------------------------------------------------------------------


@dataclass
class Message:
    id: int | None = None
    chat_room_id: int | None = None
    chat_room: str = ""
    message_id: str = ""
    message_hash: str = ""
    date: str = ""
    time: str = ""
    datetime: str = ""
    sender: str = ""
    language: str = ""
    original_text: str = ""
    korean_translation: str = ""
    business_meaning: str = ""
    uncertain_expression: str = ""
    category: str = ""
    importance: str = ""
    model: str = ""
    lot: str = ""
    equipment: str = ""
    process: str = ""
    issue: str = ""
    action: str = ""
    owner: str = ""
    due_date: str = ""
    attachment_exists: bool = False
    attachment_name: str = ""
    translation_status: str = STATUS_PENDING
    analysis_status: str = STATUS_PENDING
    translation_error: str = ""
    analysis_error: str = ""
    source: str = ""
    collected_at: str = ""
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Message":
        data: dict[str, Any] = {}
        for f in cls.__dataclass_fields__:  # type: ignore[attr-defined]
            if f in row.keys():
                data[f] = row[f]
        data["attachment_exists"] = bool(data.get("attachment_exists"))
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def display_text(self) -> str:
        """검색 결과 표시용 - 번역이 있으면 번역, 없으면 원문."""
        return self.korean_translation or self.original_text


# ---------------------------------------------------------------------------
# Checkpoint
# ---------------------------------------------------------------------------


@dataclass
class Checkpoint:
    """채팅방별 '어디까지 처리했는가'."""

    chat_room_id: int
    chat_room_name: str = ""
    last_message_id: str = ""
    last_message_hash: str = ""
    last_datetime: str = ""
    last_sender: str = ""
    last_text: str = ""
    last_processed_at: str = ""
    updated_at: str = ""

    @property
    def last_date(self) -> str:
        return self.last_datetime.split(" ")[0] if self.last_datetime else ""

    @property
    def last_time(self) -> str:
        parts = self.last_datetime.split(" ")
        return parts[1] if len(parts) > 1 else ""

    def is_set(self) -> bool:
        return bool(self.last_message_hash or self.last_message_id)

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Checkpoint":
        return cls(
            chat_room_id=row["chat_room_id"],
            chat_room_name=row["chat_room_name"] or "",
            last_message_id=row["last_message_id"] or "",
            last_message_hash=row["last_message_hash"] or "",
            last_datetime=row["last_datetime"] or "",
            last_sender=row["last_sender"] or "",
            last_text=row["last_text"] or "",
            last_processed_at=row["last_processed_at"] or "",
            updated_at=row["updated_at"] or "",
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ChatRoomID": self.chat_room_id,
            "ChatRoomName": self.chat_room_name,
            "LastMessageID": self.last_message_id,
            "LastMessageHash": self.last_message_hash,
            "LastMessageDate": self.last_date,
            "LastMessageTime": self.last_time,
            "LastDateTime": self.last_datetime,
            "LastSender": self.last_sender,
            "LastOriginalText": self.last_text,
            "LastProcessedAt": self.last_processed_at,
        }


# ---------------------------------------------------------------------------
# Task
# ---------------------------------------------------------------------------


@dataclass
class Task:
    id: int | None = None
    message_id: int | None = None
    chat_room_id: int | None = None
    chat_room: str = ""
    title: str = ""
    detail: str = ""
    owner: str = ""
    due_date: str = ""
    status: str = "Open"
    importance: str = ""
    source_datetime: str = ""
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Task":
        data: dict[str, Any] = {}
        for f in cls.__dataclass_fields__:  # type: ignore[attr-defined]
            if f in row.keys():
                data[f] = row[f]
        return cls(**data)


# ---------------------------------------------------------------------------
# 수집 결과 리포트 (GUI 표시용)
# ---------------------------------------------------------------------------


@dataclass
class CollectionResult:
    chat_room: str = ""
    checkpoint_before: str = ""
    checkpoint_after: str = ""
    checkpoint_found: bool = False
    scanned: int = 0
    new_messages: int = 0
    duplicates: int = 0
    saved: int = 0
    translated_ok: int = 0
    translated_fail: int = 0
    analyzed_ok: int = 0
    analyzed_fail: int = 0
    tasks_created: int = 0
    error: str = ""

    def summary_text(self) -> str:
        lines = [
            f"[{self.chat_room}]",
            f"  마지막 처리 : {self.checkpoint_before or '(없음 - 최초 수집)'}",
            f"  현재        : {self.checkpoint_after or '-'}",
            f"  Checkpoint  : {'발견' if self.checkpoint_found else '미발견'}",
            f"  탐색 메시지 : {self.scanned}건",
            f"  신규 메시지 : {self.new_messages}건",
            f"  중복 제외   : {self.duplicates}건",
            f"  새로 저장   : {self.saved}건",
            f"  번역 성공   : {self.translated_ok}건",
            f"  번역 실패   : {self.translated_fail}건",
            f"  분석 성공   : {self.analyzed_ok}건",
            f"  분석 실패   : {self.analyzed_fail}건",
        ]
        if self.tasks_created:
            lines.append(f"  미완료 업무 : {self.tasks_created}건 등록")
        if self.error:
            lines.append(f"  오류        : {self.error}")
        return "\n".join(lines)
