"""오늘 업무 요약 + 자연어 업무 검색.

두 기능 모두 **DB 에 저장된 메시지만 근거로** 답한다.
AI 가 DB 에 없는 내용을 만들어내지 않도록 프롬프트와 후처리 양쪽에서 제한한다.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date as date_cls
from typing import Any, Sequence

from ai.client import AIClient
from ai.prompts import QA_SYSTEM, QA_USER_TEMPLATE, SUMMARY_SYSTEM, SUMMARY_USER_TEMPLATE
from data.database import Database
from data.models import Message
from utils.config import Settings, load_settings
from utils.logger import get_logger

logger = get_logger(__name__)

SUMMARY_SECTIONS = (
    "생산", "품질", "설비", "ENIG/도금", "약품", "평가", "긴급사항", "미완료 업무",
)

# 요약/검색에 넘길 최대 메시지 수 (토큰 비용 제한)
_MAX_SUMMARY_MESSAGES = 220
_MAX_QA_MESSAGES = 80


@dataclass
class SummaryResult:
    date: str = ""
    headline: str = ""
    sections: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    message_count: int = 0
    evidence: dict[int, Message] = field(default_factory=dict)
    error: str = ""
    ai_used: bool = False

    def to_text(self) -> str:
        lines = [f"■ 오늘 업무 요약 ({self.date})", f"  수집 메시지: {self.message_count}건"]
        if self.headline:
            lines.append(f"  핵심: {self.headline}")
        lines.append("")
        for section in SUMMARY_SECTIONS:
            items = self.sections.get(section, [])
            lines.append(f"[{section}]")
            if not items:
                lines.append("  - 해당 없음")
            for item in items:
                text = item.get("text", "")
                ids = item.get("ids", [])
                ref = f"  (근거 #{', #'.join(str(i) for i in ids)})" if ids else ""
                lines.append(f"  - {text}{ref}")
            lines.append("")
        if self.error:
            lines.append(f"※ {self.error}")
        return "\n".join(lines)


@dataclass
class QAResult:
    question: str = ""
    answer: str = ""
    items: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[Message] = field(default_factory=list)
    not_found: bool = False
    error: str = ""
    ai_used: bool = False


def format_messages_for_ai(messages: Sequence[Message]) -> str:
    lines = []
    for msg in messages:
        text = msg.korean_translation or msg.original_text
        meta = []
        if msg.model:
            meta.append(f"Model={msg.model}")
        if msg.lot:
            meta.append(f"Lot={msg.lot}")
        if msg.equipment:
            meta.append(f"설비={msg.equipment}")
        if msg.importance:
            meta.append(msg.importance)
        meta_text = f" [{'; '.join(meta)}]" if meta else ""
        lines.append(
            f"id={msg.id} | {msg.datetime} | {msg.chat_room} | {msg.sender} | {text}{meta_text}"
        )
    return "\n".join(lines)


class Summarizer:
    """일일 요약과 자연어 검색."""

    def __init__(
        self,
        db: Database,
        client: AIClient | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or load_settings()
        self.client = client or AIClient(self.settings)

    # ------------------------------------------------------------------
    # 오늘 업무 요약
    # ------------------------------------------------------------------
    def daily_summary(self, day: str | None = None) -> SummaryResult:
        day = day or date_cls.today().strftime("%Y-%m-%d")
        messages = self.db.messages_for_date(day)
        result = SummaryResult(date=day, message_count=len(messages))
        result.evidence = {m.id: m for m in messages if m.id is not None}

        if not messages:
            result.error = "해당 날짜에 수집된 메시지가 없습니다."
            result.sections = {section: [] for section in SUMMARY_SECTIONS}
            return result

        if not self.client.has_key:
            result.error = "API Key 가 없어 규칙 기반으로 정리했습니다."
            result.sections = self._rule_based_sections(messages)
            return result

        subset = self._select_for_summary(messages)
        user_prompt = SUMMARY_USER_TEMPLATE.format(
            date=day, count=len(subset), messages=format_messages_for_ai(subset)
        )
        response = self.client.chat_json(
            system_prompt=SUMMARY_SYSTEM,
            user_prompt=user_prompt,
            purpose="summary",
            model=self.client.summary_model,
        )
        if not response.ok:
            result.error = f"AI 요약 실패({response.error}) - 규칙 기반으로 정리했습니다."
            result.sections = self._rule_based_sections(messages)
            return result

        data = response.data if isinstance(response.data, dict) else {}
        result.ai_used = True
        result.headline = str(data.get("headline", "") or "")
        raw_sections = data.get("sections", {})
        sections: dict[str, list[dict[str, Any]]] = {}
        valid_ids = set(result.evidence.keys())
        for section in SUMMARY_SECTIONS:
            items = raw_sections.get(section, []) if isinstance(raw_sections, dict) else []
            cleaned: list[dict[str, Any]] = []
            for item in items if isinstance(items, list) else []:
                if isinstance(item, str):
                    cleaned.append({"text": item, "ids": []})
                elif isinstance(item, dict):
                    ids = [i for i in _as_int_list(item.get("ids")) if i in valid_ids]
                    text = str(item.get("text", "") or "").strip()
                    if text:
                        cleaned.append({"text": text, "ids": ids})
            sections[section] = cleaned
        result.sections = sections

        # 미완료 업무 섹션은 DB 의 tasks 테이블로 보강한다
        open_tasks = [t for t in self.db.list_tasks() if t.status != "Done"]
        if open_tasks:
            existing = {item["text"] for item in result.sections.get("미완료 업무", [])}
            for task in open_tasks[:20]:
                label = f"{task.title} ({task.chat_room})"
                if label not in existing:
                    result.sections.setdefault("미완료 업무", []).append(
                        {"text": label, "ids": [task.message_id] if task.message_id else []}
                    )
        return result

    def _select_for_summary(self, messages: Sequence[Message]) -> list[Message]:
        """토큰 절약: 중요도가 높은 메시지를 우선 남긴다."""
        if len(messages) <= _MAX_SUMMARY_MESSAGES:
            return list(messages)
        priority = {"Critical": 0, "High": 1, "Normal": 2, "Low": 3}
        ranked = sorted(
            messages, key=lambda m: (priority.get(m.importance, 2), m.datetime or "")
        )
        subset = ranked[:_MAX_SUMMARY_MESSAGES]
        subset.sort(key=lambda m: (m.datetime or "", m.id or 0))
        return subset

    def _rule_based_sections(self, messages: Sequence[Message]) -> dict[str, list[dict[str, Any]]]:
        """AI 없이 카테고리 기준으로 묶는다."""
        mapping = {
            "생산": {"생산", "납기"},
            "품질": {"품질", "불량"},
            "설비": {"설비"},
            "ENIG/도금": {"ENIG", "도금", "세정"},
            "약품": {"약품"},
            "평가": {"평가"},
            "긴급사항": {"긴급사항"},
        }
        sections: dict[str, list[dict[str, Any]]] = {s: [] for s in SUMMARY_SECTIONS}
        for msg in messages:
            categories = {c.strip() for c in (msg.category or "").split(",") if c.strip()}
            text = msg.korean_translation or msg.original_text
            label = text[:120]
            extras = []
            if msg.model:
                extras.append(msg.model)
            if msg.lot:
                extras.append(msg.lot)
            if msg.equipment:
                extras.append(msg.equipment)
            if extras:
                label = f"{label} ({', '.join(extras)})"

            for section, keys in mapping.items():
                if categories & keys:
                    sections[section].append({"text": label, "ids": [msg.id] if msg.id else []})
            if msg.importance in ("Critical",) and not any(
                item["text"] == label for item in sections["긴급사항"]
            ):
                sections["긴급사항"].append({"text": label, "ids": [msg.id] if msg.id else []})

        for task in self.db.list_tasks():
            if task.status != "Done":
                sections["미완료 업무"].append(
                    {
                        "text": f"{task.title} ({task.chat_room})",
                        "ids": [task.message_id] if task.message_id else [],
                    }
                )

        # 섹션당 최대 15줄
        return {key: value[:15] for key, value in sections.items()}

    # ------------------------------------------------------------------
    # 자연어 업무 검색
    # ------------------------------------------------------------------
    def ask(self, question: str, candidates: Sequence[Message]) -> QAResult:
        """DB 에서 이미 추린 메시지를 근거로 질문에 답한다."""
        result = QAResult(question=question)
        if not candidates:
            result.not_found = True
            result.answer = "관련 기록을 찾지 못했습니다."
            return result

        subset = list(candidates)[:_MAX_QA_MESSAGES]
        result.evidence = subset

        if not self.client.has_key:
            result.error = "API Key 가 없어 검색 결과만 표시합니다."
            result.answer = f"관련 메시지 {len(subset)}건을 찾았습니다. (아래 원문 참고)"
            return result

        user_prompt = QA_USER_TEMPLATE.format(
            question=question, count=len(subset), messages=format_messages_for_ai(subset)
        )
        response = self.client.chat_json(
            system_prompt=QA_SYSTEM, user_prompt=user_prompt, purpose="qa"
        )
        if not response.ok:
            result.error = f"AI 응답 실패: {response.error}"
            result.answer = f"관련 메시지 {len(subset)}건을 찾았습니다. (아래 원문 참고)"
            return result

        data = response.data if isinstance(response.data, dict) else {}
        result.ai_used = True
        result.answer = str(data.get("answer", "") or "")
        result.not_found = bool(data.get("not_found", False))
        valid_ids = {m.id for m in subset}
        items = data.get("items", [])
        cleaned: list[dict[str, Any]] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            ids = [i for i in _as_int_list(item.get("ids")) if i in valid_ids]
            item["ids"] = ids
            cleaned.append(item)
        result.items = cleaned
        return result

    # ------------------------------------------------------------------
    def quick_stats(self, day: str | None = None) -> dict[str, Any]:
        """AI 없이 계산하는 간단 통계(요약 화면 상단 표시용)."""
        day = day or date_cls.today().strftime("%Y-%m-%d")
        messages = self.db.messages_for_date(day)
        categories: Counter[str] = Counter()
        by_room: dict[str, int] = defaultdict(int)
        for msg in messages:
            by_room[msg.chat_room] += 1
            for token in (msg.category or "").split(","):
                token = token.strip()
                if token:
                    categories[token] += 1
        return {
            "date": day,
            "total": len(messages),
            "critical": sum(1 for m in messages if m.importance == "Critical"),
            "high": sum(1 for m in messages if m.importance == "High"),
            "rooms": dict(by_room),
            "top_categories": categories.most_common(8),
            "models": sorted({m.model for m in messages if m.model}),
            "lots": sorted({m.lot for m in messages if m.lot}),
        }


def _as_int_list(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    result: list[int] = []
    for item in value:
        try:
            result.append(int(item))
        except (TypeError, ValueError):
            continue
    return result
