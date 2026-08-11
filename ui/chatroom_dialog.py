"""채팅방 등록 / 시작 위치 지정 다이얼로그."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from data.models import (
    START_MODE_ALL,
    START_MODE_CURRENT_VIEW,
    START_MODE_DATE,
    START_MODE_DATETIME,
    START_MODE_TODAY,
    ChatRoom,
)
from naverworks.chatroom_manager import START_MODE_LABELS, ChatRoomManager


class ChatRoomDialog(QDialog):
    """채팅방 1개를 등록하거나 수정한다."""

    def __init__(
        self,
        manager: ChatRoomManager,
        room: ChatRoom | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.room = room
        self.setWindowTitle("채팅방 등록" if room is None else f"채팅방 수정 - {room.name}")
        self.setMinimumWidth(520)
        self._build_ui()
        if room is not None:
            self._load(room)

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        name_row = QHBoxLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("NAVER WORKS 에 표시되는 채팅방 이름 (예: V2E)")
        name_row.addWidget(self.name_edit)
        self.pick_button = QPushButton("화면에서 가져오기")
        self.pick_button.setToolTip("현재 NAVER WORKS 화면의 채팅방 목록을 읽어옵니다.")
        self.pick_button.clicked.connect(self._pick_from_screen)
        name_row.addWidget(self.pick_button)
        name_container = QWidget()
        name_container.setLayout(name_row)
        form.addRow("채팅방 이름 *", name_container)

        self.key_edit = QLineEdit()
        self.key_edit.setPlaceholderText("비워두면 채팅방 이름을 사용합니다.")
        form.addRow("ChatRoomID", self.key_edit)

        self.department_edit = QLineEdit()
        self.department_edit.setPlaceholderText("예: 제조기술팀")
        form.addRow("부서", self.department_edit)

        self.process_edit = QLineEdit()
        self.process_edit.setPlaceholderText("예: ENIG / 도금")
        form.addRow("공정", self.process_edit)

        self.members_edit = QLineEdit()
        self.members_edit.setPlaceholderText("예: 홍길동, Nguyen Van A")
        form.addRow("주요 멤버", self.members_edit)

        self.language_combo = QComboBox()
        self.language_combo.addItems(["auto", "ko", "vi", "en", "mixed"])
        form.addRow("주 사용 언어", self.language_combo)

        # -- 시작 위치 ----------------------------------------------------
        self.start_mode_combo = QComboBox()
        for mode in (
            START_MODE_TODAY,
            START_MODE_DATE,
            START_MODE_DATETIME,
            START_MODE_CURRENT_VIEW,
            START_MODE_ALL,
        ):
            self.start_mode_combo.addItem(START_MODE_LABELS[mode], mode)
        self.start_mode_combo.currentIndexChanged.connect(self._on_start_mode_changed)
        form.addRow("번역 시작 위치", self.start_mode_combo)

        self.start_datetime_edit = QDateTimeEdit(QDateTime.currentDateTime())
        self.start_datetime_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.start_datetime_edit.setCalendarPopup(True)
        form.addRow("시작 날짜/시간", self.start_datetime_edit)

        self.max_scroll_spin = QSpinBox()
        self.max_scroll_spin.setRange(0, 500)
        self.max_scroll_spin.setSpecialValueText("전역 설정 사용")
        form.addRow("최대 스크롤 횟수", self.max_scroll_spin)

        self.enabled_check = QCheckBox("자동 수집 대상에 포함")
        self.enabled_check.setChecked(True)
        form.addRow("", self.enabled_check)

        layout.addLayout(form)

        hint = QLabel(
            "· 시작 위치는 '최초에 어디서부터 수집할지'를 정하는 값입니다.\n"
            "· 한 번 수집이 끝나면 이후에는 Checkpoint(마지막 처리 지점)를 기준으로\n"
            "  신규 메시지만 가져오므로, 이 값은 거의 바꿀 일이 없습니다."
        )
        hint.setStyleSheet("color:#555; font-size:11px;")
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._on_start_mode_changed()

    # ------------------------------------------------------------------
    def _on_start_mode_changed(self) -> None:
        mode = self.start_mode_combo.currentData()
        needs_datetime = mode in (START_MODE_DATE, START_MODE_DATETIME)
        self.start_datetime_edit.setEnabled(needs_datetime)
        if mode == START_MODE_DATE:
            self.start_datetime_edit.setDisplayFormat("yyyy-MM-dd")
        else:
            self.start_datetime_edit.setDisplayFormat("yyyy-MM-dd HH:mm")

    def _pick_from_screen(self) -> None:
        names = self.manager.discover_room_names()
        if not names:
            QMessageBox.information(
                self,
                "채팅방 목록",
                "채팅방 목록을 읽지 못했습니다.\n"
                "NAVER WORKS 가 실행/로그인되어 있는지 확인하거나,\n"
                "채팅방 이름을 직접 입력하세요.",
            )
            return
        from PySide6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getItem(self, "채팅방 선택", "채팅방", names, 0, False)
        if ok and name:
            self.name_edit.setText(name)

    # ------------------------------------------------------------------
    def _load(self, room: ChatRoom) -> None:
        self.name_edit.setText(room.name)
        self.key_edit.setText(room.room_key)
        self.department_edit.setText(room.department)
        self.process_edit.setText(room.process)
        self.members_edit.setText(room.main_members)
        index = self.language_combo.findText(room.language or "auto")
        self.language_combo.setCurrentIndex(max(0, index))
        mode_index = self.start_mode_combo.findData(room.start_mode)
        self.start_mode_combo.setCurrentIndex(max(0, mode_index))
        if room.start_datetime:
            for fmt in ("yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd HH:mm", "yyyy-MM-dd"):
                value = QDateTime.fromString(room.start_datetime, fmt)
                if value.isValid():
                    self.start_datetime_edit.setDateTime(value)
                    break
        self.max_scroll_spin.setValue(room.max_scroll)
        self.enabled_check.setChecked(room.enabled)

    # ------------------------------------------------------------------
    def _save(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "확인", "채팅방 이름을 입력하세요.")
            return

        mode = self.start_mode_combo.currentData()
        start_datetime = ""
        if mode in (START_MODE_DATE, START_MODE_DATETIME):
            value: datetime = self.start_datetime_edit.dateTime().toPython()
            if mode == START_MODE_DATE:
                value = value.replace(hour=0, minute=0, second=0, microsecond=0)
            start_datetime = value.strftime("%Y-%m-%d %H:%M:%S")

        try:
            if self.room is None:
                self.manager.register(
                    name=name,
                    room_key=self.key_edit.text().strip(),
                    department=self.department_edit.text().strip(),
                    process=self.process_edit.text().strip(),
                    main_members=self.members_edit.text().strip(),
                    language=self.language_combo.currentText(),
                    enabled=self.enabled_check.isChecked(),
                    start_mode=mode,
                    start_datetime=start_datetime,
                    max_scroll=self.max_scroll_spin.value(),
                )
            else:
                self.room.name = name
                self.room.room_key = self.key_edit.text().strip() or name
                self.room.department = self.department_edit.text().strip()
                self.room.process = self.process_edit.text().strip()
                self.room.main_members = self.members_edit.text().strip()
                self.room.language = self.language_combo.currentText()
                self.room.enabled = self.enabled_check.isChecked()
                self.room.start_mode = mode
                self.room.start_datetime = start_datetime
                self.room.max_scroll = self.max_scroll_spin.value()
                self.manager.update(self.room)
        except Exception as exc:
            QMessageBox.critical(self, "저장 실패", f"채팅방을 저장하지 못했습니다.\n{exc}")
            return

        self.accept()
