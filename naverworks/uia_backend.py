"""Windows UI Automation 백엔드 래퍼.

Windows 전용 라이브러리를 한 곳에서만 import 하고, 사용할 수 없는 환경
(Linux/macOS, 라이브러리 미설치)에서는 `available=False` 로만 표시한다.
=> 다른 OS 에서도 Dummy Mode 로 프로그램 전체를 실행/테스트할 수 있다.

수집 우선순위 (요구사항 35번)
    1. Windows UI Automation   <- 이 모듈
    2. Clipboard
    3. 접근성 API
    4. OCR (마지막 수단)
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Iterator

from utils.logger import get_logger

logger = get_logger(__name__)

IS_WINDOWS = sys.platform == "win32"

# ---------------------------------------------------------------------------
# 선택적 import
# ---------------------------------------------------------------------------

psutil: Any = None
uiautomation: Any = None
pywinauto: Any = None
pyperclip: Any = None

_IMPORT_ERRORS: dict[str, str] = {}

try:
    import psutil as _psutil  # type: ignore

    psutil = _psutil
except ImportError as exc:  # psutil 은 모든 OS 에서 동작하므로 보통 성공
    _IMPORT_ERRORS["psutil"] = str(exc)

try:
    import pyperclip as _pyperclip  # type: ignore

    pyperclip = _pyperclip
except ImportError as exc:
    _IMPORT_ERRORS["pyperclip"] = str(exc)

if IS_WINDOWS:
    try:
        import uiautomation as _uiautomation  # type: ignore

        uiautomation = _uiautomation
    except ImportError as exc:
        _IMPORT_ERRORS["uiautomation"] = str(exc)

    try:
        import pywinauto as _pywinauto  # type: ignore

        pywinauto = _pywinauto
    except ImportError as exc:
        _IMPORT_ERRORS["pywinauto"] = str(exc)
else:
    _IMPORT_ERRORS["uiautomation"] = "Windows 전용 모듈입니다."
    _IMPORT_ERRORS["pywinauto"] = "Windows 전용 모듈입니다."


def backend_available() -> bool:
    """UI Automation 을 실제로 사용할 수 있는 환경인지."""
    return IS_WINDOWS and uiautomation is not None


def backend_report() -> dict[str, str]:
    """설치 상태 진단 결과."""
    report = {
        "platform": sys.platform,
        "uiautomation": "OK" if uiautomation else _IMPORT_ERRORS.get("uiautomation", "미설치"),
        "pywinauto": "OK" if pywinauto else _IMPORT_ERRORS.get("pywinauto", "미설치"),
        "psutil": "OK" if psutil else _IMPORT_ERRORS.get("psutil", "미설치"),
        "pyperclip": "OK" if pyperclip else _IMPORT_ERRORS.get("pyperclip", "미설치"),
    }
    return report


# ---------------------------------------------------------------------------
# Element 요약 (inspector / reader 공용)
# ---------------------------------------------------------------------------


@dataclass
class ElementInfo:
    """UI Element 한 개의 요약 정보."""

    depth: int = 0
    name: str = ""
    control_type: str = ""
    automation_id: str = ""
    class_name: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    value: str = ""
    is_offscreen: bool = False
    children: list["ElementInfo"] = field(default_factory=list)

    @property
    def top(self) -> int:
        return self.rect[1]

    def text(self) -> str:
        return (self.value or self.name or "").strip()

    def to_line(self) -> str:
        indent = "  " * self.depth
        parts = [f"{indent}{self.control_type}"]
        if self.name:
            preview = self.name.replace("\n", "\\n")
            parts.append(f'Name="{preview[:80]}"')
        if self.automation_id:
            parts.append(f'AutomationId="{self.automation_id}"')
        if self.class_name:
            parts.append(f'ClassName="{self.class_name}"')
        parts.append(f"Rect={self.rect}")
        if self.is_offscreen:
            parts.append("OFFSCREEN")
        return " | ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "depth": self.depth,
            "name": self.name,
            "control_type": self.control_type,
            "automation_id": self.automation_id,
            "class_name": self.class_name,
            "rect": list(self.rect),
            "value": self.value,
            "is_offscreen": self.is_offscreen,
            "children": [c.to_dict() for c in self.children],
        }

    def walk(self) -> Iterator["ElementInfo"]:
        yield self
        for child in self.children:
            yield from child.walk()


# ---------------------------------------------------------------------------
# uiautomation 헬퍼
# ---------------------------------------------------------------------------


def safe_attr(element: Any, name: str, default: Any = "") -> Any:
    """UI Element 속성 접근은 COM 오류가 잦으므로 항상 감싸서 읽는다."""
    try:
        value = getattr(element, name)
        return value() if callable(value) else value
    except Exception:
        return default


def element_rect(element: Any) -> tuple[int, int, int, int]:
    try:
        rect = element.BoundingRectangle
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        return (0, 0, 0, 0)


def element_value(element: Any) -> str:
    """ValuePattern / LegacyIAccessible 등에서 텍스트를 얻는다."""
    for getter in ("GetValuePattern", "GetLegacyIAccessiblePattern"):
        try:
            pattern = getattr(element, getter)()
            value = getattr(pattern, "Value", "")
            if value:
                return str(value)
        except Exception:
            continue
    return ""


def describe_element(element: Any, depth: int = 0) -> ElementInfo:
    return ElementInfo(
        depth=depth,
        name=str(safe_attr(element, "Name", "") or ""),
        control_type=str(safe_attr(element, "ControlTypeName", "") or ""),
        automation_id=str(safe_attr(element, "AutomationId", "") or ""),
        class_name=str(safe_attr(element, "ClassName", "") or ""),
        rect=element_rect(element),
        value=element_value(element),
        is_offscreen=bool(safe_attr(element, "IsOffscreen", False)),
    )


def walk_tree(element: Any, max_depth: int = 12, depth: int = 0, max_children: int = 400) -> ElementInfo:
    """UI Automation 트리를 재귀적으로 수집한다."""
    info = describe_element(element, depth)
    if depth >= max_depth:
        return info
    try:
        children = element.GetChildren()
    except Exception:
        return info
    for child in children[:max_children]:
        try:
            info.children.append(walk_tree(child, max_depth, depth + 1, max_children))
        except Exception:
            continue
    return info


def iter_descendants(element: Any, max_depth: int = 12, depth: int = 0) -> Iterator[Any]:
    """자손 Element 를 깊이 우선으로 순회한다."""
    if depth >= max_depth:
        return
    try:
        children = element.GetChildren()
    except Exception:
        return
    for child in children:
        yield child
        yield from iter_descendants(child, max_depth, depth + 1)


def set_uia_timeout(seconds: float = 1.0) -> None:
    """uiautomation 전역 대기시간을 짧게 설정해 GUI 가 멈추지 않게 한다."""
    if uiautomation is None:
        return
    try:
        uiautomation.SetGlobalSearchTimeout(seconds)
        uiautomation.uiautomation.TIME_OUT_SECOND = seconds  # type: ignore[attr-defined]
    except Exception:
        pass


def get_clipboard_text() -> str:
    if pyperclip is None:
        return ""
    try:
        return pyperclip.paste() or ""
    except Exception as exc:
        logger.debug("클립보드 읽기 실패: %s", exc)
        return ""


def set_clipboard_text(text: str) -> None:
    if pyperclip is None:
        return
    try:
        pyperclip.copy(text)
    except Exception:
        pass
