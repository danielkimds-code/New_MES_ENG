"""SQLite 데이터베이스 계층.

핵심 원칙
    1. 원문은 절대 삭제하지 않는다.
    2. message_hash 는 UNIQUE 이므로 같은 메시지는 두 번 저장되지 않는다.
       => 재수집이 발생해도 중복 저장/재번역이 일어나지 않는다.
    3. 원문 저장(commit) 이 끝난 뒤에 번역을 시작한다.
    4. 스레드마다 별도 커넥션을 사용한다(GUI 워커 스레드 대응).
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import date as date_cls
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from data.models import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PENDING,
    ChatRoom,
    Checkpoint,
    Message,
    RawMessage,
    Task,
    now_iso,
)
from utils.logger import get_logger
from utils.paths import ensure_parent

logger = get_logger(__name__)

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_rooms (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    room_key        TEXT    NOT NULL UNIQUE,
    name            TEXT    NOT NULL,
    department      TEXT    DEFAULT '',
    process         TEXT    DEFAULT '',
    main_members    TEXT    DEFAULT '',
    language        TEXT    DEFAULT 'auto',
    enabled         INTEGER DEFAULT 1,
    start_mode      TEXT    DEFAULT 'today',
    start_datetime  TEXT    DEFAULT '',
    max_scroll      INTEGER DEFAULT 0,
    last_checked_at TEXT    DEFAULT '',
    created_at      TEXT    DEFAULT '',
    updated_at      TEXT    DEFAULT ''
);

CREATE TABLE IF NOT EXISTS messages (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_room_id         INTEGER REFERENCES chat_rooms(id) ON DELETE SET NULL,
    chat_room            TEXT    DEFAULT '',
    message_id           TEXT    DEFAULT '',
    message_hash         TEXT    NOT NULL UNIQUE,
    date                 TEXT    DEFAULT '',
    time                 TEXT    DEFAULT '',
    datetime             TEXT    DEFAULT '',
    sender               TEXT    DEFAULT '',
    language             TEXT    DEFAULT '',
    original_text        TEXT    DEFAULT '',
    korean_translation   TEXT    DEFAULT '',
    business_meaning     TEXT    DEFAULT '',
    uncertain_expression TEXT    DEFAULT '',
    category             TEXT    DEFAULT '',
    importance           TEXT    DEFAULT '',
    model                TEXT    DEFAULT '',
    lot                  TEXT    DEFAULT '',
    equipment            TEXT    DEFAULT '',
    process              TEXT    DEFAULT '',
    issue                TEXT    DEFAULT '',
    action               TEXT    DEFAULT '',
    owner                TEXT    DEFAULT '',
    due_date             TEXT    DEFAULT '',
    attachment_exists    INTEGER DEFAULT 0,
    attachment_name      TEXT    DEFAULT '',
    translation_status   TEXT    DEFAULT 'pending',
    analysis_status      TEXT    DEFAULT 'pending',
    translation_error    TEXT    DEFAULT '',
    analysis_error       TEXT    DEFAULT '',
    source               TEXT    DEFAULT '',
    collected_at         TEXT    DEFAULT '',
    created_at           TEXT    DEFAULT '',
    updated_at           TEXT    DEFAULT ''
);

CREATE TABLE IF NOT EXISTS checkpoints (
    chat_room_id      INTEGER PRIMARY KEY REFERENCES chat_rooms(id) ON DELETE CASCADE,
    chat_room_name    TEXT DEFAULT '',
    last_message_id   TEXT DEFAULT '',
    last_message_hash TEXT DEFAULT '',
    last_datetime     TEXT DEFAULT '',
    last_sender       TEXT DEFAULT '',
    last_text         TEXT DEFAULT '',
    last_processed_at TEXT DEFAULT '',
    updated_at        TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS tasks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      INTEGER REFERENCES messages(id) ON DELETE CASCADE,
    chat_room_id    INTEGER,
    chat_room       TEXT DEFAULT '',
    title           TEXT DEFAULT '',
    detail          TEXT DEFAULT '',
    owner           TEXT DEFAULT '',
    due_date        TEXT DEFAULT '',
    status          TEXT DEFAULT 'Open',
    importance      TEXT DEFAULT '',
    source_datetime TEXT DEFAULT '',
    created_at      TEXT DEFAULT '',
    updated_at      TEXT DEFAULT '',
    UNIQUE(message_id, title)
);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT DEFAULT '',
    updated_at TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_messages_room_dt   ON messages(chat_room_id, datetime);
CREATE INDEX IF NOT EXISTS idx_messages_datetime  ON messages(datetime);
CREATE INDEX IF NOT EXISTS idx_messages_date      ON messages(date);
CREATE INDEX IF NOT EXISTS idx_messages_trans     ON messages(translation_status);
CREATE INDEX IF NOT EXISTS idx_messages_analysis  ON messages(analysis_status);
CREATE INDEX IF NOT EXISTS idx_messages_sender    ON messages(sender);
CREATE INDEX IF NOT EXISTS idx_tasks_status       ON tasks(status);
"""


class Database:
    """SQLite 접근 객체. 스레드별 커넥션을 사용한다."""

    def __init__(self, db_path: str | Path) -> None:
        self.path = ensure_parent(db_path)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self.initialize()

    # -- 커넥션 ----------------------------------------------------------
    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """쓰기 트랜잭션. 예외 발생 시 롤백한다."""
        with self._write_lock:
            conn = self.conn
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def initialize(self) -> None:
        with self.transaction() as conn:
            conn.executescript(_SCHEMA)
        self.set_setting("schema_version", str(SCHEMA_VERSION), only_if_missing=True)
        logger.info("DB 준비 완료: %s", self.path)

    # -- settings KV ------------------------------------------------------
    def get_setting(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str, only_if_missing: bool = False) -> None:
        if only_if_missing and self.get_setting(key, "__missing__") != "__missing__":
            return
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, now_iso()),
            )

    # ------------------------------------------------------------------
    # 채팅방
    # ------------------------------------------------------------------
    def upsert_chat_room(self, room: ChatRoom) -> ChatRoom:
        ts = now_iso()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM chat_rooms WHERE room_key=?", (room.room_key,)
            ).fetchone()
            if existing:
                room.id = existing["id"]
                conn.execute(
                    """UPDATE chat_rooms SET name=?, department=?, process=?, main_members=?,
                           language=?, enabled=?, start_mode=?, start_datetime=?, max_scroll=?,
                           updated_at=?
                       WHERE id=?""",
                    (
                        room.name, room.department, room.process, room.main_members,
                        room.language, int(room.enabled), room.start_mode,
                        room.start_datetime, room.max_scroll, ts, room.id,
                    ),
                )
            else:
                cur = conn.execute(
                    """INSERT INTO chat_rooms
                       (room_key, name, department, process, main_members, language, enabled,
                        start_mode, start_datetime, max_scroll, last_checked_at, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        room.room_key, room.name, room.department, room.process,
                        room.main_members, room.language, int(room.enabled),
                        room.start_mode, room.start_datetime, room.max_scroll,
                        room.last_checked_at, ts, ts,
                    ),
                )
                room.id = int(cur.lastrowid or 0)
        logger.info("채팅방 저장: %s (id=%s)", room.name, room.id)
        return room

    def list_chat_rooms(self, enabled_only: bool = False) -> list[ChatRoom]:
        sql = "SELECT * FROM chat_rooms"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY id"
        return [ChatRoom.from_row(r) for r in self.conn.execute(sql).fetchall()]

    def get_chat_room(self, chat_room_id: int) -> ChatRoom | None:
        row = self.conn.execute("SELECT * FROM chat_rooms WHERE id=?", (chat_room_id,)).fetchone()
        return ChatRoom.from_row(row) if row else None

    def get_chat_room_by_key(self, room_key: str) -> ChatRoom | None:
        row = self.conn.execute(
            "SELECT * FROM chat_rooms WHERE room_key=? OR name=?", (room_key, room_key)
        ).fetchone()
        return ChatRoom.from_row(row) if row else None

    def delete_chat_room(self, chat_room_id: int) -> None:
        """채팅방 등록만 해제한다. 수집된 원문 메시지는 삭제하지 않는다."""
        with self.transaction() as conn:
            conn.execute("DELETE FROM checkpoints WHERE chat_room_id=?", (chat_room_id,))
            conn.execute("DELETE FROM chat_rooms WHERE id=?", (chat_room_id,))
        logger.info("채팅방 등록 해제: id=%s (메시지 원문은 보존됨)", chat_room_id)

    def touch_chat_room(self, chat_room_id: int) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE chat_rooms SET last_checked_at=?, updated_at=? WHERE id=?",
                (now_iso(), now_iso(), chat_room_id),
            )

    # ------------------------------------------------------------------
    # 메시지
    # ------------------------------------------------------------------
    def hash_exists(self, message_hash: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM messages WHERE message_hash=? LIMIT 1", (message_hash,)
        ).fetchone()
        return row is not None

    def existing_hashes(self, hashes: Sequence[str]) -> set[str]:
        """주어진 hash 중 이미 DB 에 있는 것만 돌려준다(중복 판정용)."""
        found: set[str] = set()
        if not hashes:
            return found
        chunk = 500
        for i in range(0, len(hashes), chunk):
            part = hashes[i : i + chunk]
            placeholders = ",".join("?" * len(part))
            rows = self.conn.execute(
                f"SELECT message_hash FROM messages WHERE message_hash IN ({placeholders})",
                part,
            ).fetchall()
            found.update(r["message_hash"] for r in rows)
        return found

    def insert_raw_messages(
        self,
        raws: Iterable[RawMessage],
        chat_room: ChatRoom,
        source: str = "",
    ) -> tuple[list[int], int]:
        """원문 메시지를 저장한다 (번역 전 단계, 즉시 commit).

        Returns:
            (새로 저장된 message id 목록, 중복으로 건너뛴 건수)
        """
        ts = now_iso()
        inserted: list[int] = []
        duplicates = 0
        with self.transaction() as conn:
            for raw in raws:
                if not raw.is_valid():
                    continue
                cur = conn.execute(
                    """INSERT OR IGNORE INTO messages
                       (chat_room_id, chat_room, message_id, message_hash, date, time, datetime,
                        sender, original_text, attachment_exists, attachment_name,
                        translation_status, analysis_status, source, collected_at,
                        created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        chat_room.id, chat_room.name, raw.message_id, raw.hash,
                        raw.date, raw.time, raw.datetime_str, raw.sender, raw.text,
                        int(raw.attachment_exists), raw.attachment_name,
                        STATUS_PENDING, STATUS_PENDING, source or raw.source, ts, ts, ts,
                    ),
                )
                if cur.rowcount:
                    inserted.append(int(cur.lastrowid or 0))
                else:
                    duplicates += 1
        return inserted, duplicates

    def get_message(self, message_id: int) -> Message | None:
        row = self.conn.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        return Message.from_row(row) if row else None

    def get_messages_by_ids(self, ids: Sequence[int]) -> list[Message]:
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        rows = self.conn.execute(
            f"SELECT * FROM messages WHERE id IN ({placeholders}) ORDER BY datetime, id", ids
        ).fetchall()
        return [Message.from_row(r) for r in rows]

    def get_pending_messages(
        self,
        stage: str = "translation",
        chat_room_id: int | None = None,
        limit: int = 500,
        include_failed: bool = True,
    ) -> list[Message]:
        """번역/분석이 필요한 메시지를 가져온다.

        completed 는 절대 포함하지 않는다 => 재번역/재분석에 따른 API 비용이 발생하지 않음.
        """
        column = "translation_status" if stage == "translation" else "analysis_status"
        statuses = [STATUS_PENDING]
        if include_failed:
            statuses.append(STATUS_FAILED)
        placeholders = ",".join("?" * len(statuses))
        sql = f"SELECT * FROM messages WHERE {column} IN ({placeholders})"
        params: list[Any] = list(statuses)
        if stage == "analysis":
            # 번역이 끝난 메시지만 분석 대상으로 삼는다
            sql += " AND translation_status=?"
            params.append(STATUS_COMPLETED)
        if chat_room_id is not None:
            sql += " AND chat_room_id=?"
            params.append(chat_room_id)
        sql += " ORDER BY datetime, id LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [Message.from_row(r) for r in rows]

    def get_context_messages(
        self, chat_room_id: int, limit: int = 20, before_datetime: str | None = None
    ) -> list[Message]:
        """문맥 참고용 - 이미 번역이 완료된 최근 메시지.

        이 메시지들은 다시 번역하지 않고 Context 로만 사용한다.
        """
        sql = (
            "SELECT * FROM messages WHERE chat_room_id=? AND translation_status=? "
            "AND korean_translation != ''"
        )
        params: list[Any] = [chat_room_id, STATUS_COMPLETED]
        if before_datetime:
            sql += " AND datetime < ?"
            params.append(before_datetime)
        sql += " ORDER BY datetime DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return list(reversed([Message.from_row(r) for r in rows]))

    def mark_status(
        self, message_ids: Sequence[int], stage: str, status: str, error: str = ""
    ) -> None:
        if not message_ids:
            return
        column = "translation_status" if stage == "translation" else "analysis_status"
        err_column = "translation_error" if stage == "translation" else "analysis_error"
        placeholders = ",".join("?" * len(message_ids))
        with self.transaction() as conn:
            conn.execute(
                f"UPDATE messages SET {column}=?, {err_column}=?, updated_at=? "
                f"WHERE id IN ({placeholders})",
                [status, error[:500], now_iso(), *message_ids],
            )

    def update_translation(self, message_id: int, fields: dict[str, Any]) -> None:
        """번역 결과 저장. 원문 컬럼은 절대 덮어쓰지 않는다."""
        allowed = {
            "korean_translation", "business_meaning", "uncertain_expression",
            "language", "category", "importance",
        }
        self._update_fields(message_id, fields, allowed, "translation")

    def update_analysis(self, message_id: int, fields: dict[str, Any]) -> None:
        allowed = {
            "model", "lot", "equipment", "process", "issue", "action",
            "owner", "due_date", "category", "importance",
        }
        self._update_fields(message_id, fields, allowed, "analysis")

    def _update_fields(
        self, message_id: int, fields: dict[str, Any], allowed: set[str], stage: str
    ) -> None:
        payload = {k: v for k, v in fields.items() if k in allowed and v is not None}
        status_col = "translation_status" if stage == "translation" else "analysis_status"
        err_col = "translation_error" if stage == "translation" else "analysis_error"
        assignments = ", ".join(f"{k}=?" for k in payload)
        sql_parts = [p for p in [assignments] if p]
        sql_parts.append(f"{status_col}=?")
        sql_parts.append(f"{err_col}=?")
        sql_parts.append("updated_at=?")
        sql = f"UPDATE messages SET {', '.join(sql_parts)} WHERE id=?"
        params = [*payload.values(), STATUS_COMPLETED, "", now_iso(), message_id]
        with self.transaction() as conn:
            conn.execute(sql, params)

    def reset_for_retranslation(
        self,
        message_ids: Sequence[int] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        chat_room_id: int | None = None,
        include_analysis: bool = True,
    ) -> int:
        """사용자가 명시적으로 요청한 경우에만 호출되는 재번역 준비.

        상태만 pending 으로 되돌린다. 원문은 그대로 유지된다.
        """
        where: list[str] = []
        params: list[Any] = []
        if message_ids:
            where.append(f"id IN ({','.join('?' * len(message_ids))})")
            params.extend(message_ids)
        if date_from:
            where.append("date >= ?")
            params.append(date_from)
        if date_to:
            where.append("date <= ?")
            params.append(date_to)
        if chat_room_id is not None:
            where.append("chat_room_id = ?")
            params.append(chat_room_id)
        clause = f" WHERE {' AND '.join(where)}" if where else ""

        sets = ["translation_status=?", "translation_error=''"]
        set_params: list[Any] = [STATUS_PENDING]
        if include_analysis:
            sets.append("analysis_status=?")
            set_params.append(STATUS_PENDING)
        sets.append("updated_at=?")
        set_params.append(now_iso())

        with self.transaction() as conn:
            cur = conn.execute(
                f"UPDATE messages SET {', '.join(sets)}{clause}", [*set_params, *params]
            )
            count = cur.rowcount
        logger.warning("재번역 대상 %s건을 pending 으로 되돌렸습니다.", count)
        return count

    # ------------------------------------------------------------------
    # 검색 / 통계
    # ------------------------------------------------------------------
    def search_messages(
        self,
        keyword: str = "",
        chat_room_id: int | None = None,
        sender: str = "",
        date_from: str = "",
        date_to: str = "",
        category: str = "",
        importance: str = "",
        model: str = "",
        lot: str = "",
        equipment: str = "",
        process: str = "",
        limit: int = 500,
    ) -> list[Message]:
        where: list[str] = []
        params: list[Any] = []

        if keyword:
            like = f"%{keyword}%"
            where.append(
                "(original_text LIKE ? OR korean_translation LIKE ? OR business_meaning LIKE ? "
                "OR issue LIKE ? OR action LIKE ? OR model LIKE ? OR lot LIKE ? "
                "OR equipment LIKE ? OR sender LIKE ?)"
            )
            params.extend([like] * 9)
        if chat_room_id is not None:
            where.append("chat_room_id=?")
            params.append(chat_room_id)
        for column, value in (
            ("sender", sender), ("category", category), ("importance", importance),
            ("model", model), ("lot", lot), ("equipment", equipment), ("process", process),
        ):
            if value:
                where.append(f"{column} LIKE ?")
                params.append(f"%{value}%")
        if date_from:
            where.append("date >= ?")
            params.append(date_from)
        if date_to:
            where.append("date <= ?")
            params.append(date_to)

        clause = f" WHERE {' AND '.join(where)}" if where else ""
        sql = f"SELECT * FROM messages{clause} ORDER BY datetime DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [Message.from_row(r) for r in rows]

    def messages_for_date(self, day: str | None = None, chat_room_id: int | None = None) -> list[Message]:
        day = day or date_cls.today().strftime("%Y-%m-%d")
        sql = "SELECT * FROM messages WHERE date=?"
        params: list[Any] = [day]
        if chat_room_id is not None:
            sql += " AND chat_room_id=?"
            params.append(chat_room_id)
        sql += " ORDER BY datetime, id"
        rows = self.conn.execute(sql, params).fetchall()
        return [Message.from_row(r) for r in rows]

    def messages_between(self, start: str, end: str) -> list[Message]:
        rows = self.conn.execute(
            "SELECT * FROM messages WHERE date BETWEEN ? AND ? ORDER BY datetime, id",
            (start, end),
        ).fetchall()
        return [Message.from_row(r) for r in rows]

    def all_messages(self, limit: int | None = None) -> list[Message]:
        sql = "SELECT * FROM messages ORDER BY datetime, id"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [Message.from_row(r) for r in self.conn.execute(sql).fetchall()]

    def recent_messages(self, limit: int = 200, chat_room_id: int | None = None) -> list[Message]:
        sql = "SELECT * FROM messages"
        params: list[Any] = []
        if chat_room_id is not None:
            sql += " WHERE chat_room_id=?"
            params.append(chat_room_id)
        sql += " ORDER BY datetime DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return list(reversed([Message.from_row(r) for r in rows]))

    def stats(self) -> dict[str, int]:
        conn = self.conn
        def scalar(sql: str, params: Sequence[Any] = ()) -> int:
            row = conn.execute(sql, params).fetchone()
            return int(row[0]) if row and row[0] is not None else 0

        today = date_cls.today().strftime("%Y-%m-%d")
        week_ago = (date_cls.today() - timedelta(days=7)).strftime("%Y-%m-%d")
        return {
            "total": scalar("SELECT COUNT(*) FROM messages"),
            "today": scalar("SELECT COUNT(*) FROM messages WHERE date=?", (today,)),
            "week": scalar("SELECT COUNT(*) FROM messages WHERE date>=?", (week_ago,)),
            "translation_pending": scalar(
                "SELECT COUNT(*) FROM messages WHERE translation_status=?", (STATUS_PENDING,)
            ),
            "translation_failed": scalar(
                "SELECT COUNT(*) FROM messages WHERE translation_status=?", (STATUS_FAILED,)
            ),
            "translation_completed": scalar(
                "SELECT COUNT(*) FROM messages WHERE translation_status=?", (STATUS_COMPLETED,)
            ),
            "analysis_pending": scalar(
                "SELECT COUNT(*) FROM messages WHERE analysis_status=?", (STATUS_PENDING,)
            ),
            "analysis_failed": scalar(
                "SELECT COUNT(*) FROM messages WHERE analysis_status=?", (STATUS_FAILED,)
            ),
            "open_tasks": scalar("SELECT COUNT(*) FROM tasks WHERE status!='Done'"),
            "chat_rooms": scalar("SELECT COUNT(*) FROM chat_rooms"),
        }

    def room_stats(self, chat_room_id: int) -> dict[str, Any]:
        conn = self.conn
        row = conn.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN translation_status='pending' THEN 1 ELSE 0 END) AS pending,
                      SUM(CASE WHEN translation_status='failed'  THEN 1 ELSE 0 END) AS failed,
                      MAX(datetime) AS last_dt
               FROM messages WHERE chat_room_id=?""",
            (chat_room_id,),
        ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "pending": int(row["pending"] or 0),
            "failed": int(row["failed"] or 0),
            "last_datetime": row["last_dt"] or "",
        }

    # ------------------------------------------------------------------
    # Checkpoint
    # ------------------------------------------------------------------
    def get_checkpoint(self, chat_room_id: int) -> Checkpoint | None:
        row = self.conn.execute(
            "SELECT * FROM checkpoints WHERE chat_room_id=?", (chat_room_id,)
        ).fetchone()
        return Checkpoint.from_row(row) if row else None

    def save_checkpoint(self, cp: Checkpoint) -> None:
        ts = now_iso()
        cp.updated_at = ts
        cp.last_processed_at = cp.last_processed_at or ts
        with self.transaction() as conn:
            conn.execute(
                """INSERT INTO checkpoints
                   (chat_room_id, chat_room_name, last_message_id, last_message_hash,
                    last_datetime, last_sender, last_text, last_processed_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(chat_room_id) DO UPDATE SET
                     chat_room_name=excluded.chat_room_name,
                     last_message_id=excluded.last_message_id,
                     last_message_hash=excluded.last_message_hash,
                     last_datetime=excluded.last_datetime,
                     last_sender=excluded.last_sender,
                     last_text=excluded.last_text,
                     last_processed_at=excluded.last_processed_at,
                     updated_at=excluded.updated_at""",
                (
                    cp.chat_room_id, cp.chat_room_name, cp.last_message_id,
                    cp.last_message_hash, cp.last_datetime, cp.last_sender,
                    cp.last_text[:300], cp.last_processed_at, cp.updated_at,
                ),
            )

    def delete_checkpoint(self, chat_room_id: int) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM checkpoints WHERE chat_room_id=?", (chat_room_id,))

    def all_checkpoints(self) -> list[Checkpoint]:
        rows = self.conn.execute("SELECT * FROM checkpoints").fetchall()
        return [Checkpoint.from_row(r) for r in rows]

    # ------------------------------------------------------------------
    # Task
    # ------------------------------------------------------------------
    def upsert_task(self, task: Task) -> int:
        ts = now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO tasks
                   (message_id, chat_room_id, chat_room, title, detail, owner, due_date,
                    status, importance, source_datetime, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task.message_id, task.chat_room_id, task.chat_room, task.title,
                    task.detail, task.owner, task.due_date, task.status,
                    task.importance, task.source_datetime, ts, ts,
                ),
            )
            return int(cur.lastrowid or 0) if cur.rowcount else 0

    def list_tasks(self, status: str = "", chat_room_id: int | None = None) -> list[Task]:
        sql = "SELECT * FROM tasks"
        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append("status=?")
            params.append(status)
        if chat_room_id is not None:
            where.append("chat_room_id=?")
            params.append(chat_room_id)
        if where:
            sql += f" WHERE {' AND '.join(where)}"
        sql += " ORDER BY CASE status WHEN 'Open' THEN 0 WHEN 'In Progress' THEN 1 ELSE 2 END, source_datetime DESC"
        return [Task.from_row(r) for r in self.conn.execute(sql, params).fetchall()]

    def update_task_status(self, task_id: int, status: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET status=?, updated_at=? WHERE id=?", (status, now_iso(), task_id)
            )

    # ------------------------------------------------------------------
    def distinct_values(self, column: str, limit: int = 200) -> list[str]:
        """검색 필터 콤보박스 채우기용."""
        if column not in {"sender", "category", "importance", "model", "lot", "equipment", "process"}:
            return []
        rows = self.conn.execute(
            f"SELECT DISTINCT {column} FROM messages WHERE {column} != '' ORDER BY {column} LIMIT ?",
            (limit,),
        ).fetchall()
        return [r[0] for r in rows]
