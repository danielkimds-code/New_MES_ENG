"""업무 정보 추출 (정규식 우선 + AI 보완).

비용 절감을 위해 Model / Lot / Equipment 는 먼저 정규식으로 뽑고,
AI 에는 그 후보를 힌트로 넘긴다. AI 는 Issue / Action / Owner / DueDate 처럼
규칙으로 판단하기 어려운 항목만 보완한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as date_cls
from datetime import datetime, timedelta

from data.models import Message, Task
from utils.config import Settings, load_settings
from utils.logger import get_logger
from utils.regex_extract import RegexExtraction, RegexExtractor

logger = get_logger(__name__)

# 공정 키워드 -> 표준 공정명
_PROCESS_KEYWORDS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"ENEPIG", re.IGNORECASE), "ENEPIG"),
    (re.compile(r"ENIG", re.IGNORECASE), "ENIG"),
    (re.compile(r"(도금|mạ|plating)", re.IGNORECASE), "도금"),
    (re.compile(r"(세정|수세|rửa|clean|rinse)", re.IGNORECASE), "세정"),
    (re.compile(r"(에칭|etch|부식)", re.IGNORECASE), "에칭"),
    (re.compile(r"(검사|inspect|AOI|kiểm tra)", re.IGNORECASE), "검사"),
    (re.compile(r"(솔더|solder|납땜)", re.IGNORECASE), "솔더링"),
    (re.compile(r"(약품|hóa chất|chemical|catalyst|촉매)", re.IGNORECASE), "약품"),
    (re.compile(r"(출하|shipping|giao hàng)", re.IGNORECASE), "출하"),
]

# 담당자 표기 패턴 ("홍길동 과장님", "@Nguyen", "담당: 김철수")
_OWNER_PATTERNS = [
    re.compile(r"담당\s*[:：]\s*([^\s,./]{2,20})"),
    re.compile(r"@([A-Za-z가-힣][\w가-힣.]{1,20})"),
    re.compile(r"([가-힣]{2,4})\s*(과장|차장|부장|대리|사원|팀장|반장|주임)님?"),
]

# 기한 표현
_DUE_PATTERNS: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"(오늘|today|hôm nay)"), 0),
    (re.compile(r"(내일|tomorrow|ngày mai)"), 1),
    (re.compile(r"(모레)"), 2),
]
_EXPLICIT_DUE_RE = re.compile(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})")
_SHORT_DUE_RE = re.compile(r"(\d{1,2})월\s*(\d{1,2})일")


@dataclass
class ExtractionHints:
    """AI 에 넘길 정규식 사전 추출 결과."""

    model: str = ""
    lot: str = ""
    equipment: str = ""
    process: str = ""
    owner: str = ""
    due_date: str = ""
    open_task_keywords: str = ""

    def as_prompt(self) -> str:
        parts = []
        if self.model:
            parts.append(f"model후보={self.model}")
        if self.lot:
            parts.append(f"lot후보={self.lot}")
        if self.equipment:
            parts.append(f"equipment후보={self.equipment}")
        if self.process:
            parts.append(f"process후보={self.process}")
        if self.owner:
            parts.append(f"owner후보={self.owner}")
        if self.due_date:
            parts.append(f"due후보={self.due_date}")
        return " ; ".join(parts) if parts else "(후보 없음)"

    def to_fields(self) -> dict[str, str]:
        return {
            "model": self.model,
            "lot": self.lot,
            "equipment": self.equipment,
            "process": self.process,
            "owner": self.owner,
            "due_date": self.due_date,
        }


class WorkInfoExtractor:
    """메시지에서 업무 정보를 추출한다(AI 호출 없음)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        self.regex = RegexExtractor(self.settings)

    # ------------------------------------------------------------------
    def hints(self, text: str, reference_date: date_cls | None = None) -> ExtractionHints:
        text = text or ""
        found: RegexExtraction = self.regex.extract(text)
        return ExtractionHints(
            model=found.model,
            lot=found.lot,
            equipment=found.equipment,
            process=self.detect_process(text),
            owner=self.detect_owner(text),
            due_date=self.detect_due_date(text, reference_date),
            open_task_keywords=", ".join(self.regex.matched_open_task_keywords(text)),
        )

    @staticmethod
    def detect_process(text: str) -> str:
        for pattern, name in _PROCESS_KEYWORDS:
            if pattern.search(text or ""):
                return name
        return ""

    @staticmethod
    def detect_owner(text: str) -> str:
        for pattern in _OWNER_PATTERNS:
            match = pattern.search(text or "")
            if match:
                return match.group(1).strip()
        return ""

    @staticmethod
    def detect_due_date(text: str, reference_date: date_cls | None = None) -> str:
        text = text or ""
        base = reference_date or date_cls.today()

        match = _EXPLICIT_DUE_RE.search(text)
        if match:
            try:
                return date_cls(int(match.group(1)), int(match.group(2)), int(match.group(3))).strftime(
                    "%Y-%m-%d"
                )
            except ValueError:
                pass

        match = _SHORT_DUE_RE.search(text)
        if match:
            try:
                return date_cls(base.year, int(match.group(1)), int(match.group(2))).strftime("%Y-%m-%d")
            except ValueError:
                pass

        for pattern, offset in _DUE_PATTERNS:
            if pattern.search(text):
                return (base + timedelta(days=offset)).strftime("%Y-%m-%d")
        return ""

    def is_open_task(self, text: str) -> bool:
        return self.regex.looks_like_open_task(text or "")

    def looks_critical(self, text: str) -> bool:
        return self.regex.looks_critical(text or "")

    # ------------------------------------------------------------------
    def build_task(self, message: Message, title: str = "") -> Task | None:
        """메시지에서 미완료 업무를 만든다."""
        source_text = message.korean_translation or message.original_text
        if not title and not self.is_open_task(source_text):
            return None

        default_title = title or self._default_title(message, source_text)
        if not default_title:
            return None

        return Task(
            message_id=message.id,
            chat_room_id=message.chat_room_id,
            chat_room=message.chat_room,
            title=default_title[:200],
            detail=source_text[:500],
            owner=message.owner,
            due_date=message.due_date,
            status="Open",
            importance=message.importance,
            source_datetime=message.datetime,
        )

    @staticmethod
    def _default_title(message: Message, source_text: str) -> str:
        """제목이 없으면 Issue/Action 또는 본문 앞부분으로 만든다."""
        if message.issue and message.action:
            return f"{message.issue} - {message.action}"
        if message.action:
            return message.action
        if message.issue:
            return message.issue
        first_line = source_text.strip().split("\n")[0]
        return first_line[:120]


def parse_due_date(value: str, reference: date_cls | None = None) -> str:
    """AI 가 돌려준 기한 문자열을 YYYY-MM-DD 로 정규화한다."""
    value = (value or "").strip()
    if not value:
        return ""
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%m-%d", "%m/%d"):
        try:
            parsed = datetime.strptime(value, fmt)
            if fmt in ("%m-%d", "%m/%d"):
                base_year = (reference or date_cls.today()).year
                parsed = parsed.replace(year=base_year)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return WorkInfoExtractor.detect_due_date(value, reference)
