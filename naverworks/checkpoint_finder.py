"""Checkpoint 탐색 = 이 프로그램의 심장.

동작
    1. 채팅방을 연다 (가장 최근 메시지가 보이는 상태).
    2. 화면의 메시지를 읽는다.
    3. 저장된 Checkpoint 메시지를 발견하면 **즉시 과거 탐색을 멈춘다.**
    4. 발견하지 못하면 설정된 최대 스크롤 횟수까지만 위로 올라간다.
    5. Checkpoint 이후의 신규 메시지만 돌려준다.

Checkpoint 가 없는 최초 실행에서는 Start Point(사용자가 지정한 시작 위치)를
경계로 사용한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from data.models import ChatRoom, Checkpoint, RawMessage
from naverworks.message_reader import DummyMessageReader, MessageReader
from naverworks.parsing import parse_datetime_text
from naverworks.scroll_manager import ScrollManager
from utils.config import Settings, load_settings
from utils.logger import get_logger
from utils.progress import NULL_REPORTER, ProgressReporter

logger = get_logger(__name__)

#: 새 메시지가 더 나오지 않는 상태가 몇 번 연속되면 '맨 위'로 판단할지
_NO_NEW_LIMIT = 3


@dataclass
class ScanResult:
    """스캔 결과."""

    ordered: list[RawMessage] = field(default_factory=list)  # 과거 -> 최신
    new_messages: list[RawMessage] = field(default_factory=list)
    checkpoint_found: bool = False
    checkpoint_matched_by: str = ""   # hash | datetime | none
    scroll_count: int = 0
    reached_top: bool = False
    scanned: int = 0
    detail: str = ""

    @property
    def checkpoint_missing(self) -> bool:
        """Checkpoint 가 설정되어 있었는데 끝내 못 찾은 경우."""
        return not self.checkpoint_found and self.checkpoint_matched_by == "none"


class CheckpointFinder:
    """과거 방향으로 스크롤하며 Checkpoint 를 찾고 신규 메시지를 추린다."""

    def __init__(
        self,
        reader: MessageReader,
        scroller: ScrollManager | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.reader = reader
        self.scroller = scroller or ScrollManager(self.settings)

    # ------------------------------------------------------------------
    def scan(
        self,
        room: ChatRoom,
        checkpoint: Checkpoint | None,
        container: Any = None,
        reporter: ProgressReporter | None = None,
    ) -> ScanResult:
        reporter = reporter or NULL_REPORTER
        result = ScanResult()
        max_scroll = self.scroller.max_scroll_for(room.max_scroll)
        target_hash = checkpoint.last_message_hash if checkpoint else ""
        target_dt = parse_datetime_text(checkpoint.last_datetime) if checkpoint else None
        start_boundary = room.start_boundary()
        has_checkpoint = bool(checkpoint and checkpoint.is_set())

        if isinstance(self.reader, DummyMessageReader):
            self.reader.reset_window()

        ordered: list[RawMessage] = []
        seen: set[str] = set()
        no_new_streak = 0

        if has_checkpoint:
            reporter.log(
                f"[{room.name}] 마지막 처리 지점을 찾는 중... "
                f"({checkpoint.last_datetime} / {checkpoint.last_sender})"
            )
        else:
            boundary_text = start_boundary.strftime("%Y-%m-%d %H:%M") if start_boundary else "제한 없음"
            reporter.log(f"[{room.name}] 최초 수집입니다. 시작 위치: {boundary_text}")

        for step in range(max_scroll + 1):
            reporter.raise_if_cancelled()
            result.scroll_count = step

            visible = self.reader.read_visible(room.name, container)
            visible = [m for m in visible if m.is_valid()]
            added_messages = self._merge(ordered, seen, visible)
            added = len(added_messages)
            result.scanned = len(ordered)

            # 화면에서 발견되는 즉시 하단 실시간 패널로 흘려보낸다.
            # (스크롤 탐색이 오래 걸려도 사용자가 진행 상황을 바로 볼 수 있도록)
            self._emit_preview(added_messages, room.name, reporter)

            if step == 0 and not visible:
                result.detail = (
                    "화면에서 메시지를 읽지 못했습니다. "
                    "채팅방이 열려 있는지, inspect_naverworks.py 로 UI 구조를 확인했는지 점검하세요."
                )
                reporter.log(f"[{room.name}] {result.detail}", level="warning")
                return result

            if added:
                no_new_streak = 0
                reporter.progress(len(ordered), 0, f"{room.name} 탐색 중 ({len(ordered)}건)")
            else:
                no_new_streak += 1

            # -- Checkpoint 발견 -> 즉시 STOP -----------------------------
            if has_checkpoint:
                if target_hash and target_hash in seen:
                    result.checkpoint_found = True
                    result.checkpoint_matched_by = "hash"
                    reporter.log(f"[{room.name}] Checkpoint 발견 - 과거 탐색을 중지합니다.")
                    break
                oldest_dt = self._oldest_datetime(ordered)
                if target_dt and oldest_dt and oldest_dt <= target_dt:
                    result.checkpoint_found = True
                    result.checkpoint_matched_by = "datetime"
                    reporter.log(
                        f"[{room.name}] Checkpoint 시점({checkpoint.last_datetime})까지 도달 - 탐색 중지"
                    )
                    break
            else:
                # -- 최초 수집: Start Point 경계까지만 --------------------
                oldest_dt = self._oldest_datetime(ordered)
                if start_boundary and oldest_dt and oldest_dt < start_boundary:
                    result.checkpoint_matched_by = "start_point"
                    reporter.log(f"[{room.name}] 시작 위치까지 도달 - 탐색 중지")
                    break

            if no_new_streak >= _NO_NEW_LIMIT:
                result.reached_top = True
                reporter.log(f"[{room.name}] 더 이상 과거 메시지가 없습니다.")
                break

            if step >= max_scroll:
                break

            if not self._scroll_up(container):
                result.reached_top = True
                reporter.log(f"[{room.name}] 스크롤이 더 이상 올라가지 않습니다.")
                break

        else:  # for-else: 최대 스크롤을 모두 소진
            result.reached_top = False

        if has_checkpoint and not result.checkpoint_found:
            result.checkpoint_matched_by = "none"
            result.detail = (
                "마지막 처리 메시지를 찾지 못했습니다. "
                f"(최대 {max_scroll}회 스크롤) 선택: [현재 위치부터 계속] / [날짜로 다시 찾기] / "
                "[Checkpoint 재설정]"
            )
            reporter.log(f"[{room.name}] {result.detail}", level="warning")

        result.ordered = ordered
        result.new_messages = self._select_new(
            ordered, checkpoint, target_hash, target_dt, start_boundary, has_checkpoint
        )
        reporter.log(
            f"[{room.name}] 탐색 {len(ordered)}건 / 신규 {len(result.new_messages)}건"
        )
        return result

    # ------------------------------------------------------------------
    def _scroll_up(self, container: Any) -> bool:
        if isinstance(self.reader, DummyMessageReader):
            return self.reader.scroll_up()
        return self.scroller.scroll_up(container)

    @staticmethod
    def _oldest_datetime(ordered: list[RawMessage]) -> datetime | None:
        for msg in ordered:
            dt = msg.datetime_obj
            if dt:
                return dt
        return None

    @staticmethod
    def _emit_preview(
        messages: list[RawMessage], room_name: str, reporter: ProgressReporter
    ) -> None:
        """화면에서 방금 발견한 메시지를 실시간 패널에 미리 표시한다.

        아직 DB 에 저장되기 전이므로 id 가 없다. hash 를 키로 사용하며,
        저장이 끝나면 같은 행이 '저장됨' 으로 갱신된다.
        """
        for msg in messages:
            reporter.message_collected(
                {
                    "hash": msg.hash,
                    "chat_room": msg.chat_room or room_name,
                    "datetime": msg.datetime_str,
                    "date": msg.date,
                    "time": msg.time,
                    "sender": msg.sender,
                    "original_text": msg.text,
                    "korean_translation": "",
                    "stage": "scanned",
                    "attachment_name": msg.attachment_name,
                }
            )

    @staticmethod
    def _merge(
        ordered: list[RawMessage], seen: set[str], visible: list[RawMessage]
    ) -> list[RawMessage]:
        """새로 읽은 화면 내용을 기존 목록 앞쪽(과거)에 이어 붙인다.

        화면을 위로 스크롤하면 이전에 본 메시지와 겹치는 구간이 생긴다.
        겹치는 지점을 찾아 그 앞부분(더 과거)만 prepend 한다.

        Returns:
            이번 호출에서 새로 추가된 메시지 목록 (오래된 것 -> 최신 순)
        """
        if not visible:
            return []

        # 이미 알고 있는 메시지가 처음 나타나는 위치 찾기
        overlap_index = len(visible)
        for idx, msg in enumerate(visible):
            if msg.hash in seen:
                overlap_index = idx
                break

        prefix = visible[:overlap_index]
        added: list[RawMessage] = []
        for msg in reversed(prefix):
            if msg.hash in seen:
                continue
            ordered.insert(0, msg)
            seen.add(msg.hash)
            added.insert(0, msg)

        # 겹치는 구간 뒤쪽에 새 메시지가 있는 경우(수집 중 새 메시지 도착) 뒤에도 붙인다
        for msg in visible[overlap_index:]:
            if msg.hash not in seen:
                ordered.append(msg)
                seen.add(msg.hash)
                added.append(msg)
        return added

    @staticmethod
    def _select_new(
        ordered: list[RawMessage],
        checkpoint: Checkpoint | None,
        target_hash: str,
        target_dt: datetime | None,
        start_boundary: datetime | None,
        has_checkpoint: bool,
    ) -> list[RawMessage]:
        """Checkpoint 이후(또는 Start Point 이후)의 메시지만 남긴다."""
        if not ordered:
            return []

        if has_checkpoint:
            # 1) hash 로 정확히 자르기
            if target_hash:
                for idx, msg in enumerate(ordered):
                    if msg.hash == target_hash:
                        return ordered[idx + 1 :]
            # 2) hash 를 못 찾으면 시간으로 자르기
            if target_dt:
                return [
                    m for m in ordered if (m.datetime_obj or datetime.min) > target_dt
                ]
            # 3) 둘 다 없으면 전체를 신규로 간주 (DB hash 중복 검사로 다시 걸러짐)
            return list(ordered)

        if start_boundary:
            return [
                m for m in ordered if (m.datetime_obj or datetime.min) >= start_boundary
            ]
        return list(ordered)
