"""Excel Export (data/messages_master.xlsx).

Sheet 구성
    - Messages      : 전체 메시지 (자동 필터, 첫 행 고정, 열 너비 자동)
    - Open Tasks    : 미완료 업무
    - Daily Summary : 날짜별 집계
    - Chat Rooms    : 등록된 채팅방과 Checkpoint
"""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Sequence

from data.csv_export import cell_value
from data.database import Database
from data.models import Message
from utils.logger import get_logger
from utils.paths import ensure_parent

logger = get_logger(__name__)

MESSAGE_COLUMNS: Sequence[tuple[str, str]] = (
    ("date", "Date"),
    ("time", "Time"),
    ("chat_room", "ChatRoom"),
    ("sender", "Sender"),
    ("original_text", "Original"),
    ("korean_translation", "KoreanTranslation"),
    ("business_meaning", "BusinessMeaning"),
    ("category", "Category"),
    ("importance", "Importance"),
    ("model", "Model"),
    ("lot", "Lot"),
    ("equipment", "Equipment"),
    ("issue", "Issue"),
    ("action", "Action"),
    ("owner", "Owner"),
    ("due_date", "DueDate"),
    ("language", "Language"),
    ("attachment_name", "Attachment"),
    ("translation_status", "TranslationStatus"),
    ("analysis_status", "AnalysisStatus"),
)

IMPORTANCE_FILL = {
    "Critical": "FFC7CE",
    "High": "FFEB9C",
}


def _require_openpyxl():
    try:
        import openpyxl  # noqa: F401

        return True
    except ImportError:
        logger.error("openpyxl 이 설치되어 있지 않습니다. pip install openpyxl")
        return False


def _autosize(worksheet, max_width: int = 60) -> None:
    from openpyxl.utils import get_column_letter

    for idx, column_cells in enumerate(worksheet.columns, start=1):
        longest = 0
        for cell in column_cells:
            value = cell.value
            if value is None:
                continue
            length = max(len(line) for line in str(value).split("\n"))
            longest = max(longest, length)
        worksheet.column_dimensions[get_column_letter(idx)].width = min(
            max(10, longest + 2), max_width
        )


def _write_header(worksheet, headers: Sequence[str]) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill

    worksheet.append(list(headers))
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="1E2761")
    for cell in worksheet[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")


def export_workbook(
    db: Database,
    output_path: str | Path = "data/messages_master.xlsx",
    messages: Iterable[Message] | None = None,
    freeze_header: bool = True,
    autofilter: bool = True,
    max_column_width: int = 60,
) -> Path | None:
    """전체 데이터를 Excel 파일로 저장한다."""
    if not _require_openpyxl():
        return None

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, PatternFill

    rows = list(messages) if messages is not None else db.all_messages()
    rows.sort(key=lambda m: (m.datetime or "", m.id or 0))

    target = ensure_parent(output_path)
    wb = Workbook()

    # -- Messages ---------------------------------------------------------
    ws = wb.active
    ws.title = "Messages"
    _write_header(ws, [header for _, header in MESSAGE_COLUMNS])
    for msg in rows:
        record = msg.to_dict()
        ws.append([cell_value(record, field) for field, _ in MESSAGE_COLUMNS])

    importance_col = [h for _, h in MESSAGE_COLUMNS].index("Importance") + 1
    for row_idx in range(2, ws.max_row + 1):
        value = ws.cell(row=row_idx, column=importance_col).value
        color = IMPORTANCE_FILL.get(str(value))
        if color:
            for col_idx in range(1, len(MESSAGE_COLUMNS) + 1):
                ws.cell(row=row_idx, column=col_idx).fill = PatternFill("solid", fgColor=color)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    if freeze_header:
        ws.freeze_panes = "A2"
    if autofilter and ws.max_row >= 1:
        ws.auto_filter.ref = ws.dimensions
    _autosize(ws, max_column_width)

    # -- Open Tasks -------------------------------------------------------
    ws_tasks = wb.create_sheet("Open Tasks")
    _write_header(
        ws_tasks,
        ["Status", "Title", "Owner", "DueDate", "ChatRoom", "Importance", "SourceTime", "Detail"],
    )
    for task in db.list_tasks():
        if task.status == "Done":
            continue
        ws_tasks.append(
            [
                task.status, task.title, task.owner, task.due_date, task.chat_room,
                task.importance, task.source_datetime, task.detail,
            ]
        )
    if freeze_header:
        ws_tasks.freeze_panes = "A2"
    if autofilter:
        ws_tasks.auto_filter.ref = ws_tasks.dimensions
    _autosize(ws_tasks, max_column_width)

    # -- Daily Summary ----------------------------------------------------
    ws_daily = wb.create_sheet("Daily Summary")
    _write_header(
        ws_daily,
        ["Date", "Messages", "Critical", "High", "Rooms", "TopCategories", "Models", "Lots"],
    )
    by_date: dict[str, list[Message]] = defaultdict(list)
    for msg in rows:
        if msg.date:
            by_date[msg.date].append(msg)
    for day in sorted(by_date):
        items = by_date[day]
        categories: Counter[str] = Counter()
        for m in items:
            for token in str(m.category or "").split(","):
                token = token.strip()
                if token:
                    categories[token] += 1
        models = sorted({m.model for m in items if m.model})
        lots = sorted({m.lot for m in items if m.lot})
        ws_daily.append(
            [
                day,
                len(items),
                sum(1 for m in items if m.importance == "Critical"),
                sum(1 for m in items if m.importance == "High"),
                len({m.chat_room for m in items if m.chat_room}),
                ", ".join(f"{c}({n})" for c, n in categories.most_common(5)),
                ", ".join(models[:10]),
                ", ".join(lots[:10]),
            ]
        )
    if freeze_header:
        ws_daily.freeze_panes = "A2"
    _autosize(ws_daily, max_column_width)

    # -- Chat Rooms -------------------------------------------------------
    ws_rooms = wb.create_sheet("Chat Rooms")
    _write_header(
        ws_rooms,
        [
            "ChatRoomID", "Name", "Department", "Process", "MainMembers", "Language",
            "Enabled", "StartMode", "StartDateTime", "LastCheckedAt",
            "CheckpointDateTime", "CheckpointSender", "Messages",
        ],
    )
    for room in db.list_chat_rooms():
        cp = db.get_checkpoint(room.id) if room.id else None
        stats = db.room_stats(room.id) if room.id else {"total": 0}
        ws_rooms.append(
            [
                room.room_key, room.name, room.department, room.process, room.main_members,
                room.language, "Y" if room.enabled else "N", room.start_mode,
                room.start_datetime, room.last_checked_at,
                cp.last_datetime if cp else "", cp.last_sender if cp else "",
                stats.get("total", 0),
            ]
        )
    if freeze_header:
        ws_rooms.freeze_panes = "A2"
    _autosize(ws_rooms, max_column_width)

    try:
        wb.save(target)
    except OSError as exc:
        logger.error("Excel 저장 실패 (파일이 열려 있는지 확인하세요): %s", exc)
        return None

    logger.info("Excel Export 완료: %s (%s건)", target, len(rows))
    return target


def export_search_result(
    messages: Iterable[Message], output_path: str | Path, max_column_width: int = 60
) -> Path | None:
    """검색 결과만 별도 Excel 로 저장한다."""
    if not _require_openpyxl():
        return None
    from openpyxl import Workbook

    rows = list(messages)
    target = ensure_parent(output_path)
    wb = Workbook()
    ws = wb.active
    ws.title = "Search Result"
    _write_header(ws, [header for _, header in MESSAGE_COLUMNS])
    for msg in rows:
        record: dict[str, Any] = msg.to_dict()
        ws.append([cell_value(record, field) for field, _ in MESSAGE_COLUMNS])
    ws.freeze_panes = "A2"
    if ws.max_row >= 1:
        ws.auto_filter.ref = ws.dimensions
    _autosize(ws, max_column_width)
    try:
        wb.save(target)
    except OSError as exc:
        logger.error("Excel 저장 실패: %s", exc)
        return None
    logger.info("검색 결과 Excel 저장: %s (%s건)", target, len(rows))
    return target
