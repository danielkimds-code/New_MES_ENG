"""OpenAI API 클라이언트 래퍼.

- API Key 는 utils.secrets 를 통해서만 얻는다(하드코딩 금지).
- 네트워크/타임아웃 오류는 재시도하고, 최종 실패해도 예외를 밖으로 넘겨
  호출부가 원문을 보존한 채 상태만 failed 로 기록할 수 있게 한다.
- 응답은 JSON 으로 강제해 파싱 실패를 줄인다.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from utils.config import Settings, load_settings
from utils.logger import get_logger
from utils.secrets import get_api_key, masked_api_key

logger = get_logger(__name__)


class AIError(RuntimeError):
    """AI 호출 실패."""


@dataclass
class AIResponse:
    """AI 응답과 사용량."""

    data: Any = None
    raw_text: str = ""
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    elapsed_sec: float = 0.0
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and self.data is not None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class UsageTracker:
    """세션 동안의 호출/토큰 사용량(비용 감시용)."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    failures: int = 0
    by_purpose: dict[str, int] = field(default_factory=dict)

    def record(self, response: AIResponse, purpose: str) -> None:
        self.calls += 1
        self.prompt_tokens += response.prompt_tokens
        self.completion_tokens += response.completion_tokens
        if not response.ok:
            self.failures += 1
        self.by_purpose[purpose] = self.by_purpose.get(purpose, 0) + 1

    def summary(self) -> str:
        return (
            f"API 호출 {self.calls}회 (실패 {self.failures}) / "
            f"토큰 입력 {self.prompt_tokens:,} 출력 {self.completion_tokens:,}"
        )


_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> Any:
    """모델 응답에서 JSON 을 최대한 관대하게 파싱한다."""
    if not text:
        raise AIError("빈 응답입니다.")

    candidates: list[str] = [text.strip()]
    block = _JSON_BLOCK_RE.search(text)
    if block:
        candidates.insert(0, block.group(1).strip())

    # 가장 바깥쪽 { } 또는 [ ] 구간
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            candidates.append(text[start : end + 1])

    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    raise AIError(f"JSON 파싱에 실패했습니다: {text[:200]}")


class AIClient:
    """OpenAI Chat Completions 호출 래퍼."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        ai = self.settings.section("ai")
        self.model = str(ai.get("model", "gpt-4o-mini"))
        self.summary_model = str(ai.get("summary_model", self.model))
        self.temperature = float(ai.get("temperature", 0.2))
        self.max_retries = int(ai.get("max_retries", 3))
        self.backoff = float(ai.get("retry_backoff_sec", 2))
        self.timeout = float(ai.get("timeout_sec", 90))
        self.usage = UsageTracker()
        self._client: Any = None
        self._client_key: str = ""

    # ------------------------------------------------------------------
    @property
    def has_key(self) -> bool:
        key, _ = get_api_key()
        return bool(key)

    def key_status(self) -> str:
        key, source = get_api_key()
        if not key:
            return "OpenAI API 상태: 키 미설정"
        source_label = {
            "env": "환경 변수", "dotenv": ".env", "keyring": "자격 증명 관리자"
        }.get(source, source)
        return f"OpenAI API 상태: 준비됨 ({source_label} / {masked_api_key()})"

    def _get_client(self) -> Any:
        key, _ = get_api_key()
        if not key:
            raise AIError(
                "OpenAI API Key 가 설정되어 있지 않습니다. [설정] 에서 입력하거나 .env 에 넣어주세요."
            )
        if self._client is not None and self._client_key == key:
            return self._client

        try:
            from openai import OpenAI
        except ImportError as exc:
            raise AIError("openai 패키지가 없습니다. pip install openai") from exc

        import os

        kwargs: dict[str, Any] = {"api_key": key, "timeout": self.timeout}
        base_url = os.environ.get("OPENAI_BASE_URL")
        if base_url:
            kwargs["base_url"] = base_url
        self._client = OpenAI(**kwargs)
        self._client_key = key
        return self._client

    # ------------------------------------------------------------------
    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        purpose: str = "generic",
        model: str | None = None,
        temperature: float | None = None,
        max_retries: int | None = None,
    ) -> AIResponse:
        """JSON 응답을 요구하는 호출. 실패 시 AIResponse.error 에 사유를 담는다."""
        model = model or self.model
        temperature = self.temperature if temperature is None else temperature
        retries = self.max_retries if max_retries is None else max_retries

        response = AIResponse(model=model)
        started = time.time()
        last_error = ""

        for attempt in range(1, retries + 1):
            try:
                client = self._get_client()
                completion = client.chat.completions.create(
                    model=model,
                    temperature=temperature,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                )
                text = completion.choices[0].message.content or ""
                response.raw_text = text
                response.data = extract_json(text)
                usage = getattr(completion, "usage", None)
                if usage is not None:
                    response.prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
                    response.completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
                response.elapsed_sec = time.time() - started
                self.usage.record(response, purpose)
                logger.debug(
                    "AI 호출 성공 | purpose=%s model=%s tokens=%s %.1fs",
                    purpose, model, response.total_tokens, response.elapsed_sec,
                )
                return response

            except AIError as exc:
                # Key 없음 등 재시도해도 소용없는 오류
                last_error = str(exc)
                break
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < retries:
                    wait = self.backoff * (2 ** (attempt - 1))
                    logger.warning(
                        "AI 호출 실패(%s/%s) - %.0f초 후 재시도: %s",
                        attempt, retries, wait, last_error,
                    )
                    time.sleep(wait)
                else:
                    logger.error("AI 호출 최종 실패: %s", last_error)

        response.error = last_error or "알 수 없는 오류"
        response.elapsed_sec = time.time() - started
        self.usage.record(response, purpose)
        return response

    # ------------------------------------------------------------------
    def test_connection(self) -> tuple[bool, str]:
        """설정 화면의 [연결 테스트] 용."""
        if not self.has_key:
            return False, "API Key 가 설정되어 있지 않습니다."
        response = self.chat_json(
            system_prompt='You reply only in JSON.',
            user_prompt='{"task":"reply with {\\"ok\\":true}"}',
            purpose="test",
            max_retries=1,
        )
        if response.ok:
            return True, f"연결 성공 (model={response.model}, {response.elapsed_sec:.1f}초)"
        return False, f"연결 실패: {response.error}"
