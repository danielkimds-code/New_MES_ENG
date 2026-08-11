"""config/settings.json, config/glossary.json 로딩 및 저장.

- 하드코딩 최소화: 동작에 필요한 값은 모두 설정 파일에서 읽는다.
- 설정 파일이 없거나 일부 키가 빠져 있어도 기본값으로 동작한다.
"""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any

from utils.paths import PROJECT_ROOT, ensure_parent, resolve_path

SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "app": {
        "name": "NAVER WORKS Message Translator",
        "version": "0.1.0",
        "dummy_mode": True,
        "auto_cycle_enabled": False,
        "auto_cycle_interval_min": 15,
    },
    "paths": {
        "db": "data/messages.db",
        "checkpoints_json": "data/checkpoints.json",
        "csv_export": "data/messages_master.csv",
        "excel_export": "data/messages_master.xlsx",
        "log_file": "logs/app.log",
        "glossary": "config/glossary.json",
        "sample_data": "sample_data/messages.json",
    },
    "naverworks": {
        "process_names": ["NaverWorks.exe", "naverworks.exe", "Works.exe"],
        "window_title_patterns": ["NAVER WORKS", "네이버웍스", "LINE WORKS"],
        "login_required_hints": ["로그인", "Log in", "Sign in"],
        "backend": "uia",
        "connect_timeout_sec": 10,
        "action_pause_sec": 0.35,
        "max_scroll": 60,
        "scroll_pause_sec": 0.4,
        "scroll_wheel_amount": 3,
        "read_retry": 3,
        "use_clipboard_fallback": True,
        "use_ocr_fallback": False,
        "selectors": {},
        "coordinates": {},
    },
    "collection": {
        "default_start_mode": "today",
        "context_messages": 20,
        "translate_batch_size": 15,
        "analyze_batch_size": 15,
        "stop_on_checkpoint": True,
        "max_new_messages_per_run": 2000,
        "commit_original_before_translate": True,
    },
    "ai": {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "summary_model": "gpt-4o-mini",
        "temperature": 0.2,
        "max_retries": 3,
        "retry_backoff_sec": 2,
        "timeout_sec": 90,
        "enable_translation": True,
        "enable_analysis": True,
        "max_context_chars": 6000,
    },
    "extraction": {
        "lot_patterns": [r"\b[A-Z]{2}\d{6}-\d{1,4}-\d{1,4}-\d{1,2}\b"],
        "model_patterns": [r"\b[A-Z]{2,4}\d{3,4}[A-Z]{0,3}\d{0,2}\b"],
        "equipment_patterns": [r"\b(?:Jet|JET)\s*#?\s*\d+\b"],
        "open_task_keywords": ["확인 필요", "Hold", "보고 필요"],
        "critical_keywords": ["생산 중단", "출하 Hold", "긴급"],
    },
    "ocr": {
        "enabled": False,
        "engine": "tesseract",
        "tesseract_cmd": "",
        "lang": "kor+eng+vie",
        "min_interval_sec": 2.0,
    },
    "export": {
        "excel_freeze_header": True,
        "excel_autofilter": True,
        "excel_max_column_width": 60,
        "csv_encoding": "utf-8-sig",
    },
    "ui": {"status_refresh_sec": 20, "log_tail_lines": 500, "search_result_limit": 500},
    "safety": {
        "read_only": True,
        "never_send_message": True,
        "never_delete_message": True,
        "never_leave_room": True,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """override 값을 base 위에 재귀적으로 덮어쓴다."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class Settings:
    """설정 접근 객체. `settings.get("ai.model", "gpt-4o-mini")` 형태로 사용."""

    def __init__(self, data: dict[str, Any], source: Path) -> None:
        self._data = data
        self._source = source
        self._lock = threading.RLock()

    # -- 조회 -------------------------------------------------------------
    def get(self, dotted_key: str, default: Any = None) -> Any:
        with self._lock:
            node: Any = self._data
            for part in dotted_key.split("."):
                if not isinstance(node, dict) or part not in node:
                    return default
                node = node[part]
            return copy.deepcopy(node) if isinstance(node, (dict, list)) else node

    def section(self, name: str) -> dict[str, Any]:
        value = self.get(name, {})
        return value if isinstance(value, dict) else {}

    @property
    def data(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    # -- 변경 -------------------------------------------------------------
    def set(self, dotted_key: str, value: Any) -> None:
        with self._lock:
            parts = dotted_key.split(".")
            node = self._data
            for part in parts[:-1]:
                if part not in node or not isinstance(node[part], dict):
                    node[part] = {}
                node = node[part]
            node[parts[-1]] = value

    def update(self, patch: dict[str, Any]) -> None:
        with self._lock:
            self._data = _deep_merge(self._data, patch)

    def save(self) -> Path:
        with self._lock:
            target = ensure_parent(self._source)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            tmp.replace(target)
            return target

    # -- 경로 헬퍼 --------------------------------------------------------
    def path(self, key: str) -> Path:
        """paths 섹션의 값을 절대 경로로 돌려준다. (예: settings.path("db"))"""
        raw = self.get(f"paths.{key}")
        if not raw:
            raw = DEFAULT_SETTINGS["paths"].get(key, key)
        return resolve_path(raw)


_settings_singleton: Settings | None = None
_singleton_lock = threading.Lock()


def load_settings(path: Path | None = None, force_reload: bool = False) -> Settings:
    """설정을 로드한다(싱글턴)."""
    global _settings_singleton
    with _singleton_lock:
        if _settings_singleton is not None and not force_reload and path is None:
            return _settings_singleton

        source = path or SETTINGS_FILE
        data = copy.deepcopy(DEFAULT_SETTINGS)
        try:
            if source.exists():
                raw = json.loads(source.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = _deep_merge(data, raw)
        except (json.JSONDecodeError, OSError) as exc:  # 설정이 깨져도 기본값으로 실행
            print(f"[settings] {source} 를 읽지 못했습니다 ({exc}). 기본값을 사용합니다.")

        settings = Settings(data, source)
        if path is None:
            _settings_singleton = settings
        return settings


# ---------------------------------------------------------------------------
# 용어집
# ---------------------------------------------------------------------------


class Glossary:
    """제조 현장 용어집."""

    def __init__(self, data: dict[str, Any], source: Path) -> None:
        self.data = data
        self.source = source

    @property
    def terms(self) -> list[dict[str, str]]:
        terms = self.data.get("terms", [])
        return [t for t in terms if isinstance(t, dict) and t.get("term")]

    @property
    def keep_original(self) -> list[str]:
        return [str(t) for t in self.data.get("keep_original", [])]

    def relevant_terms(self, texts: list[str], limit: int = 40) -> list[dict[str, str]]:
        """주어진 텍스트에 실제로 등장하는 용어만 추린다(프롬프트 토큰 절약)."""
        blob = " ".join(texts).lower()
        hits = [t for t in self.terms if str(t.get("term", "")).lower() in blob]
        return hits[:limit]

    def prompt_block(self, texts: list[str] | None = None, limit: int = 40) -> str:
        """AI 프롬프트에 삽입할 용어집 텍스트를 만든다."""
        terms = self.relevant_terms(texts, limit) if texts else self.terms[:limit]
        if not terms:
            return ""
        lines = []
        for t in terms:
            note = f" ({t['note']})" if t.get("note") else ""
            lines.append(f"- {t.get('term')} => {t.get('ko', '')}{note}")
        keep = ", ".join(self.keep_original)
        block = "\n".join(lines)
        if keep:
            block += f"\n- 다음 표기는 번역하지 말고 원문 그대로 유지: {keep}"
        return block

    def upsert(self, term: str, ko: str, note: str = "") -> None:
        for item in self.data.setdefault("terms", []):
            if str(item.get("term", "")).lower() == term.lower():
                item["ko"] = ko
                item["note"] = note
                return
        self.data["terms"].append({"term": term, "ko": ko, "note": note})

    def remove(self, term: str) -> bool:
        terms = self.data.get("terms", [])
        for idx, item in enumerate(terms):
            if str(item.get("term", "")).lower() == term.lower():
                terms.pop(idx)
                return True
        return False

    def save(self) -> Path:
        target = ensure_parent(self.source)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)
        return target


def load_glossary(settings: Settings | None = None) -> Glossary:
    settings = settings or load_settings()
    source = settings.path("glossary")
    data: dict[str, Any] = {"terms": [], "keep_original": []}
    try:
        if source.exists():
            parsed = json.loads(source.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                data = parsed
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[glossary] {source} 를 읽지 못했습니다 ({exc}). 빈 용어집으로 진행합니다.")
    return Glossary(data, source)
