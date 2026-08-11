"""문맥 기반 번역.

핵심
    - 신규 메시지만 번역한다. (translation_status 가 pending/failed 인 것만)
    - 기존 DB 의 최근 메시지 10~30개를 Context 로 함께 보내되,
      **그 메시지들은 절대 다시 번역하지 않는다.**
    - 신규 메시지는 Batch(기본 15건)로 묶어 호출 횟수를 줄인다.
    - 번역 결과는 즉시 DB 에 반영하고, 실시간 패널로 흘려보낸다.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from ai.client import AIClient, AIResponse
from ai.prompts import TRANSLATE_SYSTEM, TRANSLATE_USER_TEMPLATE
from data.database import Database
from data.models import (
    IMPORTANCE_LEVELS,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PROCESSING,
    ChatRoom,
    Message,
)
from utils.config import Glossary, Settings, load_glossary, load_settings
from utils.logger import get_logger
from utils.progress import NULL_REPORTER, ProgressReporter

logger = get_logger(__name__)


def chunked(items: Sequence[Message], size: int) -> Iterable[list[Message]]:
    size = max(1, size)
    for i in range(0, len(items), size):
        yield list(items[i : i + size])


def format_context(messages: Sequence[Message], max_chars: int) -> str:
    """문맥 블록을 만든다(길면 최근 것부터 남기고 잘라낸다)."""
    if not messages:
        return "(이전 대화 없음)"
    lines: list[str] = []
    total = 0
    for msg in reversed(messages):  # 최근 것부터 채운다
        translated = msg.korean_translation or msg.original_text
        line = f"- {msg.time} {msg.sender}: {translated}"
        if total + len(line) > max_chars:
            break
        lines.append(line)
        total += len(line)
    return "\n".join(reversed(lines)) if lines else "(이전 대화 없음)"


def format_targets(messages: Sequence[Message]) -> str:
    lines = []
    for msg in messages:
        attachment = f" [첨부: {msg.attachment_name}]" if msg.attachment_exists else ""
        lines.append(f"id={msg.id} | {msg.date} {msg.time} | {msg.sender} | {msg.original_text}{attachment}")
    return "\n".join(lines)


def room_info_text(room: ChatRoom | None) -> str:
    if room is None:
        return "(정보 없음)"
    parts = [f"이름: {room.name}"]
    if room.department:
        parts.append(f"부서: {room.department}")
    if room.process:
        parts.append(f"공정: {room.process}")
    if room.main_members:
        parts.append(f"주요 멤버: {room.main_members}")
    if room.language and room.language != "auto":
        parts.append(f"주 사용 언어: {room.language}")
    return " / ".join(parts)


def normalize_importance(value: str) -> str:
    value = (value or "").strip()
    for level in IMPORTANCE_LEVELS:
        if value.lower() == level.lower():
            return level
    return "Normal"


class Translator:
    """문맥 기반 배치 번역기."""

    def __init__(
        self,
        db: Database,
        client: AIClient | None = None,
        settings: Settings | None = None,
        glossary: Glossary | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or load_settings()
        self.client = client or AIClient(self.settings)
        self.glossary = glossary or load_glossary(self.settings)
        collection = self.settings.section("collection")
        self.batch_size = int(collection.get("translate_batch_size", 15))
        self.context_size = int(collection.get("context_messages", 20))
        self.max_context_chars = int(self.settings.get("ai.max_context_chars", 6000))

    # ------------------------------------------------------------------
    def translate_messages(
        self,
        messages: Sequence[Message],
        room: ChatRoom | None = None,
        reporter: ProgressReporter | None = None,
    ) -> tuple[int, int]:
        """메시지 목록을 번역해 DB 에 반영한다.

        Returns:
            (성공 건수, 실패 건수)
        """
        reporter = reporter or NULL_REPORTER
        targets = [m for m in messages if m.id is not None]
        if not targets:
            return 0, 0

        if not bool(self.settings.get("ai.enable_translation", True)):
            reporter.log("설정에서 번역이 꺼져 있어 건너뜁니다.", level="warning")
            return 0, 0

        if not self.client.has_key:
            reporter.log(
                "OpenAI API Key 가 없어 번역을 건너뜁니다. 원문은 그대로 보존됩니다.",
                level="warning",
            )
            self.db.mark_status(
                [m.id for m in targets if m.id], "translation", STATUS_FAILED, "API Key 없음"
            )
            self._emit_failures(targets, reporter)
            return 0, len(targets)

        ok_count = 0
        fail_count = 0
        total = len(targets)
        done = 0

        for batch in chunked(targets, self.batch_size):
            reporter.raise_if_cancelled()
            ids = [m.id for m in batch if m.id is not None]
            self.db.mark_status(ids, "translation", STATUS_PROCESSING)

            try:
                response = self._call(batch, room)
            except Exception as exc:  # 예상치 못한 오류에도 원문은 유지된다
                logger.exception("번역 호출 중 예외")
                self.db.mark_status(ids, "translation", STATUS_FAILED, str(exc))
                fail_count += len(batch)
                done += len(batch)
                reporter.progress(done, total, "번역")
                continue

            if not response.ok:
                self.db.mark_status(ids, "translation", STATUS_FAILED, response.error)
                fail_count += len(batch)
                self._emit_failures(batch, reporter)
                reporter.log(
                    f"번역 실패 {len(batch)}건 (원문은 보존됨): {response.error}", level="error"
                )
            else:
                batch_ok, batch_fail = self._apply(batch, response, reporter)
                ok_count += batch_ok
                fail_count += batch_fail

            done += len(batch)
            reporter.progress(done, total, "번역")

        logger.info("번역 완료: 성공 %s건 / 실패 %s건", ok_count, fail_count)
        return ok_count, fail_count

    @staticmethod
    def _emit_failures(batch: Sequence[Message], reporter: ProgressReporter) -> None:
        """번역에 실패한 메시지를 실시간 패널에 '번역 실패' 로 표시한다."""
        for msg in batch:
            reporter.message_updated(
                {
                    "id": msg.id,
                    "hash": msg.message_hash,
                    "chat_room": msg.chat_room,
                    "datetime": msg.datetime,
                    "sender": msg.sender,
                    "original_text": msg.original_text,
                    "translation_status": STATUS_FAILED,
                }
            )

    # ------------------------------------------------------------------
    def _call(self, batch: Sequence[Message], room: ChatRoom | None) -> AIResponse:
        context: list[Message] = []
        if room is not None and room.id is not None:
            earliest = min((m.datetime for m in batch if m.datetime), default=None)
            context = self.db.get_context_messages(
                room.id, limit=self.context_size, before_datetime=earliest
            )

        texts = [m.original_text for m in batch]
        user_prompt = TRANSLATE_USER_TEMPLATE.format(
            room_info=room_info_text(room),
            glossary=self.glossary.prompt_block(texts) or "(해당 용어 없음)",
            context=format_context(context, self.max_context_chars),
            targets=format_targets(batch),
            count=len(batch),
        )
        return self.client.chat_json(
            system_prompt=TRANSLATE_SYSTEM, user_prompt=user_prompt, purpose="translate"
        )

    def _apply(
        self, batch: Sequence[Message], response: AIResponse, reporter: ProgressReporter
    ) -> tuple[int, int]:
        results = response.data.get("results") if isinstance(response.data, dict) else None
        if not isinstance(results, list):
            ids = [m.id for m in batch if m.id is not None]
            self.db.mark_status(ids, "translation", STATUS_FAILED, "응답 형식 오류")
            return 0, len(batch)

        by_id: dict[int, dict] = {}
        for item in results:
            if not isinstance(item, dict):
                continue
            try:
                by_id[int(item.get("id"))] = item
            except (TypeError, ValueError):
                continue

        ok = 0
        fail = 0
        for msg in batch:
            if msg.id is None:
                continue
            item = by_id.get(msg.id)
            if not item:
                self.db.mark_status([msg.id], "translation", STATUS_FAILED, "결과 누락")
                fail += 1
                continue

            translation = str(item.get("korean_translation", "") or "").strip()
            if not translation:
                self.db.mark_status([msg.id], "translation", STATUS_FAILED, "번역문 없음")
                fail += 1
                continue

            fields = {
                "korean_translation": translation,
                "business_meaning": str(item.get("business_meaning", "") or "").strip(),
                "uncertain_expression": str(item.get("uncertain", "") or "").strip(),
                "language": str(item.get("language", "") or "").strip(),
                "category": str(item.get("category", "") or "").strip(),
                "importance": normalize_importance(str(item.get("importance", ""))),
            }
            self.db.update_translation(msg.id, fields)
            ok += 1

            # 실시간 패널 갱신
            reporter.message_updated(
                {
                    "id": msg.id,
                    "chat_room": msg.chat_room,
                    "datetime": msg.datetime,
                    "sender": msg.sender,
                    "original_text": msg.original_text,
                    "korean_translation": translation,
                    "business_meaning": fields["business_meaning"],
                    "importance": fields["importance"],
                    "category": fields["category"],
                    "translation_status": STATUS_COMPLETED,
                }
            )
        return ok, fail

    # ------------------------------------------------------------------
    def translate_pending(
        self,
        chat_room_id: int | None = None,
        limit: int = 300,
        reporter: ProgressReporter | None = None,
    ) -> tuple[int, int]:
        """DB 에 남아 있는 pending / failed 메시지를 다시 번역한다.

        completed 는 절대 대상에 포함되지 않으므로 재번역 비용이 발생하지 않는다.
        """
        pending = self.db.get_pending_messages(
            stage="translation", chat_room_id=chat_room_id, limit=limit
        )
        if not pending:
            return 0, 0
        room = self.db.get_chat_room(chat_room_id) if chat_room_id else None
        if room is None and pending:
            room = self.db.get_chat_room(pending[0].chat_room_id or 0)
        return self.translate_messages(pending, room, reporter)
