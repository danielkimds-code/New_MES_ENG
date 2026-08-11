"""전체 대화 검색 다이얼로그.

두 가지 방식
    1) 조건 검색   : 날짜/채팅방/작성자/Model/Lot/공정/설비/Category/Importance/Keyword
    2) 자연어 검색 : "오늘 금도금 관련 문제 알려줘"

자연어 검색은 DB 에서 근거 메시지를 먼저 찾고 AI 가 정리한다.
결과 아래에는 반드시 근거 원문 메시지를 함께 보여준다.
"""

from __future__ import annotations

from datetime import date as date_cls
from datetime import timedelta

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from core.search import SearchCriteria
from data.models import CATEGORIES, IMPORTANCE_LEVELS, Message
from ui.workers import SimpleWorker

RESULT_COLUMNS = [
    "일시", "채팅방", "발신자", "원문", "한국어 번역", "Category", "중요도",
    "Model", "Lot", "설비", "Issue", "Action",
]


class SearchDialog(QDialog):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.setWindowTitle("전체 대화 검색")
        self.resize(1180, 760)
        self._results: list[Message] = []
        self._worker: SimpleWorker | None = None
        self._build_ui()
        self._load_filters()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_filter_tab(), "조건 검색")
        self.tabs.addTab(self._build_natural_tab(), "자연어 검색")
        layout.addWidget(self.tabs)

        splitter = QSplitter(Qt.Orientation.Vertical)

        self.answer_view = QPlainTextEdit()
        self.answer_view.setReadOnly(True)
        self.answer_view.setPlaceholderText("검색 결과 요약이 여기에 표시됩니다.")
        self.answer_view.setMinimumHeight(150)
        splitter.addWidget(self.answer_view)

        result_container = QWidget()
        result_layout = QVBoxLayout(result_container)
        result_layout.setContentsMargins(0, 0, 0, 0)
        self.count_label = QLabel("근거 원문 메시지: 0건")
        result_layout.addWidget(self.count_label)

        self.table = QTableWidget(0, len(RESULT_COLUMNS))
        self.table.setHorizontalHeaderLabels(RESULT_COLUMNS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        result_layout.addWidget(self.table)
        splitter.addWidget(result_container)
        splitter.setSizes([200, 500])
        layout.addWidget(splitter)

        button_row = QHBoxLayout()
        self.export_button = QPushButton("검색 결과 Excel 저장")
        self.export_button.clicked.connect(self._export)
        button_row.addWidget(self.export_button)
        self.retranslate_button = QPushButton("선택 메시지 재번역")
        self.retranslate_button.setToolTip("선택한 메시지를 다시 번역 대기 상태로 되돌립니다.")
        self.retranslate_button.clicked.connect(self._retranslate_selected)
        button_row.addWidget(self.retranslate_button)
        button_row.addStretch(1)
        close_button = QPushButton("닫기")
        close_button.clicked.connect(self.accept)
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

    # -- 조건 검색 탭 -----------------------------------------------------
    def _build_filter_tab(self) -> QWidget:
        widget = QWidget()
        grid = QGridLayout(widget)

        self.keyword_edit = QLineEdit()
        self.keyword_edit.setPlaceholderText("키워드 (원문/번역/Issue/Model/Lot 등)")
        self.keyword_edit.returnPressed.connect(self._run_filter_search)
        grid.addWidget(QLabel("키워드"), 0, 0)
        grid.addWidget(self.keyword_edit, 0, 1, 1, 3)

        self.use_date_check = QCheckBox("기간 사용")
        self.use_date_check.setChecked(True)
        grid.addWidget(self.use_date_check, 1, 0)

        self.date_from = QDateEdit(QDate.currentDate().addDays(-7))
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        grid.addWidget(self.date_from, 1, 1)

        self.date_to = QDateEdit(QDate.currentDate())
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        grid.addWidget(self.date_to, 1, 2)

        quick_row = QHBoxLayout()
        for label, days in (("오늘", 0), ("최근 3일", 2), ("최근 7일", 6), ("최근 30일", 29)):
            button = QPushButton(label)
            button.clicked.connect(lambda _=False, d=days: self._set_period(d))
            quick_row.addWidget(button)
        quick_container = QWidget()
        quick_container.setLayout(quick_row)
        grid.addWidget(quick_container, 1, 3)

        self.room_combo = QComboBox()
        grid.addWidget(QLabel("채팅방"), 2, 0)
        grid.addWidget(self.room_combo, 2, 1)

        self.sender_combo = QComboBox()
        self.sender_combo.setEditable(True)
        grid.addWidget(QLabel("작성자"), 2, 2)
        grid.addWidget(self.sender_combo, 2, 3)

        self.category_combo = QComboBox()
        self.category_combo.addItem("(전체)", "")
        for category in CATEGORIES:
            self.category_combo.addItem(category, category)
        grid.addWidget(QLabel("Category"), 3, 0)
        grid.addWidget(self.category_combo, 3, 1)

        self.importance_combo = QComboBox()
        self.importance_combo.addItem("(전체)", "")
        for level in IMPORTANCE_LEVELS:
            self.importance_combo.addItem(level, level)
        grid.addWidget(QLabel("중요도"), 3, 2)
        grid.addWidget(self.importance_combo, 3, 3)

        self.model_edit = QLineEdit()
        grid.addWidget(QLabel("Model"), 4, 0)
        grid.addWidget(self.model_edit, 4, 1)

        self.lot_edit = QLineEdit()
        grid.addWidget(QLabel("Lot"), 4, 2)
        grid.addWidget(self.lot_edit, 4, 3)

        self.equipment_edit = QLineEdit()
        grid.addWidget(QLabel("설비"), 5, 0)
        grid.addWidget(self.equipment_edit, 5, 1)

        self.process_edit = QLineEdit()
        grid.addWidget(QLabel("공정"), 5, 2)
        grid.addWidget(self.process_edit, 5, 3)

        search_button = QPushButton("검색")
        search_button.clicked.connect(self._run_filter_search)
        grid.addWidget(search_button, 6, 3)
        return widget

    # -- 자연어 탭 --------------------------------------------------------
    def _build_natural_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        self.question_edit = QLineEdit()
        self.question_edit.setPlaceholderText("예: 오늘 금도금 관련 문제 알려줘 / 최근 Ni 두께 NG 있었어?")
        self.question_edit.returnPressed.connect(self._run_natural_search)
        layout.addWidget(self.question_edit)

        examples = QHBoxLayout()
        for text in (
            "오늘 금도금 관련 문제 알려줘",
            "최근 Ni 두께 NG 있었어?",
            "지난 일주일 V2E에서 가장 많이 발생한 문제는?",
            "어제 설비 고장 내용 정리해줘",
        ):
            button = QPushButton(text)
            button.setStyleSheet("font-size:11px;")
            button.clicked.connect(lambda _=False, t=text: self.question_edit.setText(t))
            examples.addWidget(button)
        example_container = QWidget()
        example_container.setLayout(examples)
        layout.addWidget(example_container)

        row = QHBoxLayout()
        self.use_ai_check = QCheckBox("AI 로 정리 (끄면 DB 검색 결과만 표시)")
        self.use_ai_check.setChecked(True)
        row.addWidget(self.use_ai_check)
        row.addStretch(1)
        self.ask_button = QPushButton("검색")
        self.ask_button.clicked.connect(self._run_natural_search)
        row.addWidget(self.ask_button)
        layout.addLayout(row)

        note = QLabel(
            "AI 는 DB 에 저장된 메시지만 근거로 답합니다. 없는 내용은 만들어내지 않습니다."
        )
        note.setStyleSheet("color:#555; font-size:11px;")
        layout.addWidget(note)
        layout.addStretch(1)
        return widget

    # ------------------------------------------------------------------
    def _load_filters(self) -> None:
        self.room_combo.clear()
        self.room_combo.addItem("(전체)", None)
        for room in self.context.db.list_chat_rooms():
            self.room_combo.addItem(room.name, room.id)

        self.sender_combo.clear()
        self.sender_combo.addItem("")
        for sender in self.context.db.distinct_values("sender"):
            self.sender_combo.addItem(sender)

    def _set_period(self, days_back: int) -> None:
        self.use_date_check.setChecked(True)
        today = date_cls.today()
        start = today - timedelta(days=days_back)
        self.date_from.setDate(QDate(start.year, start.month, start.day))
        self.date_to.setDate(QDate(today.year, today.month, today.day))

    # ------------------------------------------------------------------
    def _run_filter_search(self) -> None:
        criteria = SearchCriteria(
            keyword=self.keyword_edit.text().strip(),
            chat_room_id=self.room_combo.currentData(),
            sender=self.sender_combo.currentText().strip(),
            category=self.category_combo.currentData() or "",
            importance=self.importance_combo.currentData() or "",
            model=self.model_edit.text().strip(),
            lot=self.lot_edit.text().strip(),
            equipment=self.equipment_edit.text().strip(),
            process=self.process_edit.text().strip(),
            limit=int(self.context.settings.get("ui.search_result_limit", 500)),
        )
        if self.use_date_check.isChecked():
            criteria.date_from = self.date_from.date().toString("yyyy-MM-dd")
            criteria.date_to = self.date_to.date().toString("yyyy-MM-dd")

        try:
            results = self.context.search.search(criteria)
        except Exception as exc:
            QMessageBox.critical(self, "검색 실패", str(exc))
            return

        self.answer_view.setPlainText(
            f"조건 검색 결과 {len(results)}건\n"
            f"기간: {criteria.date_from or '제한 없음'} ~ {criteria.date_to or '제한 없음'}"
        )
        self._show_results(results)

    # ------------------------------------------------------------------
    def _run_natural_search(self) -> None:
        question = self.question_edit.text().strip()
        if not question:
            QMessageBox.information(self, "확인", "질문을 입력하세요.")
            return
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "확인", "이전 검색이 진행 중입니다.")
            return

        self.ask_button.setEnabled(False)
        self.answer_view.setPlainText("검색 중입니다...")

        worker = SimpleWorker(
            "자연어 검색",
            self.context.search.natural_search,
            question,
            use_ai=self.use_ai_check.isChecked(),
            parent=self,
        )
        worker.signals.finished.connect(self._on_natural_finished)
        worker.signals.failed.connect(self._on_natural_failed)
        worker.finished.connect(lambda: self.ask_button.setEnabled(True))
        self._worker = worker
        worker.start()

    def _on_natural_finished(self, result) -> None:
        if result is None:
            return
        self.answer_view.setPlainText(result.to_text())
        self._show_results(result.messages)

    def _on_natural_failed(self, message: str, tb: str) -> None:
        self.answer_view.setPlainText(f"검색 실패: {message}")
        QMessageBox.critical(self, "검색 실패", f"{message}\n\n{tb[-1500:]}")

    # ------------------------------------------------------------------
    def _show_results(self, messages: list[Message]) -> None:
        self._results = list(messages)
        self.count_label.setText(f"근거 원문 메시지: {len(messages)}건")
        self.table.setRowCount(0)
        for msg in messages:
            row = self.table.rowCount()
            self.table.insertRow(row)
            values = [
                msg.datetime, msg.chat_room, msg.sender, msg.original_text,
                msg.korean_translation, msg.category, msg.importance,
                msg.model, msg.lot, msg.equipment, msg.issue, msg.action,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(" ".join(str(value or "").split()))
                item.setToolTip(str(value or ""))
                if column == 0 and msg.id is not None:
                    item.setData(Qt.ItemDataRole.UserRole, msg.id)
                self.table.setItem(row, column, item)

    # ------------------------------------------------------------------
    def _export(self) -> None:
        if not self._results:
            QMessageBox.information(self, "확인", "저장할 검색 결과가 없습니다.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "검색 결과 저장", "search_result.xlsx", "Excel (*.xlsx)"
        )
        if not path:
            return
        from data.excel_export import export_search_result

        saved = export_search_result(self._results, path)
        if saved:
            QMessageBox.information(self, "저장 완료", f"저장했습니다.\n{saved}")
        else:
            QMessageBox.warning(self, "저장 실패", "파일을 저장하지 못했습니다. 로그를 확인하세요.")

    def _selected_ids(self) -> list[int]:
        ids: list[int] = []
        for index in self.table.selectionModel().selectedRows():
            item = self.table.item(index.row(), 0)
            if item is None:
                continue
            value = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(value, int):
                ids.append(value)
        return ids

    def _retranslate_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, "확인", "재번역할 메시지를 선택하세요.")
            return
        answer = QMessageBox.question(
            self,
            "재번역 확인",
            f"선택한 {len(ids)}건을 다시 번역 대기 상태로 되돌립니다.\n"
            "원문은 그대로 유지되며, 다음 [수집 + 번역] 또는 [미처리 재시도] 시 번역됩니다.\n계속할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        count = self.context.db.reset_for_retranslation(message_ids=ids)
        QMessageBox.information(self, "완료", f"{count}건을 재번역 대기로 변경했습니다.")
