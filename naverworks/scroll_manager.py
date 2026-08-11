"""메시지 영역 스크롤 제어.

무한정 스크롤하지 않는다. 목적은 "마지막 처리 메시지(Checkpoint)를 찾는 것" 뿐이며,
찾는 즉시 멈춘다. 못 찾으면 설정된 최대 횟수까지만 시도한다.
"""

from __future__ import annotations

import time
from typing import Any

from naverworks.uia_backend import backend_available, element_rect, uiautomation
from utils.config import Settings, load_settings
from utils.logger import get_logger

logger = get_logger(__name__)


class ScrollManager:
    """UI Automation ScrollPattern 우선, 실패 시 마우스 휠 사용."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        nw = self.settings.section("naverworks")
        self.pause = float(nw.get("scroll_pause_sec", 0.4))
        self.wheel_amount = int(nw.get("scroll_wheel_amount", 3))
        self.max_scroll_default = int(nw.get("max_scroll", 60))

    # ------------------------------------------------------------------
    def scroll_up(self, container: Any) -> bool:
        """위(과거 방향)로 한 단계 스크롤한다. 성공 여부를 돌려준다."""
        return self._scroll(container, direction=-1)

    def scroll_down(self, container: Any) -> bool:
        return self._scroll(container, direction=1)

    def scroll_to_bottom(self, container: Any, max_steps: int = 30) -> None:
        """가장 최근 메시지 위치로 이동한다."""
        for _ in range(max_steps):
            if not self._scroll(container, direction=1):
                break

    def _scroll(self, container: Any, direction: int) -> bool:
        if container is None or not backend_available():
            return False

        # 1) ScrollPattern (가장 안정적)
        try:
            pattern = container.GetScrollPattern()
            if pattern is not None and getattr(pattern, "VerticallyScrollable", False):
                percent = float(getattr(pattern, "VerticalScrollPercent", -1))
                amount = (
                    uiautomation.ScrollAmount.SmallDecrement
                    if direction < 0
                    else uiautomation.ScrollAmount.SmallIncrement
                )
                for _ in range(max(1, self.wheel_amount)):
                    pattern.Scroll(uiautomation.ScrollAmount.NoAmount, amount)
                time.sleep(self.pause)
                new_percent = float(getattr(pattern, "VerticalScrollPercent", -1))
                # 값이 변하지 않으면 끝에 도달한 것으로 본다
                if percent >= 0 and new_percent >= 0 and abs(new_percent - percent) < 0.01:
                    return False
                return True
        except Exception as exc:
            logger.debug("ScrollPattern 사용 불가, 마우스 휠로 대체: %s", exc)

        # 2) 마우스 휠 (컨테이너 중앙에 커서를 두고 회전)
        try:
            left, top, right, bottom = element_rect(container)
            if right <= left or bottom <= top:
                return False
            center_x = (left + right) // 2
            center_y = (top + bottom) // 2
            if direction < 0:
                uiautomation.WheelUp(self.wheel_amount, x=center_x, y=center_y)
            else:
                uiautomation.WheelDown(self.wheel_amount, x=center_x, y=center_y)
            time.sleep(self.pause)
            return True
        except Exception as exc:
            logger.warning("스크롤 실패: %s", exc)
            return False

    # ------------------------------------------------------------------
    def max_scroll_for(self, room_max_scroll: int = 0) -> int:
        """채팅방별 설정이 있으면 그 값을, 없으면 전역 설정을 쓴다."""
        return room_max_scroll if room_max_scroll > 0 else self.max_scroll_default
