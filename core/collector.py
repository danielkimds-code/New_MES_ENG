"""수집 파이프라인.

절대 순서 (요구사항 33번)
    NAVER WORKS 화면 읽기
      -> DB 에 원문 저장
      -> commit
      -> AI 번역
      -> DB 업데이트
      -> AI 분석
      -> DB 업데이트
      -> Checkpoint 갱신

AI 오류 때문에 원문이 유실되면 안 되므로, 번역보다 원문 저장이 항상 먼저다.
Checkpoint 는 원문이 DB 에 정상 저장된 뒤에만 갱신한다(번역 실패와 무관).
"""

from __future__ import annotations

import time
from typing import Any, Sequence

from ai.analyzer import Analyzer
from ai.translator import Translator
from data.checkpoint import CheckpointManager
from data.database import Database
from data.models import ChatRoom, CollectionResult, Message, RawMessage
from naverworks.checkpoint_finder import CheckpointFinder, ScanResult
from naverworks.connector import NaverWorksConnector
from naverworks.message_reader import MessageReader, create_reader
from naverworks.navigator import ChatNavigator
from naverworks.scroll_manager import ScrollManager
from utils.config import Settings, load_settings
from utils.logger import get_logger
from utils.progress import NULL_REPORTER, CancelledError, ProgressReporter

logger = get_logger(__name__)


class Collector:
    """채팅방 하나 또는 여러 개를 순차 수집한다."""

    def __init__(
        self,
        db: Database,
        settings: Settings | None = None,
        connector: NaverWorksConnector | None = None,
        reader: MessageReader | None = None,
        translator: Translator | None = None,
        analyzer: Analyzer | None = None,
        checkpoints: CheckpointManager | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.db = db
        self.connector = connector or NaverWorksConnector(self.settings)
        self.reader = reader or create_reader(self.settings)
        self.navigator = ChatNavigator(self.settings)
        self.scroller = ScrollManager(self.settings)
        self.finder = CheckpointFinder(self.reader, self.scroller, self.settings)
        self.translator = translator or Translator(self.db, settings=self.settings)
        self.analyzer = analyzer or Analyzer(self.db, settings=self.settings)
        self.checkpoints = checkpoints or CheckpointManager(
            self.db, self.settings.path("checkpoints_json")
        )
        self.max_new_per_run = int(
            self.settings.get("collection.max_new_messages_per_run", 2000)
        )

    @property
    def dummy_mode(self) -> bool:
        return bool(self.settings.get("app.dummy_mode", False))

    # ------------------------------------------------------------------
    def collect_room(
        self,
        room: ChatRoom,
        translate: bool = True,
        analyze: bool = True,
        reporter: ProgressReporter | None = None,
    ) -> CollectionResult:
        """채팅방 1개를 수집한다. 예외는 안에서 처리하고 결과에 담는다."""
        reporter = reporter or NULL_REPORTER
        result = CollectionResult(chat_room=room.name)
        started = time.time()

        checkpoint = self.checkpoints.get(room.id) if room.id else None
        result.checkpoint_before = checkpoint.last_datetime if checkpoint else ""

        reporter.room(room.name, "수집 시작")
        reporter.stage("채팅방 열기", room.name)

        try:
            container = self._open_room(room, reporter)
        except CancelledError:
            raise
        except Exception as exc:
            result.error = f"채팅방 열기 실패: {exc}"
            logger.exception("[%s] 채팅방 열기 실패", room.name)
            reporter.log(f"[{room.name}] {result.error}", level="error")
            return result

        # -- 1) 화면 탐색 (Checkpoint 발견 시 즉시 중단) --------------------
        reporter.stage("메시지 탐색", room.name)
        try:
            scan: ScanResult = self.finder.scan(room, checkpoint, container, reporter)
        except CancelledError:
            raise
        except Exception as exc:
            result.error = f"메시지 탐색 실패: {exc}"
            logger.exception("[%s] 메시지 탐색 실패", room.name)
            reporter.log(f"[{room.name}] {result.error}", level="error")
            return result

        result.scanned = scan.scanned
        result.checkpoint_found = scan.checkpoint_found
        if scan.detail and not scan.checkpoint_found:
            result.error = scan.detail

        new_raws: list[RawMessage] = scan.new_messages[: self.max_new_per_run]
        if len(scan.new_messages) > self.max_new_per_run:
            reporter.log(
                f"[{room.name}] 신규 메시지가 많아 이번 실행에서는 {self.max_new_per_run}건만 처리합니다.",
                level="warning",
            )
        result.new_messages = len(new_raws)

        if not new_raws:
            reporter.log(f"[{room.name}] 신규 메시지가 없습니다.")
            if room.id:
                self.db.touch_chat_room(room.id)
            return result

        # -- 2) 원문 저장 (반드시 번역보다 먼저) ---------------------------
        reporter.stage("원문 저장", f"{room.name} / {len(new_raws)}건")
        try:
            inserted_ids, duplicates = self.db.insert_raw_messages(
                new_raws, room, source=self.reader.source_name
            )
        except Exception as exc:
            result.error = f"원문 저장 실패: {exc}"
            logger.exception("[%s] 원문 저장 실패", room.name)
            reporter.log(f"[{room.name}] {result.error}", level="error")
            return result

        result.duplicates = duplicates
        result.saved = len(inserted_ids)
        reporter.log(
            f"[{room.name}] 원문 저장 완료 - 새로 저장 {result.saved}건 / 중복 제외 {duplicates}건"
        )

        saved_messages = self.db.get_messages_by_ids(inserted_ids)
        self._emit_saved(saved_messages, reporter)
        self._emit_duplicates(new_raws, saved_messages, reporter)

        # -- 3) Checkpoint 갱신 (원문 저장 확인 후) -------------------------
        if saved_messages:
            latest = saved_messages[-1]
            updated = self.checkpoints.update_from_message(room, latest)
            if updated:
                result.checkpoint_after = updated.last_datetime
        if room.id:
            self.db.touch_chat_room(room.id)

        # -- 4) 번역 (실패해도 원문/Checkpoint 는 유지) ---------------------
        if translate and saved_messages:
            reporter.stage("번역", f"{room.name} / {len(saved_messages)}건")
            try:
                ok, fail = self.translator.translate_messages(saved_messages, room, reporter)
                result.translated_ok, result.translated_fail = ok, fail
            except CancelledError:
                raise
            except Exception as exc:
                logger.exception("[%s] 번역 단계 오류", room.name)
                result.translated_fail = len(saved_messages)
                reporter.log(f"[{room.name}] 번역 단계 오류: {exc}", level="error")

        # -- 5) 분석 ------------------------------------------------------
        if analyze and saved_messages:
            reporter.stage("업무 분석", f"{room.name}")
            refreshed = self.db.get_messages_by_ids([m.id for m in saved_messages if m.id])
            try:
                ok, fail, tasks = self.analyzer.analyze_messages(refreshed, room, reporter)
                result.analyzed_ok, result.analyzed_fail = ok, fail
                result.tasks_created = tasks
            except CancelledError:
                raise
            except Exception as exc:
                logger.exception("[%s] 분석 단계 오류", room.name)
                result.analyzed_fail = len(saved_messages)
                reporter.log(f"[{room.name}] 분석 단계 오류: {exc}", level="error")

        elapsed = time.time() - started
        reporter.log(f"[{room.name}] 처리 완료 ({elapsed:.1f}초)")
        reporter.result(
            {"room": room.name, "summary": result.summary_text(), "result": result}
        )
        return result

    # ------------------------------------------------------------------
    def collect_rooms(
        self,
        rooms: Sequence[ChatRoom],
        translate: bool = True,
        analyze: bool = True,
        reporter: ProgressReporter | None = None,
    ) -> list[CollectionResult]:
        """여러 채팅방을 순차 처리한다.

        한 방에서 오류가 나도 전체가 멈추지 않는다. 로그를 남기고 다음 방으로 넘어간다.
        """
        reporter = reporter or NULL_REPORTER
        results: list[CollectionResult] = []
        total = len(rooms)

        for index, room in enumerate(rooms, start=1):
            if reporter.cancelled:
                reporter.log("사용자 요청으로 수집을 중지했습니다.", level="warning")
                break
            reporter.progress(index - 1, total, f"채팅방 {index}/{total}")
            try:
                results.append(
                    self.collect_room(room, translate=translate, analyze=analyze, reporter=reporter)
                )
            except CancelledError:
                reporter.log("사용자 요청으로 수집을 중지했습니다.", level="warning")
                break
            except Exception as exc:  # 방 단위 오류 격리
                logger.exception("[%s] 처리 중 예외", room.name)
                failed = CollectionResult(chat_room=room.name, error=str(exc))
                results.append(failed)
                reporter.log(f"[{room.name}] 오류로 건너뜁니다: {exc}", level="error")

        reporter.progress(total, total, "완료")
        return results

    def collect_enabled_rooms(
        self,
        translate: bool = True,
        analyze: bool = True,
        reporter: ProgressReporter | None = None,
    ) -> list[CollectionResult]:
        rooms = self.db.list_chat_rooms(enabled_only=True)
        if not rooms:
            (reporter or NULL_REPORTER).log(
                "등록된 채팅방이 없습니다. [채팅방 등록] 에서 먼저 추가하세요.", level="warning"
            )
            return []
        return self.collect_rooms(rooms, translate, analyze, reporter)

    # ------------------------------------------------------------------
    def retry_pending(
        self,
        chat_room_id: int | None = None,
        limit: int = 300,
        reporter: ProgressReporter | None = None,
    ) -> tuple[int, int]:
        """번역/분석이 pending·failed 인 메시지만 다시 처리한다.

        NAVER WORKS 를 다시 읽지 않는다(원문은 이미 DB 에 있음).
        """
        reporter = reporter or NULL_REPORTER
        reporter.stage("미처리 항목 재시도")
        ok, fail = self.translator.translate_pending(chat_room_id, limit, reporter)
        reporter.log(f"번역 재시도: 성공 {ok}건 / 실패 {fail}건")
        a_ok, a_fail, tasks = self.analyzer.analyze_pending(chat_room_id, limit, reporter)
        reporter.log(f"분석 재시도: 성공 {a_ok}건 / 실패 {a_fail}건 / 업무 {tasks}건")
        return ok + a_ok, fail + a_fail

    # ------------------------------------------------------------------
    def _open_room(self, room: ChatRoom, reporter: ProgressReporter) -> Any:
        """채팅방을 열고 메시지 영역 Element 를 돌려준다."""
        if self.dummy_mode:
            reporter.log(f"[{room.name}] 테스트 모드 - 샘플 데이터를 사용합니다.")
            return None

        status = self.connector.check()
        if not status.is_ready:
            raise RuntimeError(status.display_text + (f" ({status.detail})" if status.detail else ""))

        window = self.connector.ensure_window(activate=True)
        handle = self.navigator.open_room(window, room.name)
        if not handle.opened:
            raise RuntimeError(handle.detail or "채팅방을 열지 못했습니다.")

        container = self.reader.find_container(window)
        if container is None:
            reporter.log(
                f"[{room.name}] 메시지 영역을 찾지 못했습니다. "
                "inspect_naverworks.py 로 UI 구조를 확인하세요.",
                level="warning",
            )
        return container

    @staticmethod
    def _emit_saved(messages: Sequence[Message], reporter: ProgressReporter) -> None:
        """저장 완료된 메시지를 하단 실시간 패널에 반영한다.

        탐색 단계에서 이미 hash 로 행이 만들어져 있으므로, 같은 행에 DB id 를
        연결하고 상태를 '저장됨' 으로 갱신한다.
        """
        for msg in messages:
            reporter.message_updated(
                {
                    "id": msg.id,
                    "hash": msg.message_hash,
                    "chat_room": msg.chat_room,
                    "datetime": msg.datetime,
                    "date": msg.date,
                    "time": msg.time,
                    "sender": msg.sender,
                    "original_text": msg.original_text,
                    "translation_status": msg.translation_status,
                    "analysis_status": msg.analysis_status,
                    "attachment_name": msg.attachment_name,
                    "stage": "saved",
                }
            )

    @staticmethod
    def _emit_duplicates(
        raws: Sequence[RawMessage],
        saved: Sequence[Message],
        reporter: ProgressReporter,
    ) -> None:
        """이미 DB 에 있어 저장하지 않은 메시지를 '중복' 으로 표시한다.

        (재번역/재수집 비용이 발생하지 않았음을 사용자가 눈으로 확인할 수 있게 한다)
        """
        saved_hashes = {m.message_hash for m in saved}
        for raw in raws:
            if raw.hash in saved_hashes:
                continue
            reporter.message_updated({"hash": raw.hash, "stage": "duplicate"})
