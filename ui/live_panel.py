"""하단 실시간 패널.

수집이 진행되는 동안 무슨 일이 벌어지는지 즉시 볼 수 있어야 한다.

탭 구성
    1) 실시간 수집 : 메시지가 저장되는 즉시 한 행씩 추가되고,
                     번역/분석이 끝나면 같은 행이 갱신된다.
    2) 실행 로그   : logs/app.log 로 나가는 내용을 실시간으로 표시.
    3) 결과 요약   : 채팅방별 수집 결과 리포트.

상단에는 현재 단계 / 진행률 / 중지 버튼이 있다.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from utils.logger import drain_log_queue
from utils.progress import (
    EVENT_LOG,
    EVENT_MESSAGE,
    EVENT_MESSAGE_UPDATE,
    EVENT_PROGRESS,
    EVENT_RESULT,
    EVENT_ROOM,
    EVENT_STAGE,
)

COLUMNS = ["시간", "채팅방", "발신자", "원문", "한국어 번역", "중요도", "상태"]
COLUMN_WIDTHS = [130, 110, 110, 380, 380, 80, 110]

_IMPORTANCE_COLORS = {
    "Critical": QColor("#ffd6d6"),
    "High": QColor("#fff2cc"),
}

_LEVEL_COLORS = {
    "error": "#b3261e",
    "warning": "#8a6d1f",
    "info": "#333333",
}

#: 표에 유지할 최대 행 수 (메모리 보호)
_MAX_ROWS = 3000
_MAX_LOG_BLOCKS = 4000


class LivePanel(QWidget):
    """실시간 수집 현황 패널."""

    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._row_by_id: dict[int, int] = {}
        self._row_by_hash: dict[str, int] = {}
        self._scanned = 0
        self._saved = 0
        self._translated = 0
        self._failed = 0
        self._build_ui()

        # 로그 큐를 주기적으로 비워 실시간 표시
        self._log_timer = QTimer(self)
        self._log_timer.setInterval(400)
        self._log_timer.timeout.connect(self._drain_logs)
        self._log_timer.start()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 6)
        layout.setSpacing(4)

        # -- 상단 상태 줄 -------------------------------------------------
        status_row = QHBoxLayout()
        self.stage_label = QLabel("대기 중")
        font = QFont()
        font.setBold(True)
        self.stage_label.setFont(font)
        status_row.addWidget(self.stage_label, 3)

        self.counter_label = QLabel("수집 0 · 번역 0 · 실패 0")
        status_row.addWidget(self.counter_label, 2)

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setFixedHeight(18)
        status_row.addWidget(self.progress, 3)

        self.autoscroll_check = QCheckBox("자동 스크롤")
        self.autoscroll_check.setChecked(True)
        status_row.addWidget(self.autoscroll_check)

        self.cancel_button = QPushButton("중지")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        status_row.addWidget(self.cancel_button)

        self.clear_button = QPushButton("지우기")
        self.clear_button.clicked.connect(self.clear)
        status_row.addWidget(self.clear_button)

        layout.addLayout(status_row)

        # -- 탭 -----------------------------------------------------------
        self.tabs = QTabWidget()

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        for idx, width in enumerate(COLUMN_WIDTHS):
            self.table.setColumnWidth(idx, width)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.table, "실시간 수집")

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(_MAX_LOG_BLOCKS)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        log_font = QFont("Consolas")
        log_font.setStyleHint(QFont.StyleHint.Monospace)
        log_font.setPointSize(9)
        self.log_view.setFont(log_font)
        self.tabs.addTab(self.log_view, "실행 로그")

        self.result_view = QPlainTextEdit()
        self.result_view.setReadOnly(True)
        self.result_view.setFont(log_font)
        self.tabs.addTab(self.result_view, "결과 요약")

        layout.addWidget(self.tabs)

    # ------------------------------------------------------------------
    # 워커 이벤트 처리
    # ------------------------------------------------------------------
    def handle_event(self, event: str, payload: dict[str, Any]) -> None:
        """TaskWorker.signals.event 에 연결한다."""
        if event == EVENT_MESSAGE:
            self.add_message_row(payload)
        elif event == EVENT_MESSAGE_UPDATE:
            self.update_message_row(payload)
        elif event == EVENT_LOG:
            self.append_log(str(payload.get("message", "")), str(payload.get("level", "info")))
        elif event == EVENT_STAGE:
            detail = payload.get("detail", "")
            name = payload.get("name", "")
            self.set_stage(f"{name}{' · ' + detail if detail else ''}")
        elif event == EVENT_ROOM:
            self.set_stage(f"채팅방: {payload.get('room', '')} {payload.get('detail', '')}")
        elif event == EVENT_PROGRESS:
            self.set_progress(int(payload.get("current", 0)), int(payload.get("total", 0)),
                              str(payload.get("label", "")))
        elif event == EVENT_RESULT:
            self.append_result(str(payload.get("summary", "")))

    # ------------------------------------------------------------------
    def add_message_row(self, payload: dict[str, Any]) -> None:
        """메시지 1건을 표 맨 아래에 추가한다.

        화면에서 발견된 시점(탐색됨)에 먼저 추가되고, 저장/번역/분석이 끝나면
        같은 행이 갱신된다. 행 식별은 DB id 또는 메시지 hash 로 한다.
        """
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._register_row(payload, row)

        values = [
            str(payload.get("datetime", "") or payload.get("time", "")),
            str(payload.get("chat_room", "")),
            str(payload.get("sender", "")),
            _one_line(str(payload.get("original_text", ""))),
            _one_line(str(payload.get("korean_translation", ""))),
            str(payload.get("importance", "")),
            _status_label(payload) or "-",
        ]
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setToolTip(value)
            self.table.setItem(row, column, item)

        self._scanned += 1
        self._refresh_counters()
        self._trim_rows()
        if self.autoscroll_check.isChecked():
            self.table.scrollToBottom()

    def _register_row(self, payload: dict[str, Any], row: int) -> None:
        message_id = payload.get("id")
        if isinstance(message_id, int):
            self._row_by_id[message_id] = row
        message_hash = payload.get("hash")
        if isinstance(message_hash, str) and message_hash:
            self._row_by_hash[message_hash] = row

    def _find_row(self, payload: dict[str, Any]) -> int | None:
        message_id = payload.get("id")
        if isinstance(message_id, int):
            row = self._row_by_id.get(message_id)
            if row is not None:
                return row
        message_hash = payload.get("hash")
        if isinstance(message_hash, str) and message_hash:
            return self._row_by_hash.get(message_hash)
        return None

    def update_message_row(self, payload: dict[str, Any]) -> None:
        """저장/번역/분석 결과로 기존 행을 갱신한다."""
        row = self._find_row(payload)
        if row is None or row >= self.table.rowCount():
            # 표에 없던 메시지(재번역, 미처리 재시도 등)는 새 행으로 추가
            self.add_message_row(payload)
            return
        self._register_row(payload, row)

        if payload.get("stage") == "saved":
            self._saved += 1
        if payload.get("translation_status") == "failed":
            self._failed += 1

        translation = str(payload.get("korean_translation", "") or "")
        if translation:
            existing = self.table.item(row, 4)
            already_translated = bool(existing and existing.text().strip())
            self._set_cell(row, 4, _one_line(translation))
            if not already_translated:  # 분석 단계 갱신에서 중복 집계되지 않도록
                self._translated += 1

        importance = str(payload.get("importance", "") or "")
        if importance:
            self._set_cell(row, 5, importance)
            color = _IMPORTANCE_COLORS.get(importance)
            if color is not None:
                brush = QBrush(color)
                for column in range(self.table.columnCount()):
                    item = self.table.item(row, column)
                    if item is not None:
                        item.setBackground(brush)

        # 상태 정보가 없는 갱신(분석 결과만 채워진 경우)에는 기존 상태를 유지한다
        label = _status_label(payload)
        if label:
            self._set_cell(row, 6, label)
        self._refresh_counters()
        if self.autoscroll_check.isChecked():
            self.table.scrollToBottom()

    def _set_cell(self, row: int, column: int, value: str) -> None:
        item = self.table.item(row, column)
        if item is None:
            item = QTableWidgetItem()
            self.table.setItem(row, column, item)
        item.setText(value)
        item.setToolTip(value)

    def _trim_rows(self) -> None:
        while self.table.rowCount() > _MAX_ROWS:
            self.table.removeRow(0)
            self._row_by_id = {
                key: value - 1 for key, value in self._row_by_id.items() if value > 0
            }
            self._row_by_hash = {
                key: value - 1 for key, value in self._row_by_hash.items() if value > 0
            }

    # ------------------------------------------------------------------
    def append_log(self, message: str, level: str = "info") -> None:
        color = _LEVEL_COLORS.get(level, "#333333")
        self.log_view.appendHtml(
            f'<span style="color:{color}">{_escape(message)}</span>'
        )
        if self.autoscroll_check.isChecked():
            self.log_view.verticalScrollBar().setValue(
                self.log_view.verticalScrollBar().maximum()
            )
        if level in ("error", "warning"):
            self.set_stage(message, level)

    def _drain_logs(self) -> None:
        """logs/app.log 로 가는 내용을 그대로 실행 로그 탭에 표시."""
        lines = drain_log_queue(limit=200)
        if not lines:
            return
        for line in lines:
            level = "info"
            if "[ERROR]" in line or "[CRITICAL]" in line:
                level = "error"
            elif "[WARNING]" in line:
                level = "warning"
            color = _LEVEL_COLORS.get(level, "#333333")
            self.log_view.appendHtml(f'<span style="color:{color}">{_escape(line)}</span>')
        if self.autoscroll_check.isChecked():
            self.log_view.verticalScrollBar().setValue(
                self.log_view.verticalScrollBar().maximum()
            )

    def append_result(self, text: str) -> None:
        if not text:
            return
        self.result_view.appendPlainText(text)
        self.result_view.appendPlainText("-" * 50)
        self.tabs.setTabText(2, "결과 요약 ●")

    # ------------------------------------------------------------------
    def set_stage(self, text: str, level: str = "info") -> None:
        color = _LEVEL_COLORS.get(level, "#1a3d7c")
        self.stage_label.setText(text)
        self.stage_label.setStyleSheet(f"color: {color};")

    def set_progress(self, current: int, total: int, label: str = "") -> None:
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(min(current, total))
            self.progress.setFormat(f"{label} %v/%m" if label else "%v/%m")
        else:
            # 총 개수를 모를 때는 진행 중임을 숫자로만 표시
            self.progress.setRange(0, 0)
            self.progress.setFormat(f"{label} ({current})" if label else f"{current}")

    def set_busy(self, busy: bool) -> None:
        self.cancel_button.setEnabled(busy)
        if not busy:
            self.progress.setRange(0, 100)
            self.progress.setValue(100)
            self.progress.setFormat("대기")

    def mark_translated_failure(self, count: int = 1) -> None:
        self._failed += count
        self._refresh_counters()

    def _refresh_counters(self) -> None:
        self.counter_label.setText(
            f"탐색 {self._scanned} · 저장 {self._saved} · "
            f"번역 {self._translated} · 실패 {self._failed}"
        )

    # ------------------------------------------------------------------
    def clear(self) -> None:
        self.table.setRowCount(0)
        self._row_by_id.clear()
        self._row_by_hash.clear()
        self.log_view.clear()
        self.result_view.clear()
        self._scanned = self._saved = self._translated = self._failed = 0
        self._refresh_counters()
        self.set_stage("대기 중")
        self.tabs.setTabText(2, "결과 요약")

    def focus_live_tab(self) -> None:
        self.tabs.setCurrentIndex(0)

    def focus_log_tab(self) -> None:
        self.tabs.setCurrentIndex(1)


def _one_line(text: str, limit: int = 400) -> str:
    text = " ".join((text or "").split())
    return text[:limit]


def _escape(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _status_label(payload: dict[str, Any]) -> str:
    """행의 현재 처리 단계를 한 눈에 보여주는 문구."""
    stage = str(payload.get("stage", "") or "")
    analysis = str(payload.get("analysis_status", "") or "")
    translation = str(payload.get("translation_status", "") or "")
    if payload.get("korean_translation"):
        translation = "completed"

    if analysis == "completed":
        return "번역+분석 완료"
    if translation == "completed":
        return "번역 완료"
    if translation == "failed":
        return "번역 실패"
    if translation == "processing":
        return "번역 중"
    if stage == "duplicate":
        return "중복 (이미 저장됨)"
    if stage == "saved" or translation == "pending":
        return "저장됨"
    if stage == "scanned":
        return "탐색됨"
    return ""  # 상태를 알 수 없는 갱신 - 호출부가 기존 값을 유지한다
