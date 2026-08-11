"""메시지 고유 Hash 생성 (중복 수집/재번역 방지의 핵심).

Hash = SHA256(ChatRoom | Date | Time | Sender | OriginalText)

NAVER WORKS 에서 실제 Message ID 를 얻을 수 있으면 그것을 우선 사용하고,
얻을 수 없을 때 이 Hash 가 메시지의 고유 식별자 역할을 한다.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

_WHITESPACE_RE = re.compile(r"\s+")


def normalize_text(text: str | None) -> str:
    """Hash 안정성을 위한 텍스트 정규화.

    UI Automation 으로 같은 메시지를 두 번 읽을 때 공백/개행/유니코드 조합이
    달라질 수 있으므로 정규화 후 Hash 를 만든다.
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("​", "").replace("﻿", "")
    text = _WHITESPACE_RE.sub(" ", text)
    return text.strip()


def message_hash(
    chat_room: str,
    date: str,
    time: str,
    sender: str,
    original_text: str,
) -> str:
    """메시지 고유 Hash(SHA256 hex)를 생성한다."""
    parts = [
        normalize_text(chat_room),
        normalize_text(date),
        normalize_text(time),
        normalize_text(sender),
        normalize_text(original_text),
    ]
    payload = "".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def short_hash(value: str, length: int = 12) -> str:
    """로그 표시용 짧은 Hash."""
    return value[:length] if value else ""
