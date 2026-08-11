"""정규식 기반 사전 추출 (OpenAI API 비용 절감의 핵심).

Model / Lot / Equipment 처럼 패턴이 명확한 항목은 AI 호출 전에 정규식으로 먼저
뽑아낸다. AI 는 정규식으로 판단하기 어려운 부분(Issue, Action, Owner 등)만 보완한다.

패턴은 config/settings.json 의 extraction 섹션에서 관리한다(하드코딩 금지).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from utils.config import Settings, load_settings
from utils.logger import get_logger

logger = get_logger(__name__)

# 모델 오탐을 줄이기 위한 제외어 (Lot 접두, 흔한 약어 등)
_MODEL_STOPWORDS = {
    "ENIG", "ENEPIG", "PNL", "MTO", "AOI", "ATE", "SPEC", "NG", "OK", "PCS",
    "PPM", "CPK", "QC", "QA", "PO", "ERP", "MES", "CSV", "PDF", "USB",
}


@dataclass
class RegexExtraction:
    """정규식으로 뽑아낸 결과."""

    models: list[str] = field(default_factory=list)
    lots: list[str] = field(default_factory=list)
    equipments: list[str] = field(default_factory=list)

    @property
    def model(self) -> str:
        return ", ".join(self.models)

    @property
    def lot(self) -> str:
        return ", ".join(self.lots)

    @property
    def equipment(self) -> str:
        return ", ".join(self.equipments)

    def is_empty(self) -> bool:
        return not (self.models or self.lots or self.equipments)


def _compile(patterns: Iterable[str]) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error as exc:
            logger.warning("잘못된 정규식은 무시합니다: %s (%s)", pattern, exc)
    return compiled


def _dedupe(values: Iterable[str]) -> list[str]:
    """중복과 '부분 문자열' 매치를 제거한다.

    Lot 패턴이 여러 개면 같은 문자열의 일부만 잡히는 경우가 생긴다.
    (예: VN260608-132-250-0 과 VN260608-132-250) 이때는 더 긴 쪽만 남긴다.
    """
    unique: list[str] = []
    seen: set[str] = set()
    for value in values:
        v = value.strip()
        if not v:
            continue
        key = v.upper()
        if key in seen:
            continue
        seen.add(key)
        unique.append(v)

    result: list[str] = []
    for value in sorted(unique, key=len, reverse=True):
        if any(value.upper() in kept.upper() for kept in result):
            continue
        result.append(value)
    # 원래 등장 순서를 유지
    return [v for v in unique if v in result]


class RegexExtractor:
    """설정 파일의 패턴으로 Model / Lot / Equipment 를 추출한다."""

    def __init__(self, settings: Settings | None = None) -> None:
        settings = settings or load_settings()
        section = settings.section("extraction")
        self._lot = _compile(section.get("lot_patterns", []))
        self._model = _compile(section.get("model_patterns", []))
        self._equipment = _compile(section.get("equipment_patterns", []))
        self._open_task_keywords = [
            str(k) for k in section.get("open_task_keywords", []) if str(k).strip()
        ]
        self._critical_keywords = [
            str(k) for k in section.get("critical_keywords", []) if str(k).strip()
        ]

    # -- 개별 추출 --------------------------------------------------------
    def _findall(self, patterns: list[re.Pattern[str]], text: str) -> list[str]:
        found: list[str] = []
        for pattern in patterns:
            for match in pattern.finditer(text):
                # 캡처 그룹이 있으면 그룹을, 없으면 전체 매치를 사용
                value = match.group(1) if match.groups() else match.group(0)
                found.append(value.strip())
        return found

    def extract_lots(self, text: str) -> list[str]:
        return _dedupe(self._findall(self._lot, text))

    def extract_equipments(self, text: str) -> list[str]:
        return _dedupe(
            re.sub(r"\s+", " ", value) for value in self._findall(self._equipment, text)
        )

    def extract_models(self, text: str, exclude: Iterable[str] = ()) -> list[str]:
        """모델 후보 추출. Lot 문자열에 포함된 토큰과 제외어는 걸러낸다."""
        excluded_blob = " ".join(exclude).upper()
        candidates = []
        for value in self._findall(self._model, text):
            upper = value.upper()
            if upper in _MODEL_STOPWORDS:
                continue
            if upper in excluded_blob:
                continue
            candidates.append(value)
        return _dedupe(candidates)

    # -- 통합 -------------------------------------------------------------
    def extract(self, text: str) -> RegexExtraction:
        if not text:
            return RegexExtraction()
        lots = self.extract_lots(text)
        equipments = self.extract_equipments(text)
        models = self.extract_models(text, exclude=lots)
        return RegexExtraction(models=models, lots=lots, equipments=equipments)

    # -- 키워드 힌트 ------------------------------------------------------
    def looks_like_open_task(self, text: str) -> bool:
        """'확인 필요', 'Hold' 등 미완료 업무 키워드 포함 여부."""
        lowered = (text or "").lower()
        return any(k.lower() in lowered for k in self._open_task_keywords)

    def looks_critical(self, text: str) -> bool:
        """'생산 중단', '긴급' 등 고위험 키워드 포함 여부."""
        lowered = (text or "").lower()
        return any(k.lower() in lowered for k in self._critical_keywords)

    def matched_open_task_keywords(self, text: str) -> list[str]:
        lowered = (text or "").lower()
        return [k for k in self._open_task_keywords if k.lower() in lowered]
