from contextlib import nullcontext
import os
import re
import ssl
import time
import json

import certifi
from dotenv import load_dotenv
from openai import (
    OpenAI,
    DefaultHttpx2Client,
    APIConnectionError,
    APITimeoutError,
    APIStatusError,
    RateLimitError,
)
from pydantic import ValidationError

from src.extraction.schemas import AnalysisRequest, AnalysisResult
from src.extraction.prompts import SYSTEM_PROMPT, build_user_prompt


from src.observability.trace import active, digest, BudgetError
from src.observability.model_usage import context_size, usage_fields, RATES, MODEL


load_dotenv()


def _retry_delay(error: Exception, attempt: int, floor_seconds: float = 0.0) -> float:
    delay = max(float(2 ** (attempt - 1)), floor_seconds)
    message = str(error)
    match = re.search(r"try again in\s+(\d+(?:\.\d+)?)\s*(ms|milliseconds?|s|seconds?)\b",
                      message, flags=re.IGNORECASE)
    if match:
        suggested = float(match.group(1))
        if match.group(2).lower().startswith("m"):
            suggested /= 1000
        delay = max(delay, suggested)
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", {}) or {}
    retry_after = headers.get("retry-after") if hasattr(headers, "get") else None
    if retry_after:
        try:
            delay = max(delay, float(retry_after))
        except (TypeError, ValueError):
            pass
    return delay


class GroqClient:
    def __init__(self, retry_delay_floor_seconds: float = 0.0):
        api_key = os.getenv("GROQ_API_KEY")

        if not api_key:
            raise ValueError("GROQ_API_KEY not found")

        timeout_seconds = float(os.getenv("GROQ_TIMEOUT_SECONDS", "90"))
        if timeout_seconds <= 0:
            raise ValueError("GROQ_TIMEOUT_SECONDS must be greater than zero")

        self.client = OpenAI(
            api_key=api_key,
            base_url="https://api.groq.com/openai/v1",
            timeout=timeout_seconds,
            max_retries=0,
            http_client=DefaultHttpx2Client(
                verify=ssl.create_default_context(cafile=certifi.where()),
                trust_env=False,
            ),
        )

        self.model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
        self.max_attempts = 3
        self.retry_delay_floor_seconds = max(0.0, retry_delay_floor_seconds)
        self.call_count = 0
        self.last_usage = None
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0

    def analyze(self, request: AnalysisRequest) -> AnalysisResult:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(request)},
        ]
        for attempt in range(1, self.max_attempts + 1):
            retryable = False
            last_error = None
            invalid_content = None
            try:
                trace = active.get()
                if trace and trace.record:
                    trace.fixture.update(max_attempts=self.max_attempts, retry_delay_floor_seconds=self.retry_delay_floor_seconds)
                sizing = context_size(messages, self.model)
                def step(name, inputs=None, kind="operation"):
                    return trace.step(name, inputs, kind) if trace else nullcontext({"outputs": {}})
                with step("context.check", {"attempt": attempt}) as check:
                    check["outputs"].update(sizing)
                    if sizing["total_reserved"] > sizing["context_limit"]:
                        raise BudgetError("message and completion reserve exceed context budget")
                inputs = {"model": self.model, "messages_sha256": digest(messages),
                          "prompt_sha256": digest(SYSTEM_PROMPT), "schema_sha256": digest(AnalysisResult.model_json_schema()),
                          "attempt": attempt, "temperature": 0, "response_format": "json_object",
                          "pricing": RATES if self.model == MODEL else None}
                with step("llm.attempt", inputs, "tool") as span:
                    outputs = span["outputs"]
                    outputs.update(usage_fields(None, self.model), ttft_ms=None)
                    record = dict(messages_sha256=digest(messages), model=self.model, usage=None)
                    if trace and trace.record:
                        record["messages"] = [dict(message) for message in messages]
                        trace.fixture["attempts"].append(record)
                    self.call_count += 1
                    started = time.perf_counter()
                    try:
                        response = self.client.chat.completions.create(
                            model=self.model, messages=list(messages), stream=True,
                            stream_options={"include_usage": True}, response_format={"type": "json_object"},
                            temperature=0, max_tokens=4096, timeout=trace.remaining() if trace else 60)
                        if hasattr(response, "choices"):
                            # Recorded/non-stream test transport; first token unobserved.
                            content = response.choices[0].message.content
                            usage = response.usage
                        else:
                            chunks = []
                            usage = None
                            try:
                                for event in response:
                                    if trace:
                                        trace.remaining()
                                    usage = getattr(event, "usage", None) or usage
                                    extra = getattr(event, "x_groq", None)
                                    if extra:
                                        usage = (extra.get("usage") if isinstance(extra, dict)
                                                 else getattr(extra, "usage", None)) or usage
                                    if event.choices:
                                        part = event.choices[0].delta.content
                                        if part:
                                            if outputs["ttft_ms"] is None:
                                                outputs["ttft_ms"] = (time.perf_counter()-started)*1000
                                            chunks.append(part)
                            finally:
                                if callable(getattr(response, "close", None)):
                                    response.close()
                            content = "".join(chunks)
                    except Exception as exc:
                        record["transport_error"] = type(exc).__name__
                        record["status_code"] = getattr(exc, "status_code", None)
                        raise
                    record["content"] = content
                    outputs.update(usage_fields(usage, self.model))
                    self.last_usage = usage
                    self.total_prompt_tokens += outputs["prompt_tokens"] or 0
                    self.total_completion_tokens += outputs["completion_tokens"] or 0
                    if usage is not None:
                        record["usage"] = {"prompt_tokens": outputs["prompt_tokens"],
                                           "completion_tokens": outputs["completion_tokens"],
                                           "prompt_tokens_details": {"cached_tokens": outputs["cached_tokens"]}}
                    outputs["content_sha256"] = digest(content)
                with step("response.validate", {"content_sha256": digest(content)}) as validation:
                    if not content or not content.strip():
                        raise ValueError("Groq returned an empty response")

                    try:
                        payload = json.loads(content)
                        if isinstance(payload, dict) and isinstance(payload.get("changes"), list):
                            # Models sometimes emit an empty string as a list item.
                            # It carries no change data, so remove only blank strings;
                            # all other schema violations still go through validation.
                            payload["changes"] = [
                                item for item in payload["changes"]
                                if not (isinstance(item, str) and not item.strip())
                            ]
                        result = AnalysisResult.model_validate(payload)
                        validation["outputs"].update(status=result.status.value, fields=[c.field for c in result.changes])
                        return result
                    except (json.JSONDecodeError, ValidationError) as caught_error:
                        invalid_content = content
                        raise caught_error

            except (
                APIConnectionError,
                APITimeoutError,
                RateLimitError,
                ValidationError,
                ValueError,
            ) as caught_error:
                last_error = caught_error
                retryable = True

            except APIStatusError as caught_error:
                last_error = caught_error
                retryable = caught_error.status_code >= 500

            if last_error is None:
                raise RuntimeError("LLM attempt ended without a result or a captured error")
            if not retryable or attempt == self.max_attempts:
                raise last_error

            if invalid_content is not None:
                messages.extend([
                    {"role": "assistant", "content": invalid_content},
                    {
                        "role": "user",
                        "content": (
                            "Исправь предыдущий JSON целиком. Он не прошёл проверку "
                            f"схемы: {last_error}. Верни только один JSON-объект, "
                            "точно соответствующий схеме из system-инструкции. "
                            "Каждый элемент changes должен быть объектом; если "
                            "изменений нет, верни пустой массив []."
                        ),
                    },
                ])

            delay = _retry_delay(
                last_error,
                attempt,
                floor_seconds=self.retry_delay_floor_seconds,
            )
            with step("retry.backoff", {"attempt": attempt, "error_type": type(last_error).__name__}) as backoff:
                backoff["outputs"]["requested_seconds"] = delay
                if trace and delay >= trace.remaining():
                    raise BudgetError("retry delay exceeds remaining product deadline") from last_error
                if not getattr(self, "offline_replay", False):
                    time.sleep(delay)
