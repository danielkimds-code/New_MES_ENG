"""AI(OpenAI) 연동 패키지.

비용 절감 원칙 (요구사항 38번)
    - 이미 completed 인 메시지는 절대 다시 보내지 않는다.
    - 기존 메시지는 Context(문맥 참고)로만 사용하고 번역 대상에 넣지 않는다.
    - 신규 메시지만 Batch 로 묶어 호출한다.
    - Model / Lot 처럼 규칙이 명확한 항목은 정규식으로 먼저 처리한다.
"""

from ai.client import AIClient, AIError, AIResponse

__all__ = ["AIClient", "AIError", "AIResponse"]
