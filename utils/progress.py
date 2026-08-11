"""진행 상황 보고 채널.

수집/번역은 시간이 오래 걸리므로, 진행 상황을 실시간으로 GUI 하단 패널에
흘려보내야 한다. 이 모듈은 그 통로를 정의한다.

    - ProgressReporter : 기본 구현(로그만 남김). 콘솔/테스트에서 사용.
    - Qt 워커는 이 클래스를 상속해 Signal 로 그대로 중계한다.

취소(cancel) 요청도 이 객체를 통해 전달한다.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from utils.logger import get_logger

logger = get_logger("progress")

# 실시간 패널에 보낼 이벤트 종류
EVENT_LOG = "log"
EVENT_STAGE = "stage"
EVENT_MESSAGE = "message"        # 메시지 1건 수집됨
EVENT_MESSAGE_UPDATE = "update"  # 번역/분석 결과가 채워짐
EVENT_PROGRESS = "progress"
EVENT_ROOM = "room"
EVENT_RESULT = "result"


class CancelledError(RuntimeError):
    """사용자가 중지를 요청했을 때 발생."""


class ProgressReporter:
    """진행 상황 보고 기본 구현."""

    def __init__(self, sink: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self._sink = sink
        self._cancel_event = threading.Event()

    # -- 보고 -------------------------------------------------------------
    def emit(self, event: str, payload: dict[str, Any]) -> None:
        if self._sink is not None:
            try:
                self._sink(event, payload)
            except Exception as exc:  # UI 오류가 수집을 중단시키면 안 된다
                logger.debug("진행 상황 전달 실패: %s", exc)

    def log(self, message: str, level: str = "info") -> None:
        getattr(logger, level, logger.info)(message)
        self.emit(EVENT_LOG, {"message": message, "level": level})

    def stage(self, name: str, detail: str = "") -> None:
        text = f"{name}{' - ' + detail if detail else ''}"
        logger.info("[단계] %s", text)
        self.emit(EVENT_STAGE, {"name": name, "detail": detail})

    def room(self, room_name: str, detail: str = "") -> None:
        self.emit(EVENT_ROOM, {"room": room_name, "detail": detail})

    def message_collected(self, payload: dict[str, Any]) -> None:
        """메시지 1건이 수집/저장되었을 때 즉시 호출 (하단 실시간 표에 추가됨)."""
        self.emit(EVENT_MESSAGE, payload)

    def message_updated(self, payload: dict[str, Any]) -> None:
        """번역/분석 결과가 채워졌을 때 호출 (기존 행을 갱신)."""
        self.emit(EVENT_MESSAGE_UPDATE, payload)

    def progress(self, current: int, total: int, label: str = "") -> None:
        self.emit(EVENT_PROGRESS, {"current": current, "total": total, "label": label})

    def result(self, payload: dict[str, Any]) -> None:
        self.emit(EVENT_RESULT, payload)

    # -- 취소 -------------------------------------------------------------
    def cancel(self) -> None:
        self._cancel_event.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise CancelledError("사용자가 작업을 중지했습니다.")

    def reset(self) -> None:
        self._cancel_event.clear()


#: 아무것도 하지 않는 기본 리포터 (인자로 넘기지 않았을 때 사용)
NULL_REPORTER = ProgressReporter()
