"""OpenAI API Key 보관/조회.

우선순위:
    1) 환경 변수 OPENAI_API_KEY
    2) .env 파일
    3) Windows Credential Manager (keyring)

API Key 는 코드에 하드코딩하지 않으며, 로그/화면에는 항상 마스킹해서 표시한다.
"""

from __future__ import annotations

import os
from typing import Literal

from utils.logger import get_logger, mask_secret
from utils.paths import PROJECT_ROOT

logger = get_logger(__name__)

ENV_VAR = "OPENAI_API_KEY"
KEYRING_SERVICE = "NaverWorksMessageTranslator"
KEYRING_USERNAME = "openai_api_key"
ENV_FILE = PROJECT_ROOT / ".env"

KeySource = Literal["env", "dotenv", "keyring", "none"]


def _load_dotenv() -> None:
    """.env 파일을 환경 변수로 로드한다(이미 설정된 값은 덮어쓰지 않음)."""
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(dotenv_path=ENV_FILE, override=False)
        return
    except ImportError:
        pass

    # python-dotenv 가 없을 때의 최소 파서
    if not ENV_FILE.exists():
        return
    try:
        for raw in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("'\"")
            if key and value and key not in os.environ:
                os.environ[key] = value
    except OSError as exc:
        logger.warning(".env 파일을 읽지 못했습니다: %s", exc)


def _keyring_get() -> str | None:
    try:
        import keyring  # type: ignore

        return keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    except Exception as exc:  # keyring 미설치 또는 백엔드 없음
        logger.debug("keyring 조회 불가: %s", exc)
        return None


def get_api_key() -> tuple[str | None, KeySource]:
    """API Key 와 출처를 돌려준다."""
    key = os.environ.get(ENV_VAR)
    if key and key.strip():
        return key.strip(), "env"

    _load_dotenv()
    key = os.environ.get(ENV_VAR)
    if key and key.strip():
        return key.strip(), "dotenv"

    key = _keyring_get()
    if key and key.strip():
        return key.strip(), "keyring"

    return None, "none"


def save_api_key(api_key: str, use_keyring: bool = True) -> tuple[bool, str]:
    """API Key 를 저장한다.

    Returns:
        (성공 여부, 사용자에게 보여줄 메시지)
    """
    api_key = (api_key or "").strip()
    if not api_key:
        return False, "API Key 가 비어 있습니다."

    os.environ[ENV_VAR] = api_key  # 현재 프로세스에 즉시 반영

    if use_keyring:
        try:
            import keyring  # type: ignore

            keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, api_key)
            logger.info("API Key 를 Windows 자격 증명 관리자에 저장했습니다 (%s)",
                        mask_secret(api_key))
            return True, "Windows 자격 증명 관리자에 저장했습니다."
        except Exception as exc:
            logger.warning("자격 증명 관리자 저장 실패, .env 로 대체합니다: %s", exc)

    try:
        _write_dotenv_key(api_key)
        logger.info("API Key 를 .env 에 저장했습니다 (%s)", mask_secret(api_key))
        return True, ".env 파일에 저장했습니다."
    except OSError as exc:
        logger.error(".env 저장 실패: %s", exc)
        return False, f".env 저장에 실패했습니다: {exc}"


def _write_dotenv_key(api_key: str) -> None:
    """.env 의 OPENAI_API_KEY 라인만 갱신한다."""
    lines: list[str] = []
    if ENV_FILE.exists():
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()

    replaced = False
    for idx, line in enumerate(lines):
        if line.strip().startswith(f"{ENV_VAR}="):
            lines[idx] = f"{ENV_VAR}={api_key}"
            replaced = True
            break
    if not replaced:
        lines.append(f"{ENV_VAR}={api_key}")

    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def clear_api_key() -> None:
    """저장된 API Key 를 제거한다."""
    os.environ.pop(ENV_VAR, None)
    try:
        import keyring  # type: ignore

        keyring.delete_password(KEYRING_SERVICE, KEYRING_USERNAME)
    except Exception:
        pass


def masked_api_key() -> str:
    key, _ = get_api_key()
    return mask_secret(key)
