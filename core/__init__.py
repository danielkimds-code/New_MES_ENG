"""오케스트레이션 계층.

naverworks(수집) + ai(번역/분석) + data(저장) 를 묶어 실제 업무 흐름을 수행한다.

    NAVER WORKS -> 채팅방 탐색 -> 신규 메시지만 수집 -> 원문 저장(commit)
      -> 문맥 기반 번역 -> 업무 의미 분석 -> Checkpoint 갱신
"""

from core.app_context import AppContext
from core.collector import Collector

__all__ = ["AppContext", "Collector"]
