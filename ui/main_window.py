"""메인 화면.

상단  : NAVER WORKS / OpenAI 연결 상태 + 누적 통계
중앙  : 등록된 채팅방 목록 (Checkpoint, 신규/대기/실패 건수)
하단  : 실시간 수집 패널 (수집되는 메시지가 즉시 표시됨)

모든 장시간 작업은 백그라운드 스레드에서 실행되며, 오류가 나면 조용히 끝나지 않고
로그 + 하단 패널 + 팝업으로 반드시 표시된다.
"""

from __future__ import annotations

import traceback
from datetime import date as date_cls
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from data.models import CollectionResult
from ui.chatroom_dialog import ChatRoomDialog
from ui.live_panel import LivePanel
from ui.search_dialog import SearchDialog
from ui.settings_dialog import SettingsDialog
from ui.summary_dialog import SummaryDialog
from ui.tasks_dialog import TasksDialog
from ui.workers import SimpleWorker, TaskWorker
from utils.logger import get_logger

logger = get_logger(__name__)

ROOM_COLUMNS = [
    "사용", "채팅방", "부서", "공정", "시작 위치",
    "마지막 처리(Checkpoint)", "최근 확인", "누적", "번역대기", "실패",
]


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.context = context
        self._worker: TaskWorker | SimpleWorker | None = None
        self.setWindowTitle(
            f"{context.settings.get('app.name', 'NAVER WORKS Message Translator')} "
            f"v{context.settings.get('app.version', '0.1.0')}"
        )
        self.resize(1400, 900)

        self._build_ui()
        self.refresh_status()
        self.refresh_rooms()

        # 상태 자동 갱신
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(
            max(5, int(context.settings.get("ui.status_refresh_sec", 20))) * 1000
        )
        self._status_timer.timeout.connect(self.refresh_status)
        self._status_timer.start()

        # 자동 순회 수집
        self._auto_timer = QTimer(self)
        self._auto_timer.timeout.connect(self._auto_cycle_tick)
        self._apply_auto_cycle()

        if self.context.dummy_mode:
            self.live_panel.append_log(
                "테스트 모드(Dummy)로 실행 중입니다. sample_data/messages.json 을 사용합니다.",
                "warning",
            )

    # ------------------------------------------------------------------
    # UI 구성
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        layout.addWidget(self._build_status_panel())
        layout.addWidget(self._build_button_bar())

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self._build_room_panel())

        self.live_panel = LivePanel()
        self.live_panel.cancel_requested.connect(self._cancel_worker)
        splitter.addWidget(self.live_panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([320, 460])
        layout.addWidget(splitter, 1)

        self.setCentralWidget(central)
        self.statusBar().showMessage("준비되었습니다.")
        self._build_menu()

    def _build_menu(self) -> None:
        menu = self.menuBar()

        file_menu = menu.addMenu("파일(&F)")
        for label, handler in (
            ("CSV Export", self.export_csv),
            ("Excel Export", self.export_excel),
        ):
            action = QAction(label, self)
            action.triggered.connect(handler)
            file_menu.addAction(action)
        file_menu.addSeparator()
        quit_action = QAction("종료", self)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        tools_menu = menu.addMenu("도구(&T)")
        for label, handler in (
            ("미처리(대기/실패) 재시도", self.retry_pending),
            ("NAVER WORKS UI 구조 검사", self.inspect_ui),
            ("Checkpoint 초기화(선택 채팅방)", self.reset_checkpoint),
            ("Checkpoint 를 DB 기준으로 복구", self.rebuild_checkpoint),
        ):
            action = QAction(label, self)
            action.triggered.connect(handler)
            tools_menu.addAction(action)

        retranslate_menu = menu.addMenu("재번역(&R)")
        for label, handler in (
            ("선택 날짜 재번역", self.retranslate_date),
            ("기간 재번역", self.retranslate_period),
            ("전체 재번역 (주의)", self.retranslate_all),
        ):
            action = QAction(label, self)
            action.triggered.connect(handler)
            retranslate_menu.addAction(action)

        help_menu = menu.addMenu("도움말(&H)")
        about_action = QAction("정보", self)
        about_action.triggered.connect(self._show_about)
        help_menu.addAction(about_action)

    # -- 상태 패널 --------------------------------------------------------
    def _build_status_panel(self) -> QWidget:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        grid = QGridLayout(frame)
        grid.setContentsMargins(10, 8, 10, 8)

        bold = QFont()
        bold.setBold(True)

        self.nw_status_label = QLabel("NAVER WORKS 상태: 확인 중...")
        self.nw_status_label.setFont(bold)
        grid.addWidget(self.nw_status_label, 0, 0, 1, 2)

        self.api_status_label = QLabel("OpenAI API 상태: 확인 중...")
        grid.addWidget(self.api_status_label, 0, 2, 1, 2)

        self.nw_detail_label = QLabel("")
        self.nw_detail_label.setStyleSheet("color:#666; font-size:11px;")
        self.nw_detail_label.setWordWrap(True)
        grid.addWidget(self.nw_detail_label, 1, 0, 1, 4)

        self.stats_label = QLabel("")
        grid.addWidget(self.stats_label, 2, 0, 1, 3)

        self.usage_label = QLabel("")
        self.usage_label.setStyleSheet("color:#666; font-size:11px;")
        grid.addWidget(self.usage_label, 2, 3, 1, 1, Qt.AlignmentFlag.AlignRight)

        refresh_button = QPushButton("상태 새로고침")
        refresh_button.clicked.connect(self.refresh_status)
        grid.addWidget(refresh_button, 0, 4)

        self.auto_check = QCheckBox("자동 순회 수집")
        self.auto_check.setChecked(bool(self.context.settings.get("app.auto_cycle_enabled", False)))
        self.auto_check.toggled.connect(self._toggle_auto_cycle)
        grid.addWidget(self.auto_check, 1, 4)

        return frame

    # -- 버튼 바 ----------------------------------------------------------
    def _build_button_bar(self) -> QWidget:
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)

        buttons = [
            ("채팅방 등록", self.add_chatroom, ""),
            ("신규 메시지 수집", lambda: self.start_collection(translate=False), "#1E2761"),
            ("수집 + 번역", lambda: self.start_collection(translate=True), "#1E2761"),
            ("오늘 업무 요약", self.show_summary, ""),
            ("전체 대화 검색", self.show_search, ""),
            ("미완료 업무", self.show_tasks, ""),
            ("Excel Export", self.export_excel, ""),
            ("설정", self.show_settings, ""),
            ("로그 보기", self.show_logs, ""),
        ]
        for label, handler, color in buttons:
            button = QPushButton(label)
            button.setMinimumHeight(34)
            button.clicked.connect(handler)
            if color:
                button.setStyleSheet(
                    f"background-color:{color}; color:white; font-weight:bold; border-radius:4px;"
                )
            row.addWidget(button)
            if label == "수집 + 번역":
                self.collect_translate_button = button
        row.addStretch(1)
        return container

    # -- 채팅방 목록 ------------------------------------------------------
    def _build_room_panel(self) -> QWidget:
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)

        header = QHBoxLayout()
        title = QLabel("등록된 채팅방")
        font = QFont()
        font.setBold(True)
        title.setFont(font)
        header.addWidget(title)
        header.addStretch(1)

        for label, handler in (
            ("선택 채팅방만 수집", self.collect_selected),
            ("수정", self.edit_chatroom),
            ("등록 해제", self.remove_chatroom),
            ("새로고침", self.refresh_rooms),
        ):
            button = QPushButton(label)
            button.clicked.connect(handler)
            header.addWidget(button)
        layout.addLayout(header)

        self.room_table = QTableWidget(0, len(ROOM_COLUMNS))
        self.room_table.setHorizontalHeaderLabels(ROOM_COLUMNS)
        self.room_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.room_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.room_table.verticalHeader().setVisible(False)
        self.room_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.room_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.room_table.customContextMenuRequested.connect(self._room_context_menu)
        self.room_table.doubleClicked.connect(self.edit_chatroom)
        layout.addWidget(self.room_table)
        return container

    # ------------------------------------------------------------------
    # 상태 갱신
    # ------------------------------------------------------------------
    def refresh_status(self) -> None:
        try:
            snapshot = self.context.status()
        except Exception as exc:
            logger.exception("상태 조회 실패")
            self.nw_status_label.setText("상태 조회 실패")
            self.nw_detail_label.setText(str(exc))
            return

        connection = snapshot.connection
        self.nw_status_label.setText(connection.display_text)
        self.nw_status_label.setStyleSheet(f"color:{connection.color}; font-weight:bold;")
        self.nw_detail_label.setText(connection.detail)

        self.api_status_label.setText(snapshot.api_status)
        self.api_status_label.setStyleSheet(
            "color:#1b7f37;" if "준비됨" in snapshot.api_status else "color:#b3261e;"
        )

        stats = snapshot.stats
        self.stats_label.setText(
            f"누적 {stats['total']:,}건 · 오늘 {stats['today']:,}건 · "
            f"번역대기 {stats['translation_pending']:,} · 번역실패 {stats['translation_failed']:,} · "
            f"분석대기 {stats['analysis_pending']:,} · 미완료 업무 {stats['open_tasks']:,}"
        )
        self.usage_label.setText(snapshot.usage)

    def refresh_rooms(self) -> None:
        try:
            rows = self.context.rooms.summary_rows()
        except Exception as exc:
            logger.exception("채팅방 목록 조회 실패")
            QMessageBox.critical(self, "오류", f"채팅방 목록을 불러오지 못했습니다.\n{exc}")
            return

        self.room_table.setRowCount(0)
        for data in rows:
            row = self.room_table.rowCount()
            self.room_table.insertRow(row)
            values = [
                "O" if data["enabled"] else "-",
                data["name"],
                data["department"],
                data["process"],
                f"{data['start_mode']} {data['start_datetime']}".strip(),
                data["checkpoint"] or "(없음 - 최초 수집)",
                data["last_checked_at"],
                f"{data['total']:,}",
                f"{data['pending']:,}",
                f"{data['failed']:,}",
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, data["id"])
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if not data["enabled"]:
                    item.setForeground(QColor("#999999"))
                if column == 9 and data["failed"]:
                    item.setBackground(QColor("#ffd6d6"))
                self.room_table.setItem(row, column, item)

    # ------------------------------------------------------------------
    # 채팅방 관리
    # ------------------------------------------------------------------
    def _selected_room_id(self) -> int | None:
        rows = self.room_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.room_table.item(rows[0].row(), 0)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return int(value) if isinstance(value, int) else None

    def add_chatroom(self) -> None:
        dialog = ChatRoomDialog(self.context.rooms, parent=self)
        if dialog.exec():
            self.refresh_rooms()
            self.live_panel.append_log("채팅방을 등록했습니다.")

    def edit_chatroom(self) -> None:
        room_id = self._selected_room_id()
        if room_id is None:
            QMessageBox.information(self, "확인", "수정할 채팅방을 선택하세요.")
            return
        room = self.context.rooms.get(room_id)
        if room is None:
            return
        dialog = ChatRoomDialog(self.context.rooms, room, parent=self)
        if dialog.exec():
            self.refresh_rooms()

    def remove_chatroom(self) -> None:
        room_id = self._selected_room_id()
        if room_id is None:
            QMessageBox.information(self, "확인", "등록 해제할 채팅방을 선택하세요.")
            return
        room = self.context.rooms.get(room_id)
        answer = QMessageBox.question(
            self,
            "등록 해제",
            f"'{room.name if room else room_id}' 채팅방 등록을 해제할까요?\n"
            "이미 수집된 메시지 원문은 삭제되지 않습니다.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.context.rooms.unregister(room_id)
            self.refresh_rooms()

    def _room_context_menu(self, position) -> None:
        room_id = self._selected_room_id()
        if room_id is None:
            return
        menu = QMenu(self)
        actions = [
            ("이 채팅방만 수집 + 번역", lambda: self.collect_selected(translate=True)),
            ("이 채팅방만 수집(번역 없음)", lambda: self.collect_selected(translate=False)),
            (None, None),
            ("사용 / 사용 안 함 전환", self._toggle_room_enabled),
            ("채팅방 수정", self.edit_chatroom),
            (None, None),
            ("Checkpoint 초기화", self.reset_checkpoint),
            ("Checkpoint 를 DB 기준으로 복구", self.rebuild_checkpoint),
            ("특정 날짜부터 다시 수집", self.set_checkpoint_datetime),
        ]
        for label, handler in actions:
            if label is None:
                menu.addSeparator()
                continue
            action = QAction(label, self)
            action.triggered.connect(handler)
            menu.addAction(action)
        menu.exec(self.room_table.viewport().mapToGlobal(position))

    def _toggle_room_enabled(self) -> None:
        room_id = self._selected_room_id()
        if room_id is None:
            return
        room = self.context.rooms.get(room_id)
        if room is None:
            return
        self.context.rooms.set_enabled(room_id, not room.enabled)
        self.refresh_rooms()

    # ------------------------------------------------------------------
    # Checkpoint 관리
    # ------------------------------------------------------------------
    def reset_checkpoint(self) -> None:
        room_id = self._selected_room_id()
        if room_id is None:
            QMessageBox.information(self, "확인", "채팅방을 선택하세요.")
            return
        room = self.context.rooms.get(room_id)
        if room is None:
            return
        answer = QMessageBox.question(
            self,
            "Checkpoint 초기화",
            f"'{room.name}' 의 마지막 처리 지점을 삭제할까요?\n"
            "다음 수집 시 시작 위치 기준으로 다시 탐색합니다.\n"
            "(이미 저장된 메시지는 Hash 중복 검사로 재번역되지 않습니다.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.context.checkpoints.reset(room)
            self.refresh_rooms()
            self.live_panel.append_log(f"[{room.name}] Checkpoint 를 초기화했습니다.", "warning")

    def rebuild_checkpoint(self) -> None:
        room_id = self._selected_room_id()
        if room_id is None:
            QMessageBox.information(self, "확인", "채팅방을 선택하세요.")
            return
        room = self.context.rooms.get(room_id)
        if room is None:
            return
        checkpoint = self.context.checkpoints.rebuild_from_db(room)
        if checkpoint is None:
            QMessageBox.information(self, "확인", "DB 에 저장된 메시지가 없습니다.")
            return
        self.refresh_rooms()
        self.live_panel.append_log(
            f"[{room.name}] Checkpoint 를 DB 기준으로 복구했습니다 ({checkpoint.last_datetime})."
        )

    def set_checkpoint_datetime(self) -> None:
        room_id = self._selected_room_id()
        if room_id is None:
            QMessageBox.information(self, "확인", "채팅방을 선택하세요.")
            return
        room = self.context.rooms.get(room_id)
        if room is None:
            return
        text, ok = QInputDialog.getText(
            self,
            "특정 날짜부터 다시 수집",
            "이 시각 이후의 메시지를 신규로 간주합니다.\n형식: YYYY-MM-DD HH:MM",
            text=date_cls.today().strftime("%Y-%m-%d 00:00"),
        )
        if not ok or not text.strip():
            return
        self.context.checkpoints.set_manual_datetime(room, text.strip())
        self.refresh_rooms()
        self.live_panel.append_log(f"[{room.name}] Checkpoint 를 {text.strip()} 로 설정했습니다.")

    # ------------------------------------------------------------------
    # 수집 실행
    # ------------------------------------------------------------------
    def start_collection(self, translate: bool = True) -> None:
        rooms = self.context.db.list_chat_rooms(enabled_only=True)
        if not rooms:
            QMessageBox.information(
                self, "확인", "등록된 채팅방이 없습니다.\n[채팅방 등록] 에서 먼저 추가하세요."
            )
            return
        self._run_collection(rooms, translate)

    def collect_selected(self, translate: bool = True) -> None:
        room_id = self._selected_room_id()
        if room_id is None:
            QMessageBox.information(self, "확인", "채팅방을 선택하세요.")
            return
        room = self.context.rooms.get(room_id)
        if room is None:
            return
        self._run_collection([room], translate)

    def _run_collection(self, rooms: list, translate: bool) -> None:
        if not self._ensure_idle():
            return

        if translate and not self.context.ai_client.has_key:
            answer = QMessageBox.question(
                self,
                "API Key 없음",
                "OpenAI API Key 가 설정되어 있지 않습니다.\n"
                "원문 수집만 진행할까요? (번역은 나중에 [미처리 재시도] 로 가능합니다)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            translate = False

        self.live_panel.focus_live_tab()
        self.live_panel.set_stage("수집을 시작합니다...")
        self.live_panel.append_log(
            f"수집 시작: 채팅방 {len(rooms)}개 / 번역 {'사용' if translate else '미사용'}"
        )
        if not self.context.dummy_mode:
            self.live_panel.append_log(
                "현재 자동 수집 중입니다. NAVER WORKS 창을 조작하지 마세요.", "warning"
            )

        worker = TaskWorker(
            "메시지 수집",
            self.context.collector.collect_rooms,
            rooms,
            translate,
            translate,  # analyze 도 번역과 동일하게 처리
            parent=self,
        )
        self._start_worker(worker, on_finished=self._on_collection_finished)

    def _on_collection_finished(self, results: Any) -> None:
        self.refresh_rooms()
        self.refresh_status()
        if not results:
            self.live_panel.set_stage("완료 - 처리할 내용이 없습니다.")
            return

        lines = []
        for result in results:
            if isinstance(result, CollectionResult):
                lines.append(result.summary_text())
        summary = "\n\n".join(lines)
        self.live_panel.append_result(summary)
        totals = {
            "new": sum(r.saved for r in results if isinstance(r, CollectionResult)),
            "dup": sum(r.duplicates for r in results if isinstance(r, CollectionResult)),
            "ok": sum(r.translated_ok for r in results if isinstance(r, CollectionResult)),
            "fail": sum(r.translated_fail for r in results if isinstance(r, CollectionResult)),
        }
        self.live_panel.set_stage(
            f"완료 - 새로 저장 {totals['new']}건 / 중복 {totals['dup']}건 / "
            f"번역 성공 {totals['ok']}건 / 실패 {totals['fail']}건"
        )
        self.statusBar().showMessage(
            f"수집 완료: 새로 저장 {totals['new']}건, 번역 성공 {totals['ok']}건", 10000
        )

    # ------------------------------------------------------------------
    def retry_pending(self) -> None:
        if not self._ensure_idle():
            return
        stats = self.context.db.stats()
        total = stats["translation_pending"] + stats["translation_failed"]
        if total == 0:
            QMessageBox.information(self, "확인", "다시 처리할 메시지가 없습니다.")
            return
        self.live_panel.focus_live_tab()
        self.live_panel.append_log(f"미처리 {total}건 재시도를 시작합니다.")
        worker = TaskWorker(
            "미처리 재시도", self.context.collector.retry_pending, None, 500, parent=self
        )
        self._start_worker(worker, on_finished=lambda _: (self.refresh_status(), self.refresh_rooms()))

    # ------------------------------------------------------------------
    # 재번역
    # ------------------------------------------------------------------
    def retranslate_date(self) -> None:
        text, ok = QInputDialog.getText(
            self, "선택 날짜 재번역", "날짜 (YYYY-MM-DD)",
            text=date_cls.today().strftime("%Y-%m-%d"),
        )
        if not ok or not text.strip():
            return
        self._confirm_retranslate(date_from=text.strip(), date_to=text.strip())

    def retranslate_period(self) -> None:
        start, ok = QInputDialog.getText(self, "기간 재번역", "시작 날짜 (YYYY-MM-DD)")
        if not ok or not start.strip():
            return
        end, ok = QInputDialog.getText(
            self, "기간 재번역", "종료 날짜 (YYYY-MM-DD)",
            text=date_cls.today().strftime("%Y-%m-%d"),
        )
        if not ok or not end.strip():
            return
        self._confirm_retranslate(date_from=start.strip(), date_to=end.strip())

    def retranslate_all(self) -> None:
        stats = self.context.db.stats()
        answer = QMessageBox.warning(
            self,
            "전체 재번역 확인",
            f"저장된 전체 메시지 {stats['total']:,}건을 다시 번역합니다.\n\n"
            "· OpenAI API 비용이 크게 발생합니다.\n"
            "· 시간이 오래 걸립니다.\n"
            "· 원문은 삭제되지 않습니다.\n\n"
            "정말 진행할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        confirm, ok = QInputDialog.getText(
            self, "최종 확인", "정말 전체를 재번역하려면 '전체재번역' 을 입력하세요."
        )
        if not ok or confirm.strip() != "전체재번역":
            QMessageBox.information(self, "취소", "전체 재번역을 취소했습니다.")
            return
        self._do_retranslate()

    def _confirm_retranslate(self, date_from: str = "", date_to: str = "") -> None:
        answer = QMessageBox.question(
            self,
            "재번역 확인",
            f"{date_from} ~ {date_to} 구간을 다시 번역 대기 상태로 되돌립니다.\n"
            "원문은 유지되며 API 비용이 발생합니다. 계속할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._do_retranslate(date_from, date_to)

    def _do_retranslate(self, date_from: str = "", date_to: str = "") -> None:
        count = self.context.db.reset_for_retranslation(
            date_from=date_from or None, date_to=date_to or None
        )
        self.refresh_status()
        self.refresh_rooms()
        self.live_panel.append_log(f"{count}건을 재번역 대기로 변경했습니다.", "warning")
        if count:
            answer = QMessageBox.question(
                self, "재번역", f"{count}건이 대기 상태입니다. 지금 번역을 실행할까요?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.retry_pending()

    # ------------------------------------------------------------------
    # 기타 화면
    # ------------------------------------------------------------------
    def show_summary(self) -> None:
        SummaryDialog(self.context, self).exec()

    def show_search(self) -> None:
        SearchDialog(self.context, self).exec()

    def show_tasks(self) -> None:
        TasksDialog(self.context, self).exec()

    def show_settings(self) -> None:
        dialog = SettingsDialog(self.context, self)
        if dialog.exec():
            self.refresh_status()
            self.refresh_rooms()
            self._apply_auto_cycle()
            self.live_panel.append_log("설정을 저장했습니다.")

    def show_logs(self) -> None:
        self.live_panel.focus_log_tab()
        self.statusBar().showMessage(f"로그 파일: {self.context.log_path}", 8000)

    def inspect_ui(self) -> None:
        """NAVER WORKS UI Automation 트리를 검사한다."""
        if not self._ensure_idle():
            return
        self.live_panel.focus_log_tab()
        self.live_panel.append_log("NAVER WORKS UI 구조를 검사합니다...")

        from naverworks.inspector import NaverWorksInspector

        def run() -> str:
            return NaverWorksInspector(self.context.settings).dump_text()

        worker = SimpleWorker("UI 구조 검사", run, parent=self)
        worker.signals.finished.connect(self._on_inspect_finished)
        worker.signals.failed.connect(self._on_worker_failed)
        self._worker = worker
        self.live_panel.set_busy(True)
        worker.start()

    def _on_inspect_finished(self, text: Any) -> None:
        self.live_panel.set_busy(False)
        self._worker = None
        content = str(text or "")
        for line in content.splitlines():
            self.live_panel.append_log(line)
        path = self.context.settings.path("log_file").parent / "ui_tree.txt"
        try:
            path.write_text(content, encoding="utf-8")
            self.live_panel.append_log(f"UI 트리를 저장했습니다: {path}")
        except OSError as exc:
            self.live_panel.append_log(f"UI 트리 저장 실패: {exc}", "warning")

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def export_csv(self) -> None:
        default = str(self.context.settings.path("csv_export"))
        path, _ = QFileDialog.getSaveFileName(self, "CSV Export", default, "CSV (*.csv)")
        if not path:
            return
        try:
            saved = self.context.export_csv(path)
        except Exception as exc:
            logger.exception("CSV Export 실패")
            QMessageBox.critical(self, "Export 실패", str(exc))
            return
        QMessageBox.information(self, "Export 완료", f"저장했습니다.\n{saved}")

    def export_excel(self) -> None:
        default = str(self.context.settings.path("excel_export"))
        path, _ = QFileDialog.getSaveFileName(self, "Excel Export", default, "Excel (*.xlsx)")
        if not path:
            return
        self.live_panel.append_log("Excel 파일을 만드는 중입니다...")
        try:
            saved = self.context.export_excel(path)
        except Exception as exc:
            logger.exception("Excel Export 실패")
            QMessageBox.critical(self, "Export 실패", str(exc))
            return
        if saved is None:
            QMessageBox.warning(
                self, "Export 실패",
                "Excel 파일을 저장하지 못했습니다.\n파일이 열려 있는지, openpyxl 이 설치되어 있는지 확인하세요.",
            )
            return
        QMessageBox.information(self, "Export 완료", f"저장했습니다.\n{saved}")

    # ------------------------------------------------------------------
    # 워커 관리
    # ------------------------------------------------------------------
    def _ensure_idle(self) -> bool:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(
                self, "진행 중", "이미 작업이 진행 중입니다.\n하단의 [중지] 로 멈출 수 있습니다."
            )
            return False
        return True

    def _start_worker(self, worker: TaskWorker, on_finished) -> None:
        worker.signals.event.connect(self.live_panel.handle_event)
        worker.signals.finished.connect(on_finished)
        worker.signals.finished.connect(lambda _: self._worker_done())
        worker.signals.failed.connect(self._on_worker_failed)
        worker.signals.cancelled.connect(self._on_worker_cancelled)
        self._worker = worker
        self.live_panel.set_busy(True)
        self._set_buttons_enabled(False)
        worker.start()

    def _worker_done(self) -> None:
        self.live_panel.set_busy(False)
        self._set_buttons_enabled(True)
        self._worker = None

    def _on_worker_failed(self, message: str, tb: str) -> None:
        self._worker_done()
        self.live_panel.append_log(f"작업 실패: {message}", "error")
        for line in tb.splitlines()[-15:]:
            self.live_panel.append_log(line, "error")
        self.live_panel.set_stage(f"오류: {message}", "error")
        QMessageBox.critical(
            self,
            "작업 실패",
            f"작업 중 오류가 발생했습니다.\n\n{message}\n\n"
            f"자세한 내용은 하단 [실행 로그] 탭과 로그 파일을 확인하세요.\n{self.context.log_path}",
        )

    def _on_worker_cancelled(self) -> None:
        self._worker_done()
        self.live_panel.set_stage("사용자 요청으로 중지했습니다.", "warning")
        self.refresh_rooms()
        self.refresh_status()

    def _cancel_worker(self) -> None:
        if isinstance(self._worker, TaskWorker) and self._worker.isRunning():
            self._worker.cancel()
            self.live_panel.append_log("중지를 요청했습니다. 현재 단계가 끝나면 멈춥니다.", "warning")

    def _set_buttons_enabled(self, enabled: bool) -> None:
        for button in self.findChildren(QPushButton):
            if button is self.live_panel.cancel_button or button is self.live_panel.clear_button:
                continue
            button.setEnabled(enabled)

    # ------------------------------------------------------------------
    # 자동 순회
    # ------------------------------------------------------------------
    def _apply_auto_cycle(self) -> None:
        enabled = bool(self.context.settings.get("app.auto_cycle_enabled", False))
        interval = max(1, int(self.context.settings.get("app.auto_cycle_interval_min", 15)))
        self.auto_check.blockSignals(True)
        self.auto_check.setChecked(enabled)
        self.auto_check.blockSignals(False)
        if enabled:
            self._auto_timer.start(interval * 60 * 1000)
            self.live_panel.append_log(f"자동 순회 수집이 켜졌습니다 ({interval}분 간격).")
        else:
            self._auto_timer.stop()

    def _toggle_auto_cycle(self, checked: bool) -> None:
        self.context.settings.set("app.auto_cycle_enabled", checked)
        try:
            self.context.settings.save()
        except OSError as exc:
            logger.warning("설정 저장 실패: %s", exc)
        self._apply_auto_cycle()

    def _auto_cycle_tick(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self.live_panel.append_log("자동 순회 수집을 시작합니다.")
        self.start_collection(translate=True)

    # ------------------------------------------------------------------
    def _show_about(self) -> None:
        QMessageBox.information(
            self,
            "정보",
            f"{self.context.settings.get('app.name')}\n"
            f"버전 {self.context.settings.get('app.version')}\n\n"
            "· NAVER WORKS 대화를 읽기 전용으로 수집/번역/분석합니다.\n"
            "· 메시지 전송, 삭제, 채팅방 나가기는 절대 수행하지 않습니다.\n"
            "· NAVER WORKS ID / Password 를 저장하지 않습니다.\n\n"
            f"DB: {self.context.db.path}\n"
            f"로그: {self.context.log_path}",
        )

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 규약
        if self._worker is not None and self._worker.isRunning():
            answer = QMessageBox.question(
                self,
                "종료 확인",
                "작업이 진행 중입니다. 정말 종료할까요?\n"
                "이미 저장된 원문과 Checkpoint 는 유지됩니다.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if isinstance(self._worker, TaskWorker):
                self._worker.cancel()
            self._worker.wait(3000)

        try:
            self.context.close()
        except Exception:
            logger.debug("종료 처리 중 오류\n%s", traceback.format_exc())
        logger.info("프로그램을 종료합니다.")
        event.accept()


def excepthook_message(exc_type, exc_value) -> str:
    return f"{exc_type.__name__}: {exc_value}"


def show_fatal_error(message: str, detail: str = "") -> None:
    """GUI 가 살아 있을 때 치명적 오류를 사용자에게 보여준다."""
    app = QApplication.instance()
    if app is None:
        print(message)
        print(detail)
        return
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle("예기치 않은 오류")
    box.setText(message)
    if detail:
        box.setDetailedText(detail)
    box.exec()
