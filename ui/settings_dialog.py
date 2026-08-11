"""설정 다이얼로그.

- OpenAI API Key 입력(화면에서는 항상 마스킹, Windows 자격 증명 관리자 우선 저장)
- 수집/번역 옵션
- 용어집 편집
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from utils.logger import mask_secret
from utils.secrets import clear_api_key, get_api_key, save_api_key


class SettingsDialog(QDialog):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.setWindowTitle("설정")
        self.setMinimumSize(680, 560)
        self._build_ui()
        self._load()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_api_tab(), "OpenAI API")
        self.tabs.addTab(self._build_collection_tab(), "수집 / 번역")
        self.tabs.addTab(self._build_glossary_tab(), "용어집")
        layout.addWidget(self.tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # -- API 탭 -----------------------------------------------------------
    def _build_api_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        form = QFormLayout()

        self.current_key_label = QLabel()
        form.addRow("현재 상태", self.current_key_label)

        key_row = QHBoxLayout()
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("sk-... (입력하지 않으면 기존 키를 유지합니다)")
        key_row.addWidget(self.key_edit)
        self.show_key_check = QCheckBox("표시")
        self.show_key_check.toggled.connect(
            lambda checked: self.key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        key_row.addWidget(self.show_key_check)
        key_container = QWidget()
        key_container.setLayout(key_row)
        form.addRow("API Key", key_container)

        self.use_keyring_check = QCheckBox("Windows 자격 증명 관리자에 저장 (권장)")
        self.use_keyring_check.setChecked(True)
        form.addRow("", self.use_keyring_check)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.addItems(["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1"])
        form.addRow("번역/분석 모델", self.model_combo)

        self.summary_model_combo = QComboBox()
        self.summary_model_combo.setEditable(True)
        self.summary_model_combo.addItems(["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1"])
        form.addRow("요약 모델", self.summary_model_combo)

        self.enable_translation_check = QCheckBox("번역 사용")
        self.enable_analysis_check = QCheckBox("업무 분석 사용")
        form.addRow("", self.enable_translation_check)
        form.addRow("", self.enable_analysis_check)

        layout.addLayout(form)

        button_row = QHBoxLayout()
        self.test_button = QPushButton("연결 테스트")
        self.test_button.clicked.connect(self._test_connection)
        button_row.addWidget(self.test_button)
        self.clear_key_button = QPushButton("저장된 키 삭제")
        self.clear_key_button.clicked.connect(self._clear_key)
        button_row.addWidget(self.clear_key_button)
        button_row.addStretch(1)
        layout.addLayout(button_row)

        note = QLabel(
            "· API Key 는 코드나 로그에 절대 기록되지 않습니다.\n"
            "· 저장 위치: Windows 자격 증명 관리자 또는 프로젝트 폴더의 .env\n"
            "· NAVER WORKS ID / Password 는 이 프로그램에 저장하지 않습니다."
        )
        note.setStyleSheet("color:#555; font-size:11px;")
        layout.addWidget(note)
        layout.addStretch(1)
        return widget

    # -- 수집 탭 ----------------------------------------------------------
    def _build_collection_tab(self) -> QWidget:
        widget = QWidget()
        form = QFormLayout(widget)

        self.dummy_check = QCheckBox("테스트 모드(Dummy) - 샘플 데이터로 동작")
        form.addRow("", self.dummy_check)

        self.context_spin = QSpinBox()
        self.context_spin.setRange(0, 50)
        form.addRow("문맥 참고 메시지 수", self.context_spin)

        self.batch_spin = QSpinBox()
        self.batch_spin.setRange(1, 50)
        form.addRow("번역 Batch 크기", self.batch_spin)

        self.max_scroll_spin = QSpinBox()
        self.max_scroll_spin.setRange(1, 500)
        form.addRow("최대 스크롤 횟수", self.max_scroll_spin)

        self.scroll_pause_spin = QSpinBox()
        self.scroll_pause_spin.setRange(50, 3000)
        self.scroll_pause_spin.setSuffix(" ms")
        form.addRow("스크롤 대기 시간", self.scroll_pause_spin)

        self.clipboard_check = QCheckBox("UI Automation 실패 시 클립보드 사용")
        form.addRow("", self.clipboard_check)

        self.ocr_check = QCheckBox("OCR 보조 사용 (마지막 수단)")
        form.addRow("", self.ocr_check)

        self.auto_cycle_check = QCheckBox("자동 순회 수집 사용")
        form.addRow("", self.auto_cycle_check)

        self.auto_interval_spin = QSpinBox()
        self.auto_interval_spin.setRange(1, 720)
        self.auto_interval_spin.setSuffix(" 분")
        form.addRow("자동 순회 간격", self.auto_interval_spin)

        note = QLabel(
            "· 이미 번역이 완료된 메시지는 어떤 설정에서도 다시 번역하지 않습니다.\n"
            "· 재번역이 필요하면 메인 화면의 [재번역] 기능을 사용하세요."
        )
        note.setStyleSheet("color:#555; font-size:11px;")
        form.addRow("", note)
        return widget

    # -- 용어집 탭 --------------------------------------------------------
    def _build_glossary_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        self.glossary_table = QTableWidget(0, 3)
        self.glossary_table.setHorizontalHeaderLabels(["용어", "한국어 의미", "설명"])
        self.glossary_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        layout.addWidget(self.glossary_table)

        row = QHBoxLayout()
        add_button = QPushButton("행 추가")
        add_button.clicked.connect(lambda: self.glossary_table.insertRow(self.glossary_table.rowCount()))
        row.addWidget(add_button)
        remove_button = QPushButton("선택 행 삭제")
        remove_button.clicked.connect(self._remove_glossary_row)
        row.addWidget(remove_button)
        row.addStretch(1)
        layout.addLayout(row)

        note = QLabel("제조 현장 용어를 추가하면 AI 번역이 해당 의미를 우선 사용합니다.")
        note.setStyleSheet("color:#555; font-size:11px;")
        layout.addWidget(note)
        return widget

    def _remove_glossary_row(self) -> None:
        row = self.glossary_table.currentRow()
        if row >= 0:
            self.glossary_table.removeRow(row)

    # ------------------------------------------------------------------
    def _load(self) -> None:
        settings = self.context.settings
        key, source = get_api_key()
        source_label = {"env": "환경 변수", "dotenv": ".env", "keyring": "자격 증명 관리자"}.get(
            source, "미설정"
        )
        self.current_key_label.setText(
            f"{mask_secret(key)} ({source_label})" if key else "설정되지 않음"
        )

        self.model_combo.setCurrentText(str(settings.get("ai.model", "gpt-4o-mini")))
        self.summary_model_combo.setCurrentText(str(settings.get("ai.summary_model", "gpt-4o-mini")))
        self.enable_translation_check.setChecked(bool(settings.get("ai.enable_translation", True)))
        self.enable_analysis_check.setChecked(bool(settings.get("ai.enable_analysis", True)))

        self.dummy_check.setChecked(bool(settings.get("app.dummy_mode", False)))
        self.context_spin.setValue(int(settings.get("collection.context_messages", 20)))
        self.batch_spin.setValue(int(settings.get("collection.translate_batch_size", 15)))
        self.max_scroll_spin.setValue(int(settings.get("naverworks.max_scroll", 60)))
        self.scroll_pause_spin.setValue(
            int(float(settings.get("naverworks.scroll_pause_sec", 0.4)) * 1000)
        )
        self.clipboard_check.setChecked(bool(settings.get("naverworks.use_clipboard_fallback", True)))
        self.ocr_check.setChecked(bool(settings.get("ocr.enabled", False)))
        self.auto_cycle_check.setChecked(bool(settings.get("app.auto_cycle_enabled", False)))
        self.auto_interval_spin.setValue(int(settings.get("app.auto_cycle_interval_min", 15)))

        self.glossary_table.setRowCount(0)
        for term in self.context.glossary.terms:
            row = self.glossary_table.rowCount()
            self.glossary_table.insertRow(row)
            self.glossary_table.setItem(row, 0, QTableWidgetItem(str(term.get("term", ""))))
            self.glossary_table.setItem(row, 1, QTableWidgetItem(str(term.get("ko", ""))))
            self.glossary_table.setItem(row, 2, QTableWidgetItem(str(term.get("note", ""))))

    # ------------------------------------------------------------------
    def _test_connection(self) -> None:
        typed = self.key_edit.text().strip()
        if typed:
            save_api_key(typed, use_keyring=self.use_keyring_check.isChecked())
            self.key_edit.clear()
            self._load()
        self.test_button.setEnabled(False)
        self.test_button.setText("테스트 중...")
        try:
            ok, message = self.context.ai_client.test_connection()
        finally:
            self.test_button.setEnabled(True)
            self.test_button.setText("연결 테스트")
        if ok:
            QMessageBox.information(self, "연결 테스트", message)
        else:
            QMessageBox.warning(self, "연결 테스트", message)

    def _clear_key(self) -> None:
        answer = QMessageBox.question(
            self, "확인", "저장된 OpenAI API Key 를 삭제할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            clear_api_key()
            self._load()

    # ------------------------------------------------------------------
    def _save(self) -> None:
        settings = self.context.settings

        typed = self.key_edit.text().strip()
        if typed:
            ok, message = save_api_key(typed, use_keyring=self.use_keyring_check.isChecked())
            if not ok:
                QMessageBox.warning(self, "API Key", message)

        settings.set("ai.model", self.model_combo.currentText().strip())
        settings.set("ai.summary_model", self.summary_model_combo.currentText().strip())
        settings.set("ai.enable_translation", self.enable_translation_check.isChecked())
        settings.set("ai.enable_analysis", self.enable_analysis_check.isChecked())

        settings.set("app.dummy_mode", self.dummy_check.isChecked())
        settings.set("collection.context_messages", self.context_spin.value())
        settings.set("collection.translate_batch_size", self.batch_spin.value())
        settings.set("collection.analyze_batch_size", self.batch_spin.value())
        settings.set("naverworks.max_scroll", self.max_scroll_spin.value())
        settings.set("naverworks.scroll_pause_sec", self.scroll_pause_spin.value() / 1000.0)
        settings.set("naverworks.use_clipboard_fallback", self.clipboard_check.isChecked())
        settings.set("ocr.enabled", self.ocr_check.isChecked())
        settings.set("app.auto_cycle_enabled", self.auto_cycle_check.isChecked())
        settings.set("app.auto_cycle_interval_min", self.auto_interval_spin.value())

        try:
            settings.save()
        except OSError as exc:
            QMessageBox.critical(self, "저장 실패", f"설정을 저장하지 못했습니다.\n{exc}")
            return

        # 용어집 저장
        terms = []
        for row in range(self.glossary_table.rowCount()):
            term_item = self.glossary_table.item(row, 0)
            if term_item is None or not term_item.text().strip():
                continue
            ko_item = self.glossary_table.item(row, 1)
            note_item = self.glossary_table.item(row, 2)
            terms.append(
                {
                    "term": term_item.text().strip(),
                    "ko": ko_item.text().strip() if ko_item else "",
                    "note": note_item.text().strip() if note_item else "",
                }
            )
        self.context.glossary.data["terms"] = terms
        try:
            self.context.glossary.save()
        except OSError as exc:
            QMessageBox.warning(self, "용어집", f"용어집을 저장하지 못했습니다.\n{exc}")

        self.context.reload_settings()
        self.accept()
