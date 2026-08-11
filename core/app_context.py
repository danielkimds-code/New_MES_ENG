"""애플리케이션 공용 컨텍스트.

DB, 설정, 커넥터, 각 서비스를 한 번만 만들어 GUI 전체가 공유한다.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai.analyzer import Analyzer
from ai.client import AIClient
from ai.summarizer import Summarizer
from ai.translator import Translator
from core.collector import Collector
from core.search import SearchService
from data.checkpoint import CheckpointManager
from data.database import Database
from naverworks.chatroom_manager import ChatRoomManager
from naverworks.connector import ConnectionStatus, NaverWorksConnector
from naverworks.message_reader import create_reader
from utils.config import Glossary, Settings, load_glossary, load_settings
from utils.logger import get_logger, setup_logging

logger = get_logger(__name__)


@dataclass
class StatusSnapshot:
    """메인 화면 상단에 표시할 상태 묶음."""

    connection: ConnectionStatus
    api_status: str
    stats: dict[str, int]
    usage: str


class AppContext:
    """프로그램 전역에서 공유하는 객체 모음."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        self.log_path: Path = setup_logging(self.settings.path("log_file"))

        self.db = Database(self.settings.path("db"))
        self.glossary: Glossary = load_glossary(self.settings)

        self.connector = NaverWorksConnector(self.settings)
        self.ai_client = AIClient(self.settings)

        self.translator = Translator(
            self.db, self.ai_client, self.settings, self.glossary
        )
        self.analyzer = Analyzer(self.db, self.ai_client, self.settings, self.glossary)
        self.summarizer = Summarizer(self.db, self.ai_client, self.settings)
        self.search = SearchService(self.db, self.summarizer, self.settings)
        self.rooms = ChatRoomManager(self.db, self.settings, self.connector)
        self.checkpoints = CheckpointManager(self.db, self.settings.path("checkpoints_json"))

        self.collector = Collector(
            db=self.db,
            settings=self.settings,
            connector=self.connector,
            reader=create_reader(self.settings),
            translator=self.translator,
            analyzer=self.analyzer,
            checkpoints=self.checkpoints,
        )
        logger.info(
            "프로그램 시작 | version=%s dummy_mode=%s db=%s",
            self.settings.get("app.version", "?"),
            self.settings.get("app.dummy_mode", False),
            self.db.path,
        )

    # ------------------------------------------------------------------
    @property
    def dummy_mode(self) -> bool:
        return bool(self.settings.get("app.dummy_mode", False))

    def status(self) -> StatusSnapshot:
        return StatusSnapshot(
            connection=self.connector.check(),
            api_status=self.ai_client.key_status(),
            stats=self.db.stats(),
            usage=self.ai_client.usage.summary(),
        )

    def reload_settings(self) -> None:
        """설정 변경 후 서비스들을 다시 만든다."""
        self.settings = load_settings(force_reload=True)
        self.glossary = load_glossary(self.settings)
        self.connector = NaverWorksConnector(self.settings)
        self.ai_client = AIClient(self.settings)
        self.translator = Translator(self.db, self.ai_client, self.settings, self.glossary)
        self.analyzer = Analyzer(self.db, self.ai_client, self.settings, self.glossary)
        self.summarizer = Summarizer(self.db, self.ai_client, self.settings)
        self.search = SearchService(self.db, self.summarizer, self.settings)
        self.rooms = ChatRoomManager(self.db, self.settings, self.connector)
        self.checkpoints = CheckpointManager(self.db, self.settings.path("checkpoints_json"))
        self.collector = Collector(
            db=self.db,
            settings=self.settings,
            connector=self.connector,
            reader=create_reader(self.settings),
            translator=self.translator,
            analyzer=self.analyzer,
            checkpoints=self.checkpoints,
        )
        logger.info("설정을 다시 불러왔습니다 (dummy_mode=%s)", self.dummy_mode)

    def close(self) -> None:
        try:
            self.db.close()
        except Exception as exc:
            logger.debug("DB 종료 중 오류: %s", exc)

    # ------------------------------------------------------------------
    def export_csv(self, path: str | Path | None = None) -> Path:
        from data.csv_export import export_all

        target = path or self.settings.path("csv_export")
        encoding = str(self.settings.get("export.csv_encoding", "utf-8-sig"))
        return export_all(self.db, target, encoding)

    def export_excel(self, path: str | Path | None = None) -> Path | None:
        from data.excel_export import export_workbook

        target = path or self.settings.path("excel_export")
        export_cfg: dict[str, Any] = self.settings.section("export")
        return export_workbook(
            self.db,
            target,
            freeze_header=bool(export_cfg.get("excel_freeze_header", True)),
            autofilter=bool(export_cfg.get("excel_autofilter", True)),
            max_column_width=int(export_cfg.get("excel_max_column_width", 60)),
        )
