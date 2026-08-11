"""미완료 업무 목록 다이얼로그.

'확인 필요', '재검', 'Hold' 같은 표현이 포함된 메시지에서 자동으로 등록된
업무를 보여주고, 사용자가 상태를 Open / In Progress / Done 으로 바꿀 수 있다.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from data.models import TASK_STATUSES

COLUMNS = ["상태", "업무", "담당자", "기한", "채팅방", "중요도", "발생 시각"]


class TasksDialog(QDialog):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.setWindowTitle("미완료 업무")
        self.resize(1000, 620)
        self._build_ui()
        self.reload()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("상태"))
        self.status_filter = QComboBox()
        self.status_filter.addItem("미완료만", "open_only")
        self.status_filter.addItem("전체", "")
        for status in TASK_STATUSES:
            self.status_filter.addItem(status, status)
        self.status_filter.currentIndexChanged.connect(self.reload)
        filter_row.addWidget(self.status_filter)

        filter_row.addWidget(QLabel("채팅방"))
        self.room_filter = QComboBox()
        self.room_filter.addItem("(전체)", None)
        for room in self.context.db.list_chat_rooms():
            self.room_filter.addItem(room.name, room.id)
        self.room_filter.currentIndexChanged.connect(self.reload)
        filter_row.addWidget(self.room_filter)

        filter_row.addStretch(1)
        self.count_label = QLabel("0건")
        filter_row.addWidget(self.count_label)
        layout.addLayout(filter_row)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_detail)
        splitter.addWidget(self.table)

        self.detail_view = QPlainTextEdit()
        self.detail_view.setReadOnly(True)
        self.detail_view.setPlaceholderText("업무를 선택하면 근거 메시지가 표시됩니다.")
        splitter.addWidget(self.detail_view)
        splitter.setSizes([420, 180])
        layout.addWidget(splitter)

        button_row = QHBoxLayout()
        for status in TASK_STATUSES:
            button = QPushButton(f"{status} 로 변경")
            button.clicked.connect(lambda _=False, s=status: self._change_status(s))
            button_row.addWidget(button)
        button_row.addStretch(1)
        refresh_button = QPushButton("새로고침")
        refresh_button.clicked.connect(self.reload)
        button_row.addWidget(refresh_button)
        close_button = QPushButton("닫기")
        close_button.clicked.connect(self.accept)
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

    # ------------------------------------------------------------------
    def reload(self) -> None:
        mode = self.status_filter.currentData()
        room_id = self.room_filter.currentData()
        status = "" if mode in ("open_only", "") else str(mode)
        tasks = self.context.db.list_tasks(status=status, chat_room_id=room_id)
        if mode == "open_only":
            tasks = [t for t in tasks if t.status != "Done"]

        self.table.setRowCount(0)
        for task in tasks:
            row = self.table.rowCount()
            self.table.insertRow(row)
            values = [
                task.status, task.title, task.owner, task.due_date,
                task.chat_room, task.importance, task.source_datetime,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, task.id)
                    item.setData(Qt.ItemDataRole.UserRole + 1, task.message_id)
                if task.status == "Done":
                    item.setForeground(QColor("#888888"))
                elif task.importance in ("Critical", "High"):
                    item.setBackground(QColor("#fff2cc"))
                self.table.setItem(row, column, item)

        self.count_label.setText(f"{len(tasks)}건")
        self.detail_view.clear()

    # ------------------------------------------------------------------
    def _selected(self) -> tuple[int | None, int | None]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None, None
        item = self.table.item(rows[0].row(), 0)
        if item is None:
            return None, None
        return (
            item.data(Qt.ItemDataRole.UserRole),
            item.data(Qt.ItemDataRole.UserRole + 1),
        )

    def _show_detail(self) -> None:
        _, message_id = self._selected()
        if not isinstance(message_id, int):
            self.detail_view.clear()
            return
        msg = self.context.db.get_message(message_id)
        if msg is None:
            self.detail_view.setPlainText("근거 메시지를 찾지 못했습니다.")
            return
        lines = [
            f"[{msg.datetime}] {msg.chat_room} / {msg.sender}",
            "",
            f"원문: {msg.original_text}",
            f"번역: {msg.korean_translation}",
            f"업무 의미: {msg.business_meaning}",
            "",
            f"Model: {msg.model} | Lot: {msg.lot} | 설비: {msg.equipment} | 공정: {msg.process}",
            f"Issue: {msg.issue}",
            f"Action: {msg.action}",
            f"담당자: {msg.owner} | 기한: {msg.due_date} | 중요도: {msg.importance}",
        ]
        self.detail_view.setPlainText("\n".join(lines))

    def _change_status(self, status: str) -> None:
        task_id, _ = self._selected()
        if not isinstance(task_id, int):
            QMessageBox.information(self, "확인", "업무를 선택하세요.")
            return
        self.context.db.update_task_status(task_id, status)
        self.reload()
