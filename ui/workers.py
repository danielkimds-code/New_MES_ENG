"""백그라운드 작업 스레드.

GUI 가 멈추지 않도록 수집/번역/요약을 별도 스레드에서 실행한다.

중요: 워커에서 발생한 예외는 절대 조용히 삼키지 않는다.
      failed 시그널로 메인 스레드에 전달해 화면과 로그에 모두 남긴다.
      (프로그램이 갑자기 꺼진 것처럼 보이는 상황을 막기 위함)
"""

from __future__ import annotations

import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal

from utils.logger import get_logger
from utils.progress import CancelledError, ProgressReporter

logger = get_logger(__name__)


class WorkerSignals(QObject):
    """워커 -> GUI 시그널 모음."""

    event = Signal(str, dict)      # 진행 상황 (log/stage/message/update/progress/result)
    finished = Signal(object)      # 정상 종료 (반환값)
    failed = Signal(str, str)      # 오류 메시지, traceback
    cancelled = Signal()
    started_task = Signal(str)     # 작업 이름


class TaskWorker(QThread):
    """콜러블 하나를 백그라운드에서 실행하는 워커.

    실행할 함수는 `reporter` 키워드 인자를 받아야 한다.
    """

    def __init__(
        self,
        name: str,
        func: Callable[..., Any],
        *args: Any,
        parent: QObject | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(parent)
        self.name = name
        self._func = func
        self._args = args
        self._kwargs = kwargs
        self.signals = WorkerSignals()
        self.reporter = ProgressReporter(sink=self._on_event)

    # ------------------------------------------------------------------
    def _on_event(self, event: str, payload: dict[str, Any]) -> None:
        # QThread 에서 emit 하면 Qt 가 알아서 메인 스레드 큐로 전달한다
        self.signals.event.emit(event, payload)

    def cancel(self) -> None:
        self.reporter.cancel()

    # ------------------------------------------------------------------
    def run(self) -> None:  # noqa: D102 - QThread 진입점
        self.signals.started_task.emit(self.name)
        try:
            result = self._func(*self._args, reporter=self.reporter, **self._kwargs)
            self.signals.finished.emit(result)
        except CancelledError:
            logger.warning("[%s] 사용자 요청으로 중지되었습니다.", self.name)
            self.signals.cancelled.emit()
        except Exception as exc:
            tb = traceback.format_exc()
            logger.error("[%s] 작업 중 오류: %s\n%s", self.name, exc, tb)
            self.signals.failed.emit(f"{type(exc).__name__}: {exc}", tb)


class SimpleWorker(QThread):
    """reporter 를 쓰지 않는 짧은 작업용 (Export, 요약 등)."""

    def __init__(
        self,
        name: str,
        func: Callable[..., Any],
        *args: Any,
        parent: QObject | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(parent)
        self.name = name
        self._func = func
        self._args = args
        self._kwargs = kwargs
        self.signals = WorkerSignals()

    def run(self) -> None:  # noqa: D102
        self.signals.started_task.emit(self.name)
        try:
            result = self._func(*self._args, **self._kwargs)
            self.signals.finished.emit(result)
        except Exception as exc:
            tb = traceback.format_exc()
            logger.error("[%s] 작업 중 오류: %s\n%s", self.name, exc, tb)
            self.signals.failed.emit(f"{type(exc).__name__}: {exc}", tb)
