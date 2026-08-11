"""로깅 설정.

- logs/app.log 로 회전 저장 + 콘솔 출력
- GUI 로그창으로 실시간 전달하기 위한 QueueHandler 제공
- API Key 등 민감정보는 로그에 남지 않도록 필터링한다.
"""

from __future__ import annotations

import logging
import logging.handlers
import queue
import re
from pathlib import Path
from typing import Any

from utils.paths import ensure_parent

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# 로그에 절대 남기면 안 되는 패턴 (OpenAI key, Bearer 토큰, password 등)
_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"sk-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"(?i)\b(api[_\- ]?key|apikey|token|password|passwd|pwd)\b\s*[:=]\s*\S+"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9_\-\.]+"),
]

# GUI 로그 뷰어가 소비하는 큐
LOG_QUEUE: "queue.Queue[str]" = queue.Queue(maxsize=5000)


def mask_secret(value: str | None, visible: int = 4) -> str:
    """API Key 등을 화면 표시용으로 마스킹한다."""
    if not value:
        return "(미설정)"
    value = value.strip()
    if len(value) <= visible * 2:
        return "*" * len(value)
    return f"{value[:visible]}{'*' * 8}{value[-visible:]}"


def scrub(text: str) -> str:
    """문자열에서 민감정보로 보이는 부분을 제거한다."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("***REDACTED***", text)
    return text


class SecretFilter(logging.Filter):
    """로그 레코드에서 민감정보를 제거하는 필터."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # 포맷 인자 오류 시에도 로깅은 계속되어야 한다
            return True
        scrubbed = scrub(message)
        if scrubbed != message:
            record.msg = scrubbed
            record.args = ()
        return True


class QueueLogHandler(logging.Handler):
    """GUI 로그창 전달용 핸들러. 큐가 가득 차면 오래된 항목을 버린다."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            return
        try:
            LOG_QUEUE.put_nowait(line)
        except queue.Full:
            try:
                LOG_QUEUE.get_nowait()
                LOG_QUEUE.put_nowait(line)
            except queue.Empty:
                pass


_configured = False


def setup_logging(log_file: str | Path = "logs/app.log", level: int = logging.INFO) -> Path:
    """루트 로거를 1회 설정한다."""
    global _configured
    target = ensure_parent(log_file)
    if _configured:
        return target

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)
    secret_filter = SecretFilter()

    file_handler = logging.handlers.RotatingFileHandler(
        target, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(secret_filter)
    root.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.addFilter(secret_filter)
    root.addHandler(console)

    gui_handler = QueueLogHandler()
    gui_handler.setFormatter(formatter)
    gui_handler.addFilter(secret_filter)
    root.addHandler(gui_handler)

    # 외부 라이브러리 로그 소음 억제
    for noisy in ("openai", "httpx", "httpcore", "urllib3", "comtypes", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True
    logging.getLogger(__name__).debug("로깅 초기화 완료: %s", target)
    return target


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def drain_log_queue(limit: int = 200) -> list[str]:
    """GUI 에서 주기적으로 호출해 새 로그 줄을 가져간다."""
    lines: list[str] = []
    for _ in range(limit):
        try:
            lines.append(LOG_QUEUE.get_nowait())
        except queue.Empty:
            break
    return lines


def tail_log_file(log_file: str | Path, lines: int = 500) -> list[str]:
    """로그 파일의 마지막 N줄을 읽는다."""
    path = ensure_parent(log_file)
    if not path.exists():
        return []
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return content[-lines:]


def log_event(logger: logging.Logger, message: str, **fields: Any) -> None:
    """구조화된 이벤트 로그 (key=value 형태로 덧붙임)."""
    if fields:
        extra = " ".join(f"{k}={v}" for k, v in fields.items())
        logger.info("%s | %s", message, extra)
    else:
        logger.info("%s", message)
