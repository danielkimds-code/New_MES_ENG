"""프로젝트 경로 헬퍼.

설정 파일에 적힌 상대 경로는 모두 프로젝트 루트 기준으로 해석한다.
(작업 디렉터리가 달라도 동일하게 동작하도록)
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent


def resolve_path(path_like: str | Path) -> Path:
    """상대 경로를 프로젝트 루트 기준 절대 경로로 변환한다."""
    p = Path(path_like)
    if p.is_absolute():
        return p
    return (PROJECT_ROOT / p).resolve()


def ensure_parent(path_like: str | Path) -> Path:
    """파일 경로의 상위 디렉터리를 생성하고 절대 경로를 돌려준다."""
    p = resolve_path(path_like)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def ensure_dir(path_like: str | Path) -> Path:
    """디렉터리를 생성하고 절대 경로를 돌려준다."""
    p = resolve_path(path_like)
    p.mkdir(parents=True, exist_ok=True)
    return p
