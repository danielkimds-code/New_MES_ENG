"""검색 서비스.

두 가지 검색을 제공한다.
    1) 조건 검색 : 날짜/채팅방/작성자/Model/Lot/공정/설비/Category/Importance/Keyword
    2) 자연어 검색 : "오늘 금도금 관련 문제 알려줘" 같은 문장

자연어 검색은 반드시 DB 에서 후보 메시지를 먼저 찾은 뒤 AI 에 넘긴다.
AI 가 DB 에 없는 내용을 만들어내지 못하게 하기 위함이다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date as date_cls
from datetime import timedelta
from typing import Any

from ai.summarizer import QAResult, Summarizer
from data.database import Database
from data.models import Message
from utils.config import Settings, load_settings
from utils.logger import get_logger
from utils.regex_extract import RegexExtractor

logger = get_logger(__name__)

# 질문에서 기간을 뽑아내기 위한 규칙
_PERIOD_RULES: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"(오늘|today|hôm nay)"), 0),
    (re.compile(r"(어제|yesterday|hôm qua)"), 1),
    (re.compile(r"(그제|그저께)"), 2),
    (re.compile(r"(이번\s*주|금주|this week)"), 7),
    (re.compile(r"(지난\s*주|저번\s*주|last week)"), 14),
    (re.compile(r"(최근\s*(\d+)\s*일)"), -1),
    (re.compile(r"(이번\s*달|this month)"), 30),
    (re.compile(r"(지난\s*달|last month)"), 60),
]

_RECENT_DAYS_RE = re.compile(r"최근\s*(\d+)\s*일")

# 질문에서 제거할 불용어 (키워드 추출용)
_STOPWORDS = {
    "알려줘", "알려", "정리해줘", "정리", "있었어", "있어", "관련", "내용", "무엇",
    "뭐", "어떤", "무슨", "확인", "해줘", "줘", "좀", "가장", "많이", "발생한",
    "문제는", "문제", "이슈", "최근", "오늘", "어제", "지난", "이번", "주에", "에서",
    "대해", "대한", "보여줘", "찾아줘", "요약", "해", "은", "는", "이", "가", "을", "를",
}


@dataclass
class SearchCriteria:
    keyword: str = ""
    chat_room_id: int | None = None
    sender: str = ""
    date_from: str = ""
    date_to: str = ""
    category: str = ""
    importance: str = ""
    model: str = ""
    lot: str = ""
    equipment: str = ""
    process: str = ""
    limit: int = 500

    def as_kwargs(self) -> dict[str, Any]:
        return {
            "keyword": self.keyword,
            "chat_room_id": self.chat_room_id,
            "sender": self.sender,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "category": self.category,
            "importance": self.importance,
            "model": self.model,
            "lot": self.lot,
            "equipment": self.equipment,
            "process": self.process,
            "limit": self.limit,
        }


@dataclass
class NaturalSearchResult:
    question: str = ""
    criteria: SearchCriteria = field(default_factory=SearchCriteria)
    messages: list[Message] = field(default_factory=list)
    qa: QAResult | None = None
    interpreted: str = ""

    def to_text(self) -> str:
        lines = [f"■ 질문: {self.question}", f"  검색 조건: {self.interpreted}", ""]
        if self.qa and self.qa.answer:
            lines.append(f"[답변] {self.qa.answer}")
            lines.append("")
        if self.qa and self.qa.items:
            for idx, item in enumerate(self.qa.items, start=1):
                lines.append(f"{idx}. {item.get('core', '')}")
                for label, key in (
                    ("문제", "problem"), ("원인", "cause"), ("조치", "action"),
                    ("담당자", "owner"), ("모델", "model"), ("Lot", "lot"),
                    ("설비", "equipment"), ("채팅방", "chat_room"), ("시간", "datetime"),
                    ("추가 확인", "follow_up"),
                ):
                    value = str(item.get(key, "") or "").strip()
                    if value:
                        lines.append(f"   - {label}: {value}")
                ids = item.get("ids", [])
                if ids:
                    lines.append(f"   - 근거 메시지: #{', #'.join(str(i) for i in ids)}")
                lines.append("")
        if not self.messages:
            lines.append("관련 기록을 찾지 못했습니다.")
        return "\n".join(lines)


class SearchService:
    """조건 검색 + 자연어 검색."""

    def __init__(
        self,
        db: Database,
        summarizer: Summarizer | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or load_settings()
        self.summarizer = summarizer or Summarizer(self.db, settings=self.settings)
        self.regex = RegexExtractor(self.settings)
        self.default_limit = int(self.settings.get("ui.search_result_limit", 500))

    # ------------------------------------------------------------------
    def search(self, criteria: SearchCriteria) -> list[Message]:
        return self.db.search_messages(**criteria.as_kwargs())

    # ------------------------------------------------------------------
    def build_criteria_from_question(self, question: str) -> tuple[SearchCriteria, str]:
        """자연어 질문에서 검색 조건을 만든다(AI 호출 없음)."""
        criteria = SearchCriteria(limit=self.default_limit)
        notes: list[str] = []
        today = date_cls.today()

        # 기간
        days_back: int | None = None
        recent = _RECENT_DAYS_RE.search(question)
        if recent:
            days_back = int(recent.group(1))
        else:
            for pattern, value in _PERIOD_RULES:
                if value < 0:
                    continue
                if pattern.search(question):
                    days_back = value
                    break

        if days_back is not None:
            if days_back == 0:
                criteria.date_from = criteria.date_to = today.strftime("%Y-%m-%d")
                notes.append("오늘")
            elif days_back in (1, 2) and re.search(r"(어제|그제|그저께|yesterday)", question):
                day = today - timedelta(days=days_back)
                criteria.date_from = criteria.date_to = day.strftime("%Y-%m-%d")
                notes.append(day.strftime("%Y-%m-%d"))
            else:
                criteria.date_from = (today - timedelta(days=days_back)).strftime("%Y-%m-%d")
                criteria.date_to = today.strftime("%Y-%m-%d")
                notes.append(f"{criteria.date_from} ~ {criteria.date_to}")

        # Model / Lot / 설비
        found = self.regex.extract(question)
        if found.lots:
            criteria.lot = found.lots[0]
            notes.append(f"Lot={criteria.lot}")
        if found.equipments:
            criteria.equipment = found.equipments[0]
            notes.append(f"설비={criteria.equipment}")
        if found.models:
            criteria.model = found.models[0]
            notes.append(f"Model={criteria.model}")

        # 채팅방 (등록된 방 이름이 질문에 있으면)
        for room in self.db.list_chat_rooms():
            if room.name and room.name.lower() in question.lower():
                criteria.chat_room_id = room.id
                notes.append(f"채팅방={room.name}")
                break

        # 중요도
        if re.search(r"(긴급|critical|급한)", question, re.IGNORECASE):
            criteria.importance = "Critical"
            notes.append("긴급")

        # 키워드
        keyword = self._main_keyword(question, criteria)
        if keyword:
            criteria.keyword = keyword
            notes.append(f"키워드={keyword}")

        return criteria, ", ".join(notes) if notes else "전체"

    @staticmethod
    def _main_keyword(question: str, criteria: SearchCriteria) -> str:
        """질문에서 검색에 쓸 핵심 단어 하나를 고른다."""
        text = question
        for value in (criteria.model, criteria.lot, criteria.equipment):
            if value:
                text = text.replace(value, " ")
        tokens = re.split(r"[\s,./?!]+", text)
        candidates: list[str] = []
        for token in tokens:
            token = token.strip()
            if len(token) < 2 or token in _STOPWORDS:
                continue
            # 조사 제거
            token = re.sub(r"(에서|에게|으로|로|의|와|과|도|만|은|는|이|가|을|를)$", "", token)
            if len(token) >= 2 and token not in _STOPWORDS:
                candidates.append(token)
        if not candidates:
            return ""
        # 가장 긴 단어가 대체로 핵심어
        return max(candidates, key=len)

    # ------------------------------------------------------------------
    def natural_search(self, question: str, use_ai: bool = True) -> NaturalSearchResult:
        """자연어 질문 -> DB 검색 -> AI 정리."""
        question = (question or "").strip()
        result = NaturalSearchResult(question=question)
        if not question:
            return result

        criteria, interpreted = self.build_criteria_from_question(question)
        result.criteria = criteria
        result.interpreted = interpreted

        messages = self.search(criteria)
        if not messages and criteria.keyword:
            # 키워드가 너무 좁으면 키워드를 빼고 기간만으로 다시 검색
            relaxed = SearchCriteria(**{**criteria.as_kwargs(), "keyword": ""})
            messages = self.search(relaxed)
            result.interpreted += " (키워드 완화)"
        result.messages = messages

        if use_ai:
            result.qa = self.summarizer.ask(question, messages)
        logger.info("자연어 검색: '%s' -> %s건", question, len(messages))
        return result
