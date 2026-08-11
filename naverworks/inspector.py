"""NAVER WORKS UI Automation 트리 진단 도구.

NAVER WORKS PC 앱의 내부 UI 구조는 버전/환경에 따라 다르다.
따라서 특정 구조를 가정하지 않고, 먼저 이 도구로 실제 트리를 출력해 본 뒤
config/settings.json 의 naverworks.selectors 값을 맞추는 것을 권장한다.

    python inspect_naverworks.py            # 트리 출력
    python inspect_naverworks.py --json out.json
    python inspect_naverworks.py --depth 15
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from naverworks.connector import NaverWorksConnector
from naverworks.uia_backend import (
    ElementInfo,
    backend_available,
    backend_report,
    describe_element,
    safe_attr,
    walk_tree,
)
from utils.config import Settings, load_settings
from utils.logger import get_logger
from utils.paths import ensure_parent

logger = get_logger(__name__)

# 메시지 목록/채팅방 목록 후보를 찾을 때 사용하는 힌트
_LIST_CONTROL_TYPES = {"ListControl", "TreeControl", "TableControl", "DataGridControl"}
_TEXT_CONTROL_TYPES = {"TextControl", "ListItemControl", "DataItemControl", "GroupControl"}


@dataclass
class InspectionResult:
    available: bool = False
    message: str = ""
    tree: ElementInfo | None = None
    candidates: list[dict[str, Any]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.candidates is None:
            self.candidates = []

    def to_lines(self) -> list[str]:
        if self.tree is None:
            return [self.message]
        return [info.to_line() for info in self.tree.walk()]

    def to_json(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "message": self.message,
            "candidates": self.candidates,
            "tree": self.tree.to_dict() if self.tree else None,
        }


class NaverWorksInspector:
    """UI Automation 트리를 수집하고, 메시지 목록 후보를 추천한다."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        self.connector = NaverWorksConnector(self.settings)

    def inspect(self, max_depth: int = 12) -> InspectionResult:
        if not backend_available():
            report = backend_report()
            return InspectionResult(
                available=False,
                message=(
                    "UI Automation 을 사용할 수 없습니다.\n"
                    f"  platform     : {report['platform']}\n"
                    f"  uiautomation : {report['uiautomation']}\n"
                    f"  pywinauto    : {report['pywinauto']}\n"
                    "Windows 에서 pip install -r requirements.txt 후 다시 실행하세요."
                ),
            )

        window = self.connector.find_window()
        if window is None:
            status = self.connector.check()
            return InspectionResult(
                available=False,
                message=(
                    "NAVER WORKS 창을 찾지 못했습니다.\n"
                    f"  {status.display_text}\n"
                    f"  {status.detail}\n"
                    "NAVER WORKS PC 앱을 실행하고 로그인한 뒤 다시 실행하세요."
                ),
            )

        logger.info("UI Automation 트리 수집 시작 (depth<=%s)", max_depth)
        tree = walk_tree(window, max_depth=max_depth)
        candidates = self.find_candidates(tree)
        return InspectionResult(
            available=True,
            message=f"창 이름: {tree.name}",
            tree=tree,
            candidates=candidates,
        )

    # ------------------------------------------------------------------
    def find_candidates(self, tree: ElementInfo) -> list[dict[str, Any]]:
        """메시지 영역 / 채팅방 목록으로 보이는 Element 후보를 점수화한다.

        휴리스틱
            - List 계열 컨트롤이고
            - 텍스트를 가진 자식이 많고
            - 화면에서 차지하는 면적이 큰 것
        """
        scored: list[dict[str, Any]] = []
        for info in tree.walk():
            if info.control_type not in _LIST_CONTROL_TYPES and info.control_type != "PaneControl":
                continue
            text_children = [
                c for c in info.walk() if c is not info and c.control_type in _TEXT_CONTROL_TYPES and c.text()
            ]
            if len(text_children) < 3:
                continue
            width = max(0, info.rect[2] - info.rect[0])
            height = max(0, info.rect[3] - info.rect[1])
            area = width * height
            score = len(text_children) * 10 + area // 5000
            scored.append(
                {
                    "score": score,
                    "control_type": info.control_type,
                    "name": info.name,
                    "automation_id": info.automation_id,
                    "class_name": info.class_name,
                    "rect": list(info.rect),
                    "text_child_count": len(text_children),
                    "width": width,
                    "height": height,
                    "sample_texts": [c.text()[:60] for c in text_children[:5]],
                    "guess": self._guess_role(width, height, len(text_children)),
                }
            )
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:15]

    @staticmethod
    def _guess_role(width: int, height: int, text_count: int) -> str:
        """가로/세로 비율로 채팅방 목록인지 메시지 영역인지 추정한다."""
        if width <= 0 or height <= 0:
            return "unknown"
        ratio = width / height
        if ratio < 0.8 and text_count >= 3:
            return "chat_list(채팅방 목록 후보)"
        if ratio >= 0.8:
            return "message_list(메시지 영역 후보)"
        return "unknown"

    # ------------------------------------------------------------------
    def dump_text(self, max_depth: int = 12) -> str:
        result = self.inspect(max_depth)
        lines: list[str] = []
        lines.append("=" * 78)
        lines.append("NAVER WORKS UI Automation Tree")
        lines.append("=" * 78)
        if not result.available:
            lines.append(result.message)
            return "\n".join(lines)

        lines.append(result.message)
        lines.append("")
        lines.append("-" * 78)
        lines.append("[1] 메시지 영역 / 채팅방 목록 후보 (점수 높은 순)")
        lines.append("-" * 78)
        if not result.candidates:
            lines.append("후보를 찾지 못했습니다. 아래 전체 트리를 직접 확인하세요.")
        for idx, cand in enumerate(result.candidates, start=1):
            lines.append(
                f"{idx:2d}. score={cand['score']:<6} {cand['guess']}\n"
                f"      ControlType   : {cand['control_type']}\n"
                f"      Name          : {cand['name']}\n"
                f"      AutomationId  : {cand['automation_id']}\n"
                f"      ClassName     : {cand['class_name']}\n"
                f"      Rect          : {cand['rect']} ({cand['width']}x{cand['height']})\n"
                f"      TextChildren  : {cand['text_child_count']}\n"
                f"      SampleTexts   : {cand['sample_texts']}"
            )
        lines.append("")
        lines.append("-" * 78)
        lines.append("[2] 전체 트리")
        lines.append("-" * 78)
        lines.extend(result.to_lines())
        lines.append("")
        lines.append("-" * 78)
        lines.append("[3] 다음 단계")
        lines.append("-" * 78)
        lines.append(
            "위 후보 중 메시지 영역에 해당하는 항목의 AutomationId 또는 Name 을\n"
            "config/settings.json 의 naverworks.selectors.message_list_automation_id /\n"
            "message_list_name 에 입력하면 수집 정확도가 올라갑니다.\n"
            "(비워두면 프로그램이 자동 휴리스틱으로 탐색합니다.)"
        )
        return "\n".join(lines)

    def dump_json(self, output: str | Path, max_depth: int = 12) -> Path:
        result = self.inspect(max_depth)
        target = ensure_parent(output)
        target.write_text(
            json.dumps(result.to_json(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.info("UI 트리 JSON 저장: %s", target)
        return target

    # ------------------------------------------------------------------
    def list_top_level_windows(self) -> list[str]:
        """현재 열려 있는 최상위 창 목록(창을 못 찾을 때 참고용)."""
        if not backend_available():
            return []
        from naverworks.uia_backend import uiautomation

        results: list[str] = []
        try:
            root = uiautomation.GetRootControl()
            for child in root.GetChildren():
                name = str(safe_attr(child, "Name", "") or "")
                class_name = str(safe_attr(child, "ClassName", "") or "")
                if name:
                    results.append(f"{name}  [{class_name}]")
        except Exception as exc:
            logger.debug("최상위 창 목록 조회 실패: %s", exc)
        return results


def describe(element: Any) -> ElementInfo:
    """단일 Element 요약(디버깅용)."""
    return describe_element(element)
