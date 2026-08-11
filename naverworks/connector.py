"""NAVER WORKS 실행 / 로그인 상태 확인.

이 프로그램은 NAVER WORKS ID / Password 를 절대 입력하거나 저장하지 않는다.
사용자가 직접 로그인한 NAVER WORKS PC 앱을 '읽기 전용'으로 제어할 뿐이다.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from naverworks.uia_backend import (
    IS_WINDOWS,
    backend_available,
    backend_report,
    psutil,
    safe_attr,
    set_uia_timeout,
    uiautomation,
)
from utils.config import Settings, load_settings
from utils.logger import get_logger

logger = get_logger(__name__)


@dataclass
class ConnectionStatus:
    """GUI 에 그대로 표시할 수 있는 연결 상태."""

    running: bool = False
    logged_in: bool = False
    window_found: bool = False
    window_title: str = ""
    pid: int | None = None
    process_name: str = ""
    backend_ok: bool = False
    dummy_mode: bool = False
    detail: str = ""

    @property
    def display_text(self) -> str:
        if self.dummy_mode:
            return "NAVER WORKS 상태: 테스트 모드(Dummy)"
        if not self.running:
            return "NAVER WORKS 상태: 실행되지 않음"
        if not self.window_found:
            return "NAVER WORKS 상태: 실행 중 (창을 찾지 못함)"
        if not self.logged_in:
            return "NAVER WORKS 상태: 로그인 필요"
        return "NAVER WORKS 상태: 연결됨"

    @property
    def is_ready(self) -> bool:
        return self.dummy_mode or (self.running and self.window_found and self.logged_in)

    @property
    def color(self) -> str:
        if self.dummy_mode:
            return "#8a6d1f"
        return "#1b7f37" if self.is_ready else "#b3261e"


class NaverWorksConnector:
    """NAVER WORKS PC 앱 탐지 및 창 핸들 확보."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        nw = self.settings.section("naverworks")
        self.process_names = [str(p).lower() for p in nw.get("process_names", [])]
        self.title_patterns = [str(p) for p in nw.get("window_title_patterns", [])]
        self.login_hints = [str(p) for p in nw.get("login_required_hints", [])]
        self.connect_timeout = float(nw.get("connect_timeout_sec", 10))
        self._window: Any = None
        self._last_status = ConnectionStatus()
        set_uia_timeout(1.0)

    # ------------------------------------------------------------------
    @property
    def dummy_mode(self) -> bool:
        return bool(self.settings.get("app.dummy_mode", False))

    @property
    def window(self) -> Any:
        return self._window

    @property
    def last_status(self) -> ConnectionStatus:
        return self._last_status

    # ------------------------------------------------------------------
    def find_process(self) -> tuple[int | None, str]:
        """NAVER WORKS 프로세스를 찾는다."""
        if psutil is None:
            return None, ""
        try:
            for proc in psutil.process_iter(["pid", "name"]):
                name = str(proc.info.get("name") or "")
                if name.lower() in self.process_names:
                    return int(proc.info["pid"]), name
        except Exception as exc:
            logger.debug("프로세스 조회 실패: %s", exc)
        return None, ""

    def find_window(self) -> Any:
        """제목 패턴으로 NAVER WORKS 최상위 창을 찾는다."""
        if not backend_available():
            return None
        try:
            root = uiautomation.GetRootControl()
            for child in root.GetChildren():
                title = str(safe_attr(child, "Name", "") or "")
                if not title:
                    continue
                for pattern in self.title_patterns:
                    if pattern.lower() in title.lower():
                        return child
        except Exception as exc:
            logger.debug("창 탐색 실패: %s", exc)
        return None

    def _detect_login(self, window: Any) -> tuple[bool, str]:
        """로그인 화면이 떠 있는지 판정한다.

        로그인 창에서만 보이는 문구(로그인/Sign in 등)와 입력 필드가 있으면
        '로그인 필요' 로 본다.
        """
        if window is None:
            return False, "창을 찾지 못했습니다."
        try:
            texts: list[str] = []
            edit_count = 0
            for child in window.GetChildren():
                texts.append(str(safe_attr(child, "Name", "") or ""))
                for grandchild in child.GetChildren():
                    texts.append(str(safe_attr(grandchild, "Name", "") or ""))
                    if str(safe_attr(grandchild, "ControlTypeName", "")) == "EditControl":
                        edit_count += 1
            blob = " ".join(texts)
            hint_hit = any(hint.lower() in blob.lower() for hint in self.login_hints)
            if hint_hit and edit_count >= 1:
                return False, "로그인 화면으로 보입니다. NAVER WORKS 에 직접 로그인해 주세요."
            return True, ""
        except Exception as exc:
            # 판정 실패 시에는 '로그인됨' 으로 간주하고 진행한다(오탐으로 막지 않기 위함)
            logger.debug("로그인 상태 판정 실패: %s", exc)
            return True, ""

    # ------------------------------------------------------------------
    def check(self) -> ConnectionStatus:
        """현재 연결 상태를 확인한다. GUI 상태 표시에 사용."""
        if self.dummy_mode:
            status = ConnectionStatus(
                running=True, logged_in=True, window_found=True,
                window_title="(Dummy Mode)", backend_ok=backend_available(),
                dummy_mode=True,
                detail="sample_data/messages.json 을 사용하는 테스트 모드입니다.",
            )
            self._last_status = status
            return status

        status = ConnectionStatus(backend_ok=backend_available())

        if not IS_WINDOWS:
            status.detail = (
                "Windows 가 아니므로 NAVER WORKS 제어를 사용할 수 없습니다. "
                "설정에서 테스트 모드(Dummy)를 켜세요."
            )
            self._last_status = status
            return status

        if not status.backend_ok:
            report = backend_report()
            status.detail = (
                "UI Automation 라이브러리를 사용할 수 없습니다: "
                f"uiautomation={report['uiautomation']} / pywinauto={report['pywinauto']}"
            )

        pid, proc_name = self.find_process()
        status.pid = pid
        status.process_name = proc_name
        status.running = pid is not None

        if not status.running:
            status.detail = status.detail or "NAVER WORKS PC 앱을 실행하고 로그인해 주세요."
            self._last_status = status
            return status

        window = self.find_window()
        self._window = window
        status.window_found = window is not None
        if window is not None:
            status.window_title = str(safe_attr(window, "Name", "") or "")
            logged_in, detail = self._detect_login(window)
            status.logged_in = logged_in
            status.detail = detail or status.detail
        else:
            status.detail = status.detail or (
                "프로세스는 실행 중이지만 창을 찾지 못했습니다. "
                "NAVER WORKS 창이 최소화되어 있거나 트레이에 있을 수 있습니다."
            )

        self._last_status = status
        return status

    # ------------------------------------------------------------------
    def ensure_window(self, activate: bool = True) -> Any:
        """수집 직전에 창을 확보한다. 필요하면 활성화한다."""
        if self.dummy_mode:
            return None
        deadline = time.time() + self.connect_timeout
        window = self._window or self.find_window()
        while window is None and time.time() < deadline:
            time.sleep(0.5)
            window = self.find_window()
        if window is None:
            raise RuntimeError(
                "NAVER WORKS 창을 찾지 못했습니다. 프로그램이 실행/로그인되어 있는지 확인하세요."
            )
        self._window = window
        if activate:
            self.activate(window)
        return window

    def activate(self, window: Any = None) -> bool:
        """창을 최상단으로 올린다(읽기 위해 필요한 최소한의 조작)."""
        window = window or self._window
        if window is None or not backend_available():
            return False
        try:
            if safe_attr(window, "IsMinimize", False):
                window.Restore()
            window.SetActive()
            window.SetTopmost(False)
            time.sleep(float(self.settings.get("naverworks.action_pause_sec", 0.35)))
            return True
        except Exception as exc:
            logger.warning("창 활성화 실패: %s", exc)
            return False

    def diagnostics(self) -> dict[str, str]:
        report = backend_report()
        status = self.check()
        report.update(
            {
                "dummy_mode": str(self.dummy_mode),
                "running": str(status.running),
                "window_found": str(status.window_found),
                "window_title": status.window_title,
                "logged_in": str(status.logged_in),
                "detail": status.detail,
            }
        )
        return report
