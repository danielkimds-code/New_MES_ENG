"""규칙 기반 분류 (AI 호출 없음).

AI 응답이 실패했거나 category / importance 가 비어 있을 때 최소한의 분류를 채운다.
API 를 쓰지 않으므로 비용이 들지 않는다.
"""

from __future__ import annotations

import re

from data.models import CATEGORIES
from utils.config import Settings, load_settings
from utils.regex_extract import RegexExtractor

# 카테고리 판정 키워드 (한국어/영어/베트남어)
_CATEGORY_RULES: list[tuple[str, list[str]]] = [
    ("긴급사항", ["긴급", "urgent", "즉시", "당장", "라인 정지", "생산 중단", "dừng máy", "sự cố"]),
    ("불량", ["불량", "NG", "결점", "defect", "lỗi", "스크래치", "이물", "dị vật", "자국"]),
    ("품질", ["품질", "quality", "chất lượng", "검사", "inspect", "AOI", "spec", "규격"]),
    ("설비", ["설비", "장비", "machine", "máy", "고장", "정지", "보전", "bảo trì", "jet", "ate"]),
    ("약품", ["약품", "chemical", "hóa chất", "농도", "촉매", "catalyst", "보충", "교체액"]),
    ("ENIG", ["enig", "enepig", "침금", "무전해"]),
    ("도금", ["도금", "plating", "mạ", "ni ", "au ", "pd ", "두께", "thickness"]),
    ("세정", ["세정", "수세", "rinse", "clean", "rửa"]),
    ("생산", ["생산", "production", "sản xuất", "투입", "산출", "가동", "lot", "pnl", "수량"]),
    ("평가", ["평가", "테스트", "test", "시험", "샘플", "sample", "doe", "실험"]),
    ("납기", ["납기", "출하", "delivery", "shipping", "선적", "giao hàng"]),
    ("업무지시", ["해주세요", "부탁", "요청", "진행해", "확인해", "please", "hãy", "지시"]),
    ("보고", ["보고", "report", "공유", "정리", "결과"]),
    ("요청", ["요청", "필요합니다", "부탁드립니다", "cần", "request"]),
]

_GREETING_RE = re.compile(
    r"^(안녕|수고|고생|감사|네[.!]?$|예[.!]?$|ok|okay|알겠|확인했|xin chào|cảm ơn|vâng)",
    re.IGNORECASE,
)


class RuleClassifier:
    """키워드 기반 카테고리/중요도 분류."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        self.regex = RegexExtractor(self.settings)

    # ------------------------------------------------------------------
    def categories(self, text: str, limit: int = 3) -> str:
        text = (text or "").lower()
        if not text:
            return ""
        hits: list[str] = []
        for category, keywords in _CATEGORY_RULES:
            if any(keyword.lower() in text for keyword in keywords):
                hits.append(category)
            if len(hits) >= limit:
                break
        if not hits:
            hits.append("일반대화" if self.is_smalltalk(text) else "보고")
        return ", ".join(hits[:limit])

    @staticmethod
    def is_smalltalk(text: str) -> bool:
        text = (text or "").strip()
        if not text:
            return True
        return bool(_GREETING_RE.match(text)) and len(text) < 30

    def importance(self, text: str) -> str:
        text = text or ""
        if self.regex.looks_critical(text):
            return "Critical"
        lowered = text.lower()
        high_hits = [
            "hold", "ng", "불량", "재작업", "클레임", "지연", "미달", "초과",
            "고장", "정지", "누액", "lỗi", "dừng",
        ]
        if any(k in lowered for k in high_hits):
            return "High"
        if self.is_smalltalk(text):
            return "Low"
        return "Normal"

    # ------------------------------------------------------------------
    def fill_missing(self, text: str, category: str, importance: str) -> tuple[str, str]:
        """AI 결과에 빈 값이 있으면 규칙으로 채운다."""
        category = (category or "").strip()
        importance = (importance or "").strip()
        if not category:
            category = self.categories(text)
        else:
            category = normalize_categories(category)
        if not importance:
            importance = self.importance(text)
        return category, importance


def normalize_categories(value: str, limit: int = 3) -> str:
    """AI 가 임의의 이름을 돌려줘도 정의된 카테고리로 맞춘다."""
    if not value:
        return ""
    tokens = [t.strip() for t in re.split(r"[,/|]", value) if t.strip()]
    normalized: list[str] = []
    for token in tokens:
        matched = next((c for c in CATEGORIES if c == token), None)
        if matched is None:
            matched = next((c for c in CATEGORIES if c in token or token in c), None)
        if matched and matched not in normalized:
            normalized.append(matched)
    return ", ".join(normalized[:limit])
