"""업무 의미 분석 (Model / Lot / Equipment / Issue / Action / Owner / DueDate).

번역과 분석의 상태를 분리한다(요구사항 20번).
    - 번역은 성공했는데 분석만 실패할 수 있다.
    - 다음 실행 시 analysis_status 가 pending/failed 인 것만 다시 처리한다.

정규식으로 먼저 뽑은 후보를 AI 에 힌트로 넘겨 토큰과 오류를 줄인다.
AI Key 가 없거나 호출이 실패해도 정규식 결과만으로 최소한의 분석 값을 채운다.
"""

from __future__ import annotations

from datetime import date as date_cls
from typing import Sequence

from ai.classifier import RuleClassifier, normalize_categories
from ai.client import AIClient, AIResponse
from ai.extractor import WorkInfoExtractor, parse_due_date
from ai.prompts import ANALYZE_SYSTEM, ANALYZE_USER_TEMPLATE
from ai.translator import chunked, format_context, room_info_text
from data.database import Database
from data.models import (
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


class Analyzer:
    """업무 정보 추출 + 자동 분류 + 미완료 업무 등록."""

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
        self.extractor = WorkInfoExtractor(self.settings)
        self.classifier = RuleClassifier(self.settings)
        collection = self.settings.section("collection")
        self.batch_size = int(collection.get("analyze_batch_size", 15))
        self.context_size = int(collection.get("context_messages", 20))
        self.max_context_chars = int(self.settings.get("ai.max_context_chars", 6000))

    # ------------------------------------------------------------------
    def analyze_messages(
        self,
        messages: Sequence[Message],
        room: ChatRoom | None = None,
        reporter: ProgressReporter | None = None,
    ) -> tuple[int, int, int]:
        """분석 후 DB 반영.

        Returns:
            (성공, 실패, 생성된 미완료 업무 수)
        """
        reporter = reporter or NULL_REPORTER
        targets = [m for m in messages if m.id is not None]
        if not targets:
            return 0, 0, 0

        use_ai = bool(self.settings.get("ai.enable_analysis", True)) and self.client.has_key
        if not use_ai:
            reporter.log("AI 분석을 건너뛰고 정규식 결과만 저장합니다.", level="warning")
            return self._apply_regex_only(targets, reporter)

        ok = fail = tasks = 0
        total = len(targets)
        done = 0

        for batch in chunked(targets, self.batch_size):
            reporter.raise_if_cancelled()
            ids = [m.id for m in batch if m.id is not None]
            self.db.mark_status(ids, "analysis", STATUS_PROCESSING)

            try:
                response = self._call(batch, room)
            except Exception as exc:
                logger.exception("분석 호출 중 예외")
                self.db.mark_status(ids, "analysis", STATUS_FAILED, str(exc))
                fail += len(batch)
                done += len(batch)
                reporter.progress(done, total, "분석")
                continue

            if not response.ok:
                # AI 실패 시에도 정규식 결과는 저장한다(원문/번역은 그대로 유지)
                reporter.log(f"분석 실패 {len(batch)}건: {response.error}", level="warning")
                partial_ok, partial_fail, partial_tasks = self._apply_regex_only(batch, reporter)
                # 상태는 failed 로 남겨 다음 실행에서 재시도할 수 있게 한다
                self.db.mark_status(ids, "analysis", STATUS_FAILED, response.error)
                ok += 0
                fail += len(batch)
                tasks += partial_tasks
            else:
                batch_ok, batch_fail, batch_tasks = self._apply(batch, response, reporter)
                ok += batch_ok
                fail += batch_fail
                tasks += batch_tasks

            done += len(batch)
            reporter.progress(done, total, "분석")

        logger.info("분석 완료: 성공 %s / 실패 %s / 업무 %s건", ok, fail, tasks)
        return ok, fail, tasks

    # ------------------------------------------------------------------
    def _call(self, batch: Sequence[Message], room: ChatRoom | None) -> AIResponse:
        context: list[Message] = []
        if room is not None and room.id is not None:
            earliest = min((m.datetime for m in batch if m.datetime), default=None)
            context = self.db.get_context_messages(
                room.id, limit=self.context_size, before_datetime=earliest
            )

        lines: list[str] = []
        texts: list[str] = []
        for msg in batch:
            source_text = msg.korean_translation or msg.original_text
            texts.append(source_text)
            reference = _reference_date(msg)
            hints = self.extractor.hints(f"{msg.original_text} {msg.korean_translation}", reference)
            lines.append(
                f"id={msg.id} | {msg.date} {msg.time} | {msg.sender}\n"
                f"  원문: {msg.original_text}\n"
                f"  번역: {msg.korean_translation}\n"
                f"  정규식 후보: {hints.as_prompt()}"
            )

        user_prompt = ANALYZE_USER_TEMPLATE.format(
            today=date_cls.today().strftime("%Y-%m-%d"),
            room_info=room_info_text(room),
            glossary=self.glossary.prompt_block(texts) or "(해당 용어 없음)",
            context=format_context(context, self.max_context_chars),
            targets="\n".join(lines),
            count=len(batch),
        )
        return self.client.chat_json(
            system_prompt=ANALYZE_SYSTEM, user_prompt=user_prompt, purpose="analyze"
        )

    # ------------------------------------------------------------------
    def _apply(
        self, batch: Sequence[Message], response: AIResponse, reporter: ProgressReporter
    ) -> tuple[int, int, int]:
        results = response.data.get("results") if isinstance(response.data, dict) else None
        if not isinstance(results, list):
            ids = [m.id for m in batch if m.id is not None]
            self.db.mark_status(ids, "analysis", STATUS_FAILED, "응답 형식 오류")
            return 0, len(batch), 0

        by_id: dict[int, dict] = {}
        for item in results:
            if not isinstance(item, dict):
                continue
            try:
                by_id[int(item.get("id"))] = item
            except (TypeError, ValueError):
                continue

        ok = fail = tasks = 0
        for msg in batch:
            if msg.id is None:
                continue
            item = by_id.get(msg.id)
            reference = _reference_date(msg)
            combined_text = f"{msg.original_text} {msg.korean_translation}"
            hints = self.extractor.hints(combined_text, reference)

            if not item:
                self.db.mark_status([msg.id], "analysis", STATUS_FAILED, "결과 누락")
                fail += 1
                continue

            fields = {
                # 정규식 후보를 우선하되, 비어 있으면 AI 값을 쓴다
                "model": hints.model or str(item.get("model", "") or "").strip(),
                "lot": hints.lot or str(item.get("lot", "") or "").strip(),
                "equipment": hints.equipment or str(item.get("equipment", "") or "").strip(),
                "process": str(item.get("process", "") or "").strip() or hints.process,
                "issue": str(item.get("issue", "") or "").strip(),
                "action": str(item.get("action", "") or "").strip(),
                "owner": str(item.get("owner", "") or "").strip() or hints.owner,
                "due_date": parse_due_date(str(item.get("due_date", "") or ""), reference)
                or hints.due_date,
            }
            category, importance = self.classifier.fill_missing(
                combined_text,
                normalize_categories(str(item.get("category", "") or "")) or msg.category,
                str(item.get("importance", "") or "") or msg.importance,
            )
            fields["category"] = category
            fields["importance"] = importance

            self.db.update_analysis(msg.id, fields)
            ok += 1

            merged = self._merged_message(msg, fields)
            if bool(item.get("is_open_task")) or self.extractor.is_open_task(combined_text):
                title = str(item.get("task_title", "") or "").strip()
                task = self.extractor.build_task(merged, title)
                if task and self.db.upsert_task(task):
                    tasks += 1

            reporter.message_updated(
                {
                    "id": msg.id,
                    "chat_room": msg.chat_room,
                    "datetime": msg.datetime,
                    "sender": msg.sender,
                    "original_text": msg.original_text,
                    "korean_translation": msg.korean_translation,
                    "category": category,
                    "importance": importance,
                    "model": fields["model"],
                    "lot": fields["lot"],
                    "equipment": fields["equipment"],
                    "issue": fields["issue"],
                    "action": fields["action"],
                    "analysis_status": STATUS_COMPLETED,
                }
            )
        return ok, fail, tasks

    # ------------------------------------------------------------------
    def _apply_regex_only(
        self, batch: Sequence[Message], reporter: ProgressReporter
    ) -> tuple[int, int, int]:
        """AI 없이 정규식 + 규칙만으로 채운다(비용 0)."""
        ok = tasks = 0
        for msg in batch:
            if msg.id is None:
                continue
            reference = _reference_date(msg)
            combined_text = f"{msg.original_text} {msg.korean_translation}"
            hints = self.extractor.hints(combined_text, reference)
            category, importance = self.classifier.fill_missing(
                combined_text, msg.category, msg.importance
            )
            fields = hints.to_fields()
            fields.update({"category": category, "importance": importance})

            # 상태를 completed 로 바꾸지 않고 값만 채운다 => 나중에 AI 재분석 가능
            with self.db.transaction() as conn:
                conn.execute(
                    """UPDATE messages SET model=?, lot=?, equipment=?, process=?,
                           owner=?, due_date=?, category=?, importance=?, updated_at=datetime('now','localtime')
                       WHERE id=?""",
                    (
                        fields["model"], fields["lot"], fields["equipment"], fields["process"],
                        fields["owner"], fields["due_date"], category, importance, msg.id,
                    ),
                )
            ok += 1

            merged = self._merged_message(msg, fields)
            if self.extractor.is_open_task(combined_text):
                task = self.extractor.build_task(merged)
                if task and self.db.upsert_task(task):
                    tasks += 1

            reporter.message_updated(
                {
                    "id": msg.id,
                    "chat_room": msg.chat_room,
                    "datetime": msg.datetime,
                    "sender": msg.sender,
                    "original_text": msg.original_text,
                    "korean_translation": msg.korean_translation,
                    "category": category,
                    "importance": importance,
                    "model": fields["model"],
                    "lot": fields["lot"],
                }
            )
        return ok, 0, tasks

    @staticmethod
    def _merged_message(msg: Message, fields: dict[str, str]) -> Message:
        merged = Message(**msg.to_dict())
        for key, value in fields.items():
            if hasattr(merged, key):
                setattr(merged, key, value)
        return merged

    # ------------------------------------------------------------------
    def analyze_pending(
        self,
        chat_room_id: int | None = None,
        limit: int = 300,
        reporter: ProgressReporter | None = None,
    ) -> tuple[int, int, int]:
        pending = self.db.get_pending_messages(
            stage="analysis", chat_room_id=chat_room_id, limit=limit
        )
        if not pending:
            return 0, 0, 0
        room = self.db.get_chat_room(chat_room_id) if chat_room_id else None
        if room is None and pending:
            room = self.db.get_chat_room(pending[0].chat_room_id or 0)
        return self.analyze_messages(pending, room, reporter)


def _reference_date(msg: Message) -> date_cls:
    """'내일' 같은 표현을 계산할 때 기준이 되는 날짜(메시지 작성일)."""
    if msg.date:
        try:
            return date_cls.fromisoformat(msg.date)
        except ValueError:
            pass
    return date_cls.today()
