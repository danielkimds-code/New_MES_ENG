"""CSV Export (data/messages_master.csv).

Excel 에서 바로 열 수 있도록 기본 인코딩은 utf-8-sig 를 사용한다.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable, Sequence

from data.database import Database
from data.models import Message
from utils.logger import get_logger
from utils.paths import ensure_parent

logger = get_logger(__name__)

COLUMNS: Sequence[tuple[str, str]] = (
    ("date", "Date"),
    ("time", "Time"),
    ("chat_room", "ChatRoom"),
    ("sender", "Sender"),
    ("language", "Language"),
    ("original_text", "Original"),
    ("korean_translation", "KoreanTranslation"),
    ("business_meaning", "BusinessMeaning"),
    ("uncertain_expression", "Uncertain"),
    ("category", "Category"),
    ("importance", "Importance"),
    ("model", "Model"),
    ("lot", "Lot"),
    ("equipment", "Equipment"),
    ("process", "Process"),
    ("issue", "Issue"),
    ("action", "Action"),
    ("owner", "Owner"),
    ("due_date", "DueDate"),
    ("attachment_exists", "AttachmentExists"),
    ("attachment_name", "AttachmentName"),
    ("translation_status", "TranslationStatus"),
    ("analysis_status", "AnalysisStatus"),
    ("message_hash", "MessageHash"),
    ("collected_at", "CollectedAt"),
)


def cell_value(record: dict, field: str) -> object:
    """CSV/Excel 공통 셀 변환 (Boolean 은 Y/N 으로)."""
    value = record.get(field, "")
    if field == "attachment_exists":
        return "Y" if value else "N"
    return "" if value is None else value


def export_messages(
    messages: Iterable[Message],
    output_path: str | Path = "data/messages_master.csv",
    encoding: str = "utf-8-sig",
) -> Path:
    """메시지 목록을 CSV 로 저장한다."""
    target = ensure_parent(output_path)
    rows = 0
    with target.open("w", newline="", encoding=encoding) as fh:
        writer = csv.writer(fh)
        writer.writerow([header for _, header in COLUMNS])
        for msg in messages:
            record = msg.to_dict()
            writer.writerow([cell_value(record, field) for field, _ in COLUMNS])
            rows += 1
    logger.info("CSV Export 완료: %s (%s건)", target, rows)
    return target


def export_all(
    db: Database,
    output_path: str | Path = "data/messages_master.csv",
    encoding: str = "utf-8-sig",
) -> Path:
    """DB 의 전체 메시지를 CSV 로 저장한다."""
    return export_messages(db.all_messages(), output_path, encoding)
