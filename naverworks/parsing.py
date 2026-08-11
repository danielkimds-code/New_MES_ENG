"""화면에서 읽어온 텍스트를 메시지 단위로 복원하는 파서.

NAVER WORKS 는 버전/환경에 따라 UI Automation 이 돌려주는 텍스트 형태가 다르다.
따라서 특정 구조를 가정하지 않고, 아래 순서로 유연하게 해석한다.

    1) 날짜 구분선   ("2026년 8월 10일 월요일", "오늘", "어제", "2026-08-10")
    2) 발신자 + 시간 ("홍길동  오후 3:24", "Nguyen Van A 15:24")
    3) 시간만        ("오후 3:24")         -> 직전 발신자의 연속 메시지
    4) 그 외 텍스트  -> 직전 메시지 본문에 이어 붙임

시스템 메시지(입장/퇴장/읽음 등)는 수집하지 않는다.
"""

from __future__ import annotations

import re
from datetime import date as date_cls
from datetime import datetime, timedelta

from data.models import RawMessage
from utils.hashing import normalize_text
from utils.logger import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# 날짜
# ---------------------------------------------------------------------------

_DATE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^(\d{4})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})[일]?"), "ymd"),
    (re.compile(r"^(\d{1,2})[.\-/월]\s*(\d{1,2})[일]?\s*(?:\([月火水木金土日월화수목금토일]\))?$"), "md"),
    (re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$"), "ymd"),
]

_TODAY_WORDS = {"오늘", "today", "hôm nay", "ngày hôm nay"}
_YESTERDAY_WORDS = {"어제", "yesterday", "hôm qua"}

# 날짜 구분선으로 인정할 최대 길이 (본문에 날짜가 들어간 경우 오인 방지)
_DATE_LINE_MAX_LEN = 30


def parse_date_line(line: str, today: date_cls | None = None) -> str | None:
    """날짜 구분선이면 'YYYY-MM-DD' 를, 아니면 None 을 돌려준다."""
    text = normalize_text(line)
    if not text or len(text) > _DATE_LINE_MAX_LEN:
        return None

    lowered = text.lower().rstrip(".")
    today = today or date_cls.today()
    if lowered in _TODAY_WORDS:
        return today.strftime("%Y-%m-%d")
    if lowered in _YESTERDAY_WORDS:
        return (today - timedelta(days=1)).strftime("%Y-%m-%d")

    # 요일 표기 제거 ("2026년 8월 10일 월요일" -> "2026년 8월 10일")
    cleaned = re.sub(r"\s*(월|화|수|목|금|토|일)요일\s*$", "", text)
    cleaned = re.sub(r"\s*\((월|화|수|목|금|토|일)\)\s*$", "", cleaned).strip()

    for pattern, kind in _DATE_PATTERNS:
        match = pattern.match(cleaned)
        if not match:
            continue
        try:
            if kind == "ymd":
                year, month, day = (int(match.group(i)) for i in (1, 2, 3))
            else:
                month, day = int(match.group(1)), int(match.group(2))
                year = today.year
            return date_cls(year, month, day).strftime("%Y-%m-%d")
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# 시간
# ---------------------------------------------------------------------------

_TIME_RE = re.compile(
    r"(?P<ampm_pre>오전|오후|AM|PM|am|pm|SA|CH)?\s*"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?\s*"
    r"(?P<ampm_post>오전|오후|AM|PM|am|pm)?"
)

_PM_WORDS = {"오후", "pm", "PM", "CH"}
_AM_WORDS = {"오전", "am", "AM", "SA"}


def parse_time(text: str) -> str | None:
    """텍스트에서 시간을 찾아 'HH:MM' (24시간)으로 돌려준다."""
    if not text:
        return None
    match = _TIME_RE.search(text)
    if not match:
        return None
    try:
        hour = int(match.group("hour"))
        minute = int(match.group("minute"))
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None

    ampm = match.group("ampm_pre") or match.group("ampm_post") or ""
    if ampm in _PM_WORDS and hour < 12:
        hour += 12
    elif ampm in _AM_WORDS and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def strip_time(text: str) -> str:
    """텍스트에서 시간 표기를 제거한다."""
    return normalize_text(_TIME_RE.sub(" ", text or ""))


def is_time_only(text: str) -> bool:
    return bool(text) and not strip_time(text)


# ---------------------------------------------------------------------------
# 무시할 시스템 메시지 / 첨부
# ---------------------------------------------------------------------------

_SYSTEM_PATTERNS = [
    re.compile(r"^\d+$"),                                   # 읽지 않음 카운트
    re.compile(r"^(읽음|안읽음|읽지 않음)\s*\d*$"),
    re.compile(r".*(님이 (입장|퇴장|나갔습니다|들어왔습니다|초대))"),
    re.compile(r"^(새로운 메시지|여기까지 읽었습니다|메시지를 읽었습니다)$"),
    re.compile(r"^(전송 취소된 메시지|삭제된 메시지)"),
    re.compile(r"^(공지|Notice)\s*$"),
    re.compile(r"^(오늘|어제)$"),
]

_ATTACHMENT_HINTS = [
    (re.compile(r"([\w\-. ()가-힣]+\.(?:pdf|xlsx?|docx?|pptx?|csv|txt|zip|7z|rar|png|jpe?g|gif|bmp|mp4|avi|hwp))",
                re.IGNORECASE), "file"),
    (re.compile(r"^\[?(사진|이미지|동영상|파일|첨부|Image|Photo|Video|File|Hình ảnh|Tệp)\]?"), "generic"),
]


def is_system_line(text: str) -> bool:
    """수집 대상이 아닌 시스템 표시 줄인지 판정한다."""
    text = normalize_text(text)
    if not text:
        return True
    return any(pattern.search(text) for pattern in _SYSTEM_PATTERNS)


def detect_attachment(text: str) -> tuple[bool, str]:
    """첨부 파일 존재 여부와 파일명을 추정한다."""
    if not text:
        return False, ""
    for pattern, kind in _ATTACHMENT_HINTS:
        match = pattern.search(text)
        if match:
            if kind == "file":
                return True, match.group(1).strip()
            return True, ""
    return False, ""


# ---------------------------------------------------------------------------
# 발신자 + 시간
# ---------------------------------------------------------------------------

# "홍길동  오후 3:24  내용..." / "Nguyen Van A 15:24 내용"
_SENDER_TIME_RE = re.compile(
    r"^(?P<sender>[^\n]{1,40}?)\s{1,}"
    r"(?P<time>(?:오전|오후|AM|PM|am|pm)?\s*\d{1,2}:\d{2}(?::\d{2})?\s*(?:오전|오후|AM|PM|am|pm)?)"
    r"\s*(?P<text>.*)$",
    re.DOTALL,
)

_MAX_SENDER_LEN = 40


def looks_like_sender(text: str) -> bool:
    """발신자 이름 줄로 보이는지(짧고, 문장부호가 적음)."""
    text = normalize_text(text)
    if not text or len(text) > _MAX_SENDER_LEN:
        return False
    if parse_time(text):
        return False
    # 문장으로 보이면 발신자가 아님
    if text.endswith((".", "?", "!", "다", "요", "죠")) and len(text) > 12:
        return False
    return True


class MessageLineParser:
    """화면 텍스트 줄 목록을 RawMessage 목록으로 복원한다."""

    def __init__(
        self,
        chat_room: str,
        default_date: str = "",
        source: str = "uia",
        today: date_cls | None = None,
    ) -> None:
        self.chat_room = chat_room
        self.today = today or date_cls.today()
        self.default_date = default_date or self.today.strftime("%Y-%m-%d")
        self.source = source

    def parse(self, lines: list[str]) -> list[RawMessage]:
        messages: list[RawMessage] = []
        current_date = self.default_date
        current_sender = ""
        pending: RawMessage | None = None

        def flush() -> None:
            nonlocal pending
            if pending is not None and pending.is_valid():
                messages.append(pending)
            pending = None

        for raw_line in lines:
            line = normalize_text(raw_line)
            if not line:
                continue

            # 1) 날짜 구분선
            parsed_date = parse_date_line(line, self.today)
            if parsed_date:
                flush()
                current_date = parsed_date
                continue

            # 2) 시스템 메시지
            if is_system_line(line):
                continue

            # 3) 발신자 + 시간 + 본문
            match = _SENDER_TIME_RE.match(line)
            if match and looks_like_sender(match.group("sender")):
                flush()
                sender = normalize_text(match.group("sender"))
                time_value = parse_time(match.group("time")) or ""
                body = normalize_text(match.group("text"))
                current_sender = sender or current_sender
                has_file, filename = detect_attachment(body)
                pending = RawMessage(
                    chat_room=self.chat_room,
                    sender=current_sender,
                    text=body,
                    date=current_date,
                    time=time_value,
                    attachment_exists=has_file,
                    attachment_name=filename,
                    source=self.source,
                    raw_line=line,
                )
                continue

            # 4) 시간만 있는 줄 -> 같은 발신자의 새 메시지 시작
            if is_time_only(line):
                flush()
                pending = RawMessage(
                    chat_room=self.chat_room,
                    sender=current_sender,
                    text="",
                    date=current_date,
                    time=parse_time(line) or "",
                    source=self.source,
                    raw_line=line,
                )
                continue

            # 5) 발신자 이름만 있는 줄
            if pending is None and looks_like_sender(line):
                current_sender = line
                continue

            # 6) 본문 (이어붙이기 또는 새 메시지)
            has_file, filename = detect_attachment(line)
            if pending is not None:
                pending.text = normalize_text(f"{pending.text} {line}".strip())
                if has_file:
                    pending.attachment_exists = True
                    pending.attachment_name = pending.attachment_name or filename
            else:
                pending = RawMessage(
                    chat_room=self.chat_room,
                    sender=current_sender,
                    text=line,
                    date=current_date,
                    time="",
                    attachment_exists=has_file,
                    attachment_name=filename,
                    source=self.source,
                    raw_line=line,
                )

        flush()
        return self._fill_missing_times(messages)

    @staticmethod
    def _fill_missing_times(messages: list[RawMessage]) -> list[RawMessage]:
        """시간을 못 읽은 메시지는 직전 메시지 시간을 물려받는다.

        시간이 비면 Hash 가 불안정해져 중복 수집이 생길 수 있으므로 반드시 채운다.
        """
        last_time = ""
        for msg in messages:
            if msg.time:
                last_time = msg.time
            elif last_time:
                msg.time = last_time
        # 앞쪽에 시간이 없는 메시지는 뒤에서 앞으로 한 번 더 채운다
        next_time = ""
        for msg in reversed(messages):
            if msg.time:
                next_time = msg.time
            elif next_time:
                msg.time = next_time
        return messages


def parse_lines(
    lines: list[str], chat_room: str, default_date: str = "", source: str = "uia"
) -> list[RawMessage]:
    """편의 함수."""
    return MessageLineParser(chat_room, default_date, source).parse(lines)


def parse_datetime_text(value: str) -> datetime | None:
    """'YYYY-MM-DD HH:MM[:SS]' 문자열을 datetime 으로."""
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None
