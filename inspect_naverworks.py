"""NAVER WORKS UI Automation 구조 진단 스크립트.

NAVER WORKS PC 앱의 UI 구조는 버전/환경마다 다르다.
message_reader 를 조정하기 전에 반드시 이 스크립트로 실제 구조를 확인한다.

사용법
    python inspect_naverworks.py                 # 트리 + 후보 출력
    python inspect_naverworks.py --depth 15      # 더 깊이 탐색
    python inspect_naverworks.py --json logs/ui_tree.json
    python inspect_naverworks.py --save logs/ui_tree.txt
    python inspect_naverworks.py --windows       # 현재 열린 창 목록만 보기

출력된 AutomationId / Name 을 config/settings.json 의
naverworks.selectors.* 에 입력하면 수집 정확도가 올라간다.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from naverworks.inspector import NaverWorksInspector  # noqa: E402
from naverworks.uia_backend import backend_report  # noqa: E402
from utils.config import load_settings  # noqa: E402
from utils.logger import setup_logging  # noqa: E402
from utils.paths import ensure_parent  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NAVER WORKS UI Automation 트리 검사")
    parser.add_argument("--depth", type=int, default=12, help="탐색 깊이 (기본 12)")
    parser.add_argument("--json", metavar="PATH", help="트리를 JSON 파일로 저장")
    parser.add_argument("--save", metavar="PATH", help="출력 내용을 텍스트 파일로 저장")
    parser.add_argument("--windows", action="store_true", help="열린 최상위 창 목록만 출력")
    args = parser.parse_args(argv)

    settings = load_settings()
    setup_logging(settings.path("log_file"))

    print("[라이브러리 상태]")
    for key, value in backend_report().items():
        print(f"  {key:14s}: {value}")
    print()

    inspector = NaverWorksInspector(settings)

    if args.windows:
        windows = inspector.list_top_level_windows()
        print("[열려 있는 최상위 창]")
        if not windows:
            print("  (조회할 수 없습니다. Windows 에서 실행했는지 확인하세요.)")
        for title in windows:
            print(f"  - {title}")
        return 0

    if args.json:
        target = inspector.dump_json(args.json, args.depth)
        print(f"JSON 저장 완료: {target}")

    text = inspector.dump_text(args.depth)
    print(text)

    if args.save:
        path = ensure_parent(args.save)
        path.write_text(text, encoding="utf-8")
        print(f"\n텍스트 저장 완료: {path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
