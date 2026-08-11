"""NAVER WORKS Message Translator - 진입점.

실행
    python main.py                  # GUI 실행
    python main.py --dummy          # 테스트 모드로 GUI 실행
    python main.py --collect        # GUI 없이 등록된 채팅방 수집(스케줄러용)
    python main.py --export-excel    # Excel 만 내보내기
    python main.py --check          # 연결 상태만 확인

크래시 방지
    처리되지 않은 예외, 스레드 예외, Qt 내부 오류를 모두 잡아
    logs/app.log 와 logs/crash.log 에 남기고 사용자에게 표시한다.
    => 프로그램이 아무 메시지 없이 갑자기 종료되는 상황을 막는다.
"""

from __future__ import annotations

import argparse
import faulthandler
import logging
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

# 프로젝트 루트를 import 경로에 추가 (다른 위치에서 실행해도 동작하도록)
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from utils.config import load_settings  # noqa: E402
from utils.logger import get_logger, setup_logging  # noqa: E402
from utils.paths import ensure_parent  # noqa: E402

logger = get_logger("main")

_crash_log_handle: Any = None


# ---------------------------------------------------------------------------
# 크래시 방지 장치
# ---------------------------------------------------------------------------


def install_crash_handlers(show_dialog: bool = True) -> None:
    """처리되지 않은 예외를 모두 기록한다."""
    global _crash_log_handle

    crash_path = ensure_parent("logs/crash.log")
    try:
        # 파이썬 인터프리터가 죽는 수준의 오류(세그폴트 등)도 남긴다
        _crash_log_handle = open(crash_path, "a", encoding="utf-8")
        faulthandler.enable(file=_crash_log_handle)
    except OSError as exc:
        logger.warning("crash.log 를 열지 못했습니다: %s", exc)

    def handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.critical("처리되지 않은 예외:\n%s", tb_text)
        if show_dialog:
            _try_show_dialog(f"{exc_type.__name__}: {exc_value}", tb_text)

    sys.excepthook = handle_exception

    def handle_thread_exception(args: threading.ExceptHookArgs) -> None:
        if issubclass(args.exc_type, KeyboardInterrupt):
            return
        tb_text = "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        logger.critical("스레드(%s)에서 처리되지 않은 예외:\n%s", args.thread, tb_text)

    threading.excepthook = handle_thread_exception


def _try_show_dialog(message: str, detail: str) -> None:
    """GUI 가 살아 있으면 팝업으로도 알린다(실패해도 무시)."""
    try:
        from ui.main_window import show_fatal_error

        show_fatal_error(
            "예기치 않은 오류가 발생했습니다.\n"
            "작업 내용(원문/Checkpoint)은 이미 저장되어 있으므로 다시 실행하면 이어서 처리됩니다.\n\n"
            f"{message}",
            detail,
        )
    except Exception:
        pass


def install_qt_message_handler() -> None:
    """Qt 내부 경고/오류를 파이썬 로그로 보낸다."""
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except ImportError:
        return

    level_map = {
        QtMsgType.QtDebugMsg: logging.DEBUG,
        QtMsgType.QtInfoMsg: logging.INFO,
        QtMsgType.QtWarningMsg: logging.WARNING,
        QtMsgType.QtCriticalMsg: logging.ERROR,
        QtMsgType.QtFatalMsg: logging.CRITICAL,
    }

    def handler(mode, context, message) -> None:  # noqa: ANN001
        logging.getLogger("Qt").log(level_map.get(mode, logging.INFO), "%s", message)

    qInstallMessageHandler(handler)


# ---------------------------------------------------------------------------
# 실행 모드
# ---------------------------------------------------------------------------


def run_gui(dummy: bool = False) -> int:
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print(
            "PySide6 가 설치되어 있지 않습니다.\n"
            "  python -m venv .venv\n"
            "  .venv\\Scripts\\activate\n"
            "  pip install -r requirements.txt"
        )
        return 1

    install_qt_message_handler()

    settings = load_settings()
    if dummy:
        settings.set("app.dummy_mode", True)

    app = QApplication(sys.argv)
    app.setApplicationName(str(settings.get("app.name", "NAVER WORKS Message Translator")))
    app.setStyle("Fusion")

    try:
        from core.app_context import AppContext
        from ui.main_window import MainWindow

        context = AppContext(settings)
        window = MainWindow(context)
        window.show()
    except Exception as exc:
        tb_text = traceback.format_exc()
        logger.critical("프로그램 초기화 실패:\n%s", tb_text)
        try:
            from PySide6.QtWidgets import QMessageBox

            box = QMessageBox()
            box.setIcon(QMessageBox.Icon.Critical)
            box.setWindowTitle("시작 실패")
            box.setText(f"프로그램을 시작하지 못했습니다.\n\n{type(exc).__name__}: {exc}")
            box.setDetailedText(tb_text)
            box.exec()
        except Exception:
            print(tb_text)
        return 1

    return app.exec()


def run_collect(dummy: bool = False, translate: bool = True) -> int:
    """GUI 없이 수집만 수행한다(작업 스케줄러 등록용)."""
    from core.app_context import AppContext
    from utils.progress import ProgressReporter

    settings = load_settings()
    if dummy:
        settings.set("app.dummy_mode", True)

    context = AppContext(settings)
    reporter = ProgressReporter(sink=lambda event, payload: None)
    try:
        results = context.collector.collect_enabled_rooms(
            translate=translate, analyze=translate, reporter=reporter
        )
    finally:
        context.close()

    if not results:
        print("수집할 채팅방이 없거나 신규 메시지가 없습니다.")
        return 0
    for result in results:
        print(result.summary_text())
        print("-" * 50)
    return 0


def run_add_room(name: str, start_mode: str = "today", start_datetime: str = "") -> int:
    """GUI 없이 채팅방을 등록한다(초기 설정/테스트용)."""
    from core.app_context import AppContext

    context = AppContext(load_settings())
    try:
        room = context.rooms.register(
            name=name, start_mode=start_mode, start_datetime=start_datetime
        )
        print(f"채팅방을 등록했습니다: {room.name} (id={room.id}, 시작 위치={room.start_mode})")
    finally:
        context.close()
    return 0


def run_list_rooms() -> int:
    from core.app_context import AppContext

    context = AppContext(load_settings())
    try:
        rows = context.rooms.summary_rows()
        if not rows:
            print("등록된 채팅방이 없습니다.")
            return 0
        print(f"{'ID':>3} {'채팅방':<16} {'사용':<4} {'Checkpoint':<20} {'누적':>7} {'대기':>5} {'실패':>5}")
        for row in rows:
            print(
                f"{row['id']:>3} {row['name']:<16} {'O' if row['enabled'] else '-':<4} "
                f"{(row['checkpoint'] or '-'):<20} {row['total']:>7} {row['pending']:>5} {row['failed']:>5}"
            )
    finally:
        context.close()
    return 0


def run_check() -> int:
    from core.app_context import AppContext

    context = AppContext(load_settings())
    try:
        status = context.status()
        print(status.connection.display_text)
        if status.connection.detail:
            print(f"  {status.connection.detail}")
        print(status.api_status)
        print(
            f"누적 메시지 {status.stats['total']:,}건 / "
            f"번역대기 {status.stats['translation_pending']:,} / "
            f"번역실패 {status.stats['translation_failed']:,}"
        )
        from naverworks.uia_backend import backend_report

        print("\n[라이브러리 상태]")
        for key, value in backend_report().items():
            print(f"  {key:14s}: {value}")
    finally:
        context.close()
    return 0


def run_export(kind: str) -> int:
    from core.app_context import AppContext

    context = AppContext(load_settings())
    try:
        if kind == "csv":
            path = context.export_csv()
        else:
            path = context.export_excel()
        if path is None:
            print("Export 에 실패했습니다. 로그를 확인하세요.")
            return 1
        print(f"저장했습니다: {path}")
    finally:
        context.close()
    return 0


# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="NAVER WORKS 업무 대화 수집 / 번역 / 분석 프로그램"
    )
    parser.add_argument("--dummy", action="store_true", help="테스트 모드(샘플 데이터)로 실행")
    parser.add_argument("--collect", action="store_true", help="GUI 없이 수집 실행")
    parser.add_argument("--no-translate", action="store_true", help="--collect 시 번역 생략")
    parser.add_argument("--check", action="store_true", help="연결 상태만 확인")
    parser.add_argument("--add-room", metavar="NAME", help="채팅방 등록 후 종료")
    parser.add_argument(
        "--start-mode",
        default="today",
        choices=["today", "date", "datetime", "current_view", "all"],
        help="--add-room 과 함께 사용할 시작 위치 모드",
    )
    parser.add_argument(
        "--start-at", default="", metavar="YYYY-MM-DD[ HH:MM]", help="시작 날짜/시간"
    )
    parser.add_argument("--list-rooms", action="store_true", help="등록된 채팅방 목록 출력")
    parser.add_argument("--export-csv", action="store_true", help="CSV Export 후 종료")
    parser.add_argument("--export-excel", action="store_true", help="Excel Export 후 종료")
    parser.add_argument("--debug", action="store_true", help="DEBUG 로그 출력")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    settings = load_settings()
    setup_logging(
        settings.path("log_file"), level=logging.DEBUG if args.debug else logging.INFO
    )
    install_crash_handlers(show_dialog=not (args.collect or args.check))

    try:
        if args.add_room:
            return run_add_room(args.add_room, args.start_mode, args.start_at)
        if args.list_rooms:
            return run_list_rooms()
        if args.check:
            return run_check()
        if args.export_csv:
            return run_export("csv")
        if args.export_excel:
            return run_export("excel")
        if args.collect:
            return run_collect(dummy=args.dummy, translate=not args.no_translate)
        return run_gui(dummy=args.dummy)
    except KeyboardInterrupt:
        print("\n중지했습니다.")
        return 130
    except Exception:
        logger.critical("실행 중 치명적 오류:\n%s", traceback.format_exc())
        print(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
