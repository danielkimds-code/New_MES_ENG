"""오늘 업무 요약 다이얼로그."""

from __future__ import annotations

from datetime import date as date_cls

from PySide6.QtCore import QDate
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDateEdit,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from ui.workers import SimpleWorker
from utils.paths import resolve_path


class SummaryDialog(QDialog):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.setWindowTitle("오늘 업무 요약")
        self.resize(880, 700)
        self._worker: SimpleWorker | None = None
        self._text = ""
        self._build_ui()
        self.run()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        row = QHBoxLayout()
        row.addWidget(QLabel("날짜"))
        self.date_edit = QDateEdit(QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        row.addWidget(self.date_edit)

        self.run_button = QPushButton("요약 생성")
        self.run_button.clicked.connect(self.run)
        row.addWidget(self.run_button)
        row.addStretch(1)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color:#555;")
        row.addWidget(self.status_label)
        layout.addLayout(row)

        self.stats_label = QLabel("")
        self.stats_label.setStyleSheet("color:#1a3d7c;")
        layout.addWidget(self.stats_label)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        font = QFont("Malgun Gothic")
        font.setPointSize(10)
        self.view.setFont(font)
        layout.addWidget(self.view)

        button_row = QHBoxLayout()
        save_button = QPushButton("텍스트로 저장")
        save_button.clicked.connect(self._save)
        button_row.addWidget(save_button)
        copy_button = QPushButton("클립보드 복사")
        copy_button.clicked.connect(self._copy)
        button_row.addWidget(copy_button)
        button_row.addStretch(1)
        close_button = QPushButton("닫기")
        close_button.clicked.connect(self.accept)
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

    # ------------------------------------------------------------------
    def run(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        day = self.date_edit.date().toString("yyyy-MM-dd")

        stats = self.context.summarizer.quick_stats(day)
        self.stats_label.setText(
            f"메시지 {stats['total']}건 · Critical {stats['critical']} · High {stats['high']} · "
            f"채팅방 {len(stats['rooms'])}개"
        )

        self.status_label.setText("요약 생성 중...")
        self.run_button.setEnabled(False)
        self.view.setPlainText("AI 가 오늘 대화를 정리하고 있습니다. 잠시만 기다려 주세요...")

        worker = SimpleWorker("오늘 업무 요약", self.context.summarizer.daily_summary, day, parent=self)
        worker.signals.finished.connect(self._on_finished)
        worker.signals.failed.connect(self._on_failed)
        worker.finished.connect(lambda: self.run_button.setEnabled(True))
        self._worker = worker
        worker.start()

    def _on_finished(self, result) -> None:
        if result is None:
            self.status_label.setText("결과가 없습니다.")
            return
        self._text = result.to_text()
        self.view.setPlainText(self._text)
        self.status_label.setText(
            "AI 요약 완료" if result.ai_used else (result.error or "규칙 기반 요약")
        )

    def _on_failed(self, message: str, tb: str) -> None:
        self.status_label.setText("요약 실패")
        self.view.setPlainText(f"요약 생성에 실패했습니다.\n\n{message}\n\n{tb[-1500:]}")

    # ------------------------------------------------------------------
    def _save(self) -> None:
        if not self._text:
            QMessageBox.information(self, "확인", "저장할 요약이 없습니다.")
            return
        day = self.date_edit.date().toString("yyyy-MM-dd")
        default = str(resolve_path(f"data/summary_{day}.txt"))
        path, _ = QFileDialog.getSaveFileName(self, "요약 저장", default, "텍스트 (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._text)
        except OSError as exc:
            QMessageBox.critical(self, "저장 실패", str(exc))
            return
        QMessageBox.information(self, "저장 완료", f"저장했습니다.\n{path}")

    def _copy(self) -> None:
        if not self._text:
            return
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self._text)
        self.status_label.setText("클립보드에 복사했습니다.")


def today_str() -> str:
    return date_cls.today().strftime("%Y-%m-%d")
