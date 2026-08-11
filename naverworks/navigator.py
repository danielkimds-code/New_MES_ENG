"""채팅방 탐색/열기.

좌표 클릭은 창 크기가 바뀌면 깨지므로, 가능한 한 UI Element 이름으로 찾아 클릭한다.
Element 탐색이 실패할 때만 설정 파일의 보정 좌표(상대 비율)를 사용한다.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from naverworks.uia_backend import (
    backend_available,
    element_rect,
    iter_descendants,
    safe_attr,
    uiautomation,
)
from utils.config import Settings, load_settings
from utils.logger import get_logger

logger = get_logger(__name__)


@dataclass
class RoomHandle:
    """열린 채팅방에 대한 참조."""

    name: str
    message_container: Any = None
    room_element: Any = None
    opened: bool = False
    detail: str = ""


class ChatNavigator:
    """채팅방 목록에서 특정 방을 찾아 연다."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        nw = self.settings.section("naverworks")
        selectors = nw.get("selectors", {})
        self.chat_list_automation_id = str(selectors.get("chat_list_automation_id", "") or "")
        self.chat_list_name = str(selectors.get("chat_list_name", "") or "")
        self.pause = float(nw.get("action_pause_sec", 0.35))
        self.coordinates = nw.get("coordinates", {}) or {}

    @property
    def dummy_mode(self) -> bool:
        return bool(self.settings.get("app.dummy_mode", False))

    # ------------------------------------------------------------------
    def find_chat_list(self, window: Any) -> Any:
        """채팅방 목록 컨테이너를 찾는다(세로로 길쭉한 List 영역)."""
        if window is None or not backend_available():
            return None

        if self.chat_list_automation_id or self.chat_list_name:
            for element in iter_descendants(window, max_depth=14):
                automation_id = str(safe_attr(element, "AutomationId", "") or "")
                name = str(safe_attr(element, "Name", "") or "")
                if self.chat_list_automation_id and automation_id == self.chat_list_automation_id:
                    return element
                if self.chat_list_name and name == self.chat_list_name:
                    return element
            logger.warning("설정된 채팅방 목록 selector 를 찾지 못했습니다. 휴리스틱으로 전환합니다.")

        best: tuple[int, Any] = (0, None)
        for element in iter_descendants(window, max_depth=10):
            if str(safe_attr(element, "ControlTypeName", "")) not in {"ListControl", "TreeControl"}:
                continue
            left, top, right, bottom = element_rect(element)
            width, height = right - left, bottom - top
            if width <= 0 or height <= 0:
                continue
            if width / height > 0.9:  # 세로로 긴 영역만 채팅방 목록 후보
                continue
            children = 0
            for child in iter_descendants(element, max_depth=3):
                if str(safe_attr(child, "ControlTypeName", "")) in {"ListItemControl", "TreeItemControl"}:
                    children += 1
            if children < 1:
                continue
            score = children * 10 + height // 50
            if score > best[0]:
                best = (score, element)
        return best[1]

    # ------------------------------------------------------------------
    def list_room_names(self, window: Any, limit: int = 200) -> list[str]:
        """현재 화면의 채팅방 목록 이름을 읽는다(채팅방 등록 도우미용)."""
        if self.dummy_mode:
            return []
        chat_list = self.find_chat_list(window)
        if chat_list is None:
            return []
        names: list[str] = []
        for element in iter_descendants(chat_list, max_depth=4):
            if str(safe_attr(element, "ControlTypeName", "")) not in {
                "ListItemControl", "TreeItemControl"
            }:
                continue
            name = str(safe_attr(element, "Name", "") or "").strip()
            if name and name not in names:
                names.append(name)
            if len(names) >= limit:
                break
        return names

    # ------------------------------------------------------------------
    def open_room(self, window: Any, room_name: str) -> RoomHandle:
        """이름으로 채팅방을 찾아 연다."""
        handle = RoomHandle(name=room_name)

        if self.dummy_mode:
            handle.opened = True
            handle.detail = "테스트 모드 - 실제 채팅방을 열지 않습니다."
            return handle

        if window is None or not backend_available():
            handle.detail = "NAVER WORKS 창을 사용할 수 없습니다."
            return handle

        chat_list = self.find_chat_list(window)
        if chat_list is None:
            handle.detail = (
                "채팅방 목록을 찾지 못했습니다. inspect_naverworks.py 로 구조를 확인한 뒤 "
                "config/settings.json 의 naverworks.selectors.chat_list_* 를 설정하세요."
            )
            logger.warning(handle.detail)
            return handle

        target = self._find_room_element(chat_list, room_name)
        if target is None:
            handle.detail = f"채팅방 '{room_name}' 을(를) 목록에서 찾지 못했습니다."
            logger.warning(handle.detail)
            return handle

        handle.room_element = target
        if not self._click(target):
            handle.detail = f"채팅방 '{room_name}' 클릭에 실패했습니다."
            return handle

        time.sleep(self.pause)
        handle.opened = True
        logger.info("채팅방 열기: %s", room_name)
        return handle

    def _find_room_element(self, chat_list: Any, room_name: str) -> Any:
        """정확히 일치 -> 부분 일치 순으로 찾는다."""
        partial: Any = None
        needle = room_name.strip().lower()
        for element in iter_descendants(chat_list, max_depth=4):
            if str(safe_attr(element, "ControlTypeName", "")) not in {
                "ListItemControl", "TreeItemControl"
            }:
                continue
            name = str(safe_attr(element, "Name", "") or "").strip()
            if not name:
                continue
            lowered = name.lower()
            if lowered == needle:
                return element
            if partial is None and needle and needle in lowered:
                partial = element
        return partial

    def _click(self, element: Any) -> bool:
        """Element 를 클릭한다. Invoke/Select 패턴을 먼저 시도한다."""
        try:
            element.ScrollIntoView()
        except Exception:
            pass
        for method in ("GetInvokePattern", "GetSelectionItemPattern"):
            try:
                pattern = getattr(element, method)()
                if pattern is None:
                    continue
                if method == "GetInvokePattern":
                    pattern.Invoke()
                else:
                    pattern.Select()
                return True
            except Exception:
                continue
        try:
            element.Click(simulateMove=False)
            return True
        except Exception as exc:
            logger.warning("Element 클릭 실패: %s", exc)
        return False

    # ------------------------------------------------------------------
    def click_relative(self, window: Any, point_key: str) -> bool:
        """보정 좌표(창 기준 상대 비율)를 사용한 최후의 클릭 수단."""
        point = self.coordinates.get(point_key)
        if not point or not backend_available():
            return False
        try:
            ratio_x, ratio_y = float(point[0]), float(point[1])
            left, top, right, bottom = element_rect(window)
            x = int(left + (right - left) * ratio_x)
            y = int(top + (bottom - top) * ratio_y)
            uiautomation.Click(x, y)
            time.sleep(self.pause)
            logger.info("보정 좌표 클릭 사용: %s -> (%s, %s)", point_key, x, y)
            return True
        except Exception as exc:
            logger.warning("보정 좌표 클릭 실패: %s", exc)
            return False
