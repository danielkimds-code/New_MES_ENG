"""화면에 보이는 메시지를 읽어오는 모듈.

수집 우선순위 (요구사항 35번)
    1. Windows UI Automation  -> UIAMessageReader
    2. Clipboard              -> ClipboardMessageReader (보조)
    3. OCR                    -> OCRMessageReader (마지막 수단, 기본 비활성)

테스트용
    DummyMessageReader : sample_data/messages.json 을 읽는다.
                         NAVER WORKS 없이도 전체 파이프라인을 검증할 수 있다.
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from datetime import date as date_cls
from typing import Any

from data.models import RawMessage
from naverworks.parsing import MessageLineParser
from naverworks.uia_backend import (
    ElementInfo,
    backend_available,
    describe_element,
    element_rect,
    get_clipboard_text,
    iter_descendants,
    safe_attr,
)
from utils.config import Settings, load_settings
from utils.logger import get_logger
from utils.paths import resolve_path

logger = get_logger(__name__)

_TEXT_CONTROL_TYPES = {
    "TextControl", "ListItemControl", "DataItemControl", "GroupControl",
    "EditControl", "HyperlinkControl", "ImageControl",
}


def _resolve_sample_date(value: str) -> str:
    """샘플 데이터의 상대 날짜 토큰을 실제 날짜로 바꾼다.

    "TODAY", "TODAY-1", "TODAY-2" 를 지원하므로 언제 실행해도
    '오늘 업무 요약' 같은 기능을 바로 테스트할 수 있다.
    """
    from datetime import timedelta

    value = (value or "").strip()
    if not value:
        return date_cls.today().strftime("%Y-%m-%d")
    upper = value.upper()
    if upper == "TODAY":
        return date_cls.today().strftime("%Y-%m-%d")
    if upper.startswith("TODAY-"):
        try:
            offset = int(upper.split("-", 1)[1])
        except ValueError:
            offset = 0
        return (date_cls.today() - timedelta(days=offset)).strftime("%Y-%m-%d")
    return value


class MessageReader(ABC):
    """메시지 리더 공통 인터페이스."""

    #: 리더 종류 식별자 (messages.source 컬럼에 기록됨)
    source_name: str = "base"

    @abstractmethod
    def read_visible(self, chat_room_name: str, container: Any = None) -> list[RawMessage]:
        """현재 화면에 보이는 메시지를 읽는다."""

    def find_container(self, window: Any) -> Any:
        """메시지 영역 Element 를 찾는다(리더에 따라 불필요할 수 있음)."""
        return None


# ---------------------------------------------------------------------------
# 1) UI Automation
# ---------------------------------------------------------------------------


class UIAMessageReader(MessageReader):
    """Windows UI Automation 으로 메시지 텍스트를 직접 읽는다(1순위)."""

    source_name = "uia"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        selectors = self.settings.section("naverworks").get("selectors", {})
        self.message_list_automation_id = str(selectors.get("message_list_automation_id", "") or "")
        self.message_list_name = str(selectors.get("message_list_name", "") or "")
        self.read_retry = int(self.settings.get("naverworks.read_retry", 3))
        self._cached_container: Any = None

    # -- 컨테이너 탐색 ----------------------------------------------------
    def find_container(self, window: Any) -> Any:
        """메시지 영역을 찾는다.

        1) 설정된 AutomationId / Name 으로 정확히 탐색
        2) 실패 시 휴리스틱: 텍스트 자식이 가장 많고 면적이 큰 가로형 영역
        """
        if window is None or not backend_available():
            return None

        if self.message_list_automation_id or self.message_list_name:
            found = self._find_by_selector(window)
            if found is not None:
                return found
            logger.warning(
                "설정된 selector 로 메시지 영역을 찾지 못했습니다. 휴리스틱 탐색으로 전환합니다."
            )

        return self._find_by_heuristic(window)

    def _find_by_selector(self, window: Any) -> Any:
        for element in iter_descendants(window, max_depth=14):
            automation_id = str(safe_attr(element, "AutomationId", "") or "")
            name = str(safe_attr(element, "Name", "") or "")
            if self.message_list_automation_id and automation_id == self.message_list_automation_id:
                return element
            if self.message_list_name and name == self.message_list_name:
                return element
        return None

    def _find_by_heuristic(self, window: Any) -> Any:
        best: tuple[int, Any] = (0, None)
        for element in iter_descendants(window, max_depth=10):
            control_type = str(safe_attr(element, "ControlTypeName", "") or "")
            if control_type not in {"ListControl", "PaneControl", "TableControl", "DocumentControl"}:
                continue
            left, top, right, bottom = element_rect(element)
            width, height = right - left, bottom - top
            if width <= 0 or height <= 0:
                continue
            # 채팅방 목록(세로로 길쭉한 영역)은 제외
            if width / height < 0.7:
                continue
            text_count = 0
            for child in iter_descendants(element, max_depth=5):
                if str(safe_attr(child, "ControlTypeName", "")) in _TEXT_CONTROL_TYPES:
                    if str(safe_attr(child, "Name", "") or "").strip():
                        text_count += 1
                        if text_count > 60:
                            break
            if text_count < 3:
                continue
            score = text_count * 10 + (width * height) // 5000
            if score > best[0]:
                best = (score, element)
        if best[1] is not None:
            logger.debug("메시지 영역 휴리스틱 선택 (score=%s)", best[0])
        return best[1]

    # -- 읽기 -------------------------------------------------------------
    def read_visible(self, chat_room_name: str, container: Any = None) -> list[RawMessage]:
        container = container or self._cached_container
        if container is None:
            logger.warning("메시지 영역을 찾지 못해 읽을 수 없습니다.")
            return []
        self._cached_container = container

        lines: list[str] = []
        for attempt in range(1, self.read_retry + 1):
            lines = self._collect_lines(container)
            if lines:
                break
            time.sleep(0.3)
            logger.debug("메시지 텍스트 재시도 %s/%s", attempt, self.read_retry)

        if not lines:
            return []

        parser = MessageLineParser(chat_room_name, source=self.source_name)
        return parser.parse(lines)

    def _collect_lines(self, container: Any) -> list[str]:
        """컨테이너 내부의 텍스트를 화면 배치 순서(위->아래)로 모은다."""
        items: list[ElementInfo] = []
        try:
            for element in iter_descendants(container, max_depth=8):
                control_type = str(safe_attr(element, "ControlTypeName", "") or "")
                if control_type not in _TEXT_CONTROL_TYPES:
                    continue
                info = describe_element(element)
                if info.is_offscreen:
                    continue
                if not info.text():
                    continue
                items.append(info)
        except Exception as exc:
            logger.warning("UI Automation 텍스트 수집 중 오류: %s", exc)

        # 화면 좌표 기준 정렬: 위에서 아래로, 같은 줄이면 왼쪽에서 오른쪽으로
        items.sort(key=lambda i: (i.rect[1], i.rect[0]))

        lines: list[str] = []
        seen: set[tuple[int, int, str]] = set()
        for info in items:
            text = info.text()
            key = (info.rect[0], info.rect[1], text)
            if key in seen:  # 부모/자식이 같은 텍스트를 중복 보고하는 경우 방지
                continue
            seen.add(key)
            lines.append(text)
        return lines


# ---------------------------------------------------------------------------
# 2) Clipboard (보조)
# ---------------------------------------------------------------------------


class ClipboardMessageReader(MessageReader):
    """클립보드 기반 보조 리더.

    사용자가 NAVER WORKS 에서 대화를 직접 선택해 복사(Ctrl+C)한 뒤 사용하는 방식이다.
    프로그램이 임의로 키를 눌러 선택 영역을 바꾸지 않는다(Read Only 원칙).
    """

    source_name = "clipboard"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()

    def read_visible(self, chat_room_name: str, container: Any = None) -> list[RawMessage]:
        text = get_clipboard_text()
        if not text.strip():
            logger.info("클립보드가 비어 있습니다. NAVER WORKS 에서 대화를 복사한 뒤 실행하세요.")
            return []
        return self.read_text(text, chat_room_name)

    def read_text(self, text: str, chat_room_name: str) -> list[RawMessage]:
        lines = [line for line in text.splitlines()]
        parser = MessageLineParser(chat_room_name, source=self.source_name)
        return parser.parse(lines)


# ---------------------------------------------------------------------------
# 3) OCR (마지막 수단)
# ---------------------------------------------------------------------------


class OCRMessageReader(MessageReader):
    """OCR 보조 리더. 기본적으로 비활성이며 설정에서 명시적으로 켜야 동작한다.

    같은 화면을 반복 OCR 하지 않도록 직전 결과의 해시를 기억한다.
    """

    source_name = "ocr"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        ocr = self.settings.section("ocr")
        self.enabled = bool(ocr.get("enabled", False))
        self.lang = str(ocr.get("lang", "kor+eng"))
        self.tesseract_cmd = str(ocr.get("tesseract_cmd", "") or "")
        self.min_interval = float(ocr.get("min_interval_sec", 2.0))
        self._last_run = 0.0
        self._last_signature = ""

    def _available(self) -> bool:
        if not self.enabled:
            return False
        try:
            import pytesseract  # noqa: F401
            from PIL import Image  # noqa: F401
        except ImportError:
            logger.warning("OCR 라이브러리가 없습니다. pip install pytesseract Pillow mss")
            return False
        return True

    def read_visible(self, chat_room_name: str, container: Any = None) -> list[RawMessage]:
        if not self._available():
            return []
        now = time.time()
        if now - self._last_run < self.min_interval:
            return []
        self._last_run = now

        try:
            import pytesseract
            from PIL import Image
            import mss

            if self.tesseract_cmd:
                pytesseract.pytesseract.tesseract_cmd = self.tesseract_cmd

            left, top, right, bottom = element_rect(container) if container else (0, 0, 0, 0)
            if right <= left or bottom <= top:
                logger.warning("OCR 대상 영역을 알 수 없습니다.")
                return []

            with mss.mss() as sct:
                shot = sct.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
                image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

            text = pytesseract.image_to_string(image, lang=self.lang)
        except Exception as exc:
            logger.error("OCR 실패: %s", exc)
            return []

        signature = str(hash(text))
        if signature == self._last_signature:
            logger.debug("OCR 결과가 직전과 동일하여 건너뜁니다.")
            return []
        self._last_signature = signature

        parser = MessageLineParser(chat_room_name, source=self.source_name)
        return parser.parse(text.splitlines())


# ---------------------------------------------------------------------------
# 4) Dummy (테스트 모드)
# ---------------------------------------------------------------------------


class DummyMessageReader(MessageReader):
    """sample_data/messages.json 을 읽는 테스트용 리더.

    실제 NAVER WORKS 조작 없이 DB 저장 / 번역 / 분석 / 검색 / Export 를 검증할 수 있다.
    스크롤을 흉내내기 위해 한 번 호출할 때마다 더 과거 구간까지 돌려준다.
    """

    source_name = "dummy"

    def __init__(self, settings: Settings | None = None, page_size: int = 12) -> None:
        self.settings = settings or load_settings()
        self.sample_path = resolve_path(
            self.settings.get("paths.sample_data", "sample_data/messages.json")
        )
        self.page_size = page_size
        self._window_size = page_size
        self._all: dict[str, list[RawMessage]] = {}
        self._load()

    def _load(self) -> None:
        if not self.sample_path.exists():
            logger.warning("샘플 데이터가 없습니다: %s", self.sample_path)
            return
        try:
            payload = json.loads(self.sample_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.error("샘플 데이터를 읽지 못했습니다: %s", exc)
            return

        records = payload.get("messages", payload) if isinstance(payload, dict) else payload
        for record in records:
            room = str(record.get("chat_room", "")).strip()
            if not room:
                continue
            raw = RawMessage(
                chat_room=room,
                sender=str(record.get("sender", "")),
                text=str(record.get("text", "")),
                date=_resolve_sample_date(str(record.get("date", ""))),
                time=str(record.get("time", "")),
                message_id=str(record.get("message_id", "")),
                attachment_exists=bool(record.get("attachment_exists", False)),
                attachment_name=str(record.get("attachment_name", "")),
                source=self.source_name,
            )
            self._all.setdefault(room, []).append(raw)

        for room, items in self._all.items():
            items.sort(key=lambda m: m.datetime_str)
            logger.debug("Dummy 샘플 로드: %s (%s건)", room, len(items))

    def reset_window(self) -> None:
        """새 채팅방 수집을 시작할 때 스크롤 위치를 초기화한다."""
        self._window_size = self.page_size

    def scroll_up(self) -> bool:
        """과거 방향으로 한 페이지 더 확보한다."""
        self._window_size += self.page_size
        return True

    def read_visible(self, chat_room_name: str, container: Any = None) -> list[RawMessage]:
        items = self._all.get(chat_room_name)
        if items is None:
            # 방 이름이 정확히 일치하지 않으면 부분 일치로 한 번 더 시도
            for room, values in self._all.items():
                if chat_room_name in room or room in chat_room_name:
                    items = values
                    break
        if not items:
            return []
        return items[-self._window_size :]

    @property
    def available_rooms(self) -> list[str]:
        return sorted(self._all.keys())


# ---------------------------------------------------------------------------
# 팩토리
# ---------------------------------------------------------------------------


def create_reader(settings: Settings | None = None) -> MessageReader:
    """설정에 맞는 리더를 만든다."""
    settings = settings or load_settings()
    if bool(settings.get("app.dummy_mode", False)):
        logger.info("테스트 모드(Dummy)로 메시지를 읽습니다.")
        return DummyMessageReader(settings)
    if backend_available():
        return UIAMessageReader(settings)
    if bool(settings.get("naverworks.use_clipboard_fallback", True)):
        logger.warning("UI Automation 을 쓸 수 없어 클립보드 리더로 대체합니다.")
        return ClipboardMessageReader(settings)
    logger.error("사용 가능한 메시지 리더가 없습니다.")
    return DummyMessageReader(settings)
