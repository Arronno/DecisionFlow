"""Real LangChain/Google SDK serialization against an in-memory HTTP transport."""

import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr

from decisionflow.config import Settings
from decisionflow.llm.adapters import GeminiAdapter, MockAdapter, ProviderFailure, Result


def settings() -> Settings:
    return Settings(llm_mode="gemini", gemini_api_key=SecretStr("synthetic-gemini-key"))


async def test_mock_needs_no_key_or_usage_invention() -> None:
    adapter = MockAdapter()
    assert (await adapter.invoke("structured", "test")).data["summary"]
    result = await adapter.invoke("tool_call", "test")
    assert result.data["value"] == "ok" and result.usage == {}


async def test_gemini_structured_and_tools_use_one_request_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "false")
    monkeypatch.setenv("GOOGLE_API_KEY", "wrong-ambient-key")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        assert request.headers["x-goog-api-key"] == "synthetic-gemini-key"
        assert request.url.host == "generativelanguage.googleapis.com"
        if "responseJsonSchema" in payload.get(
            "generationConfig", {}
        ) or "responseSchema" in payload.get("generationConfig", {}):
            part = {"text": '{"summary":"Transport diagnostic"}'}
        else:
            part = {"functionCall": {"name": "diagnostic_echo", "args": {"value": "ok"}}}
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}
                ],
                "usageMetadata": {
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 5,
                    "totalTokenCount": 15,
                },
            },
        )

    adapter = GeminiAdapter(settings(), transport=httpx.MockTransport(respond))
    try:
        assert adapter.model.max_retries == 1
        first = await asyncio.wait_for(adapter.invoke("structured", "Question"), timeout=3)
        assert first.data == {"summary": "Transport diagnostic"}
        assert first.usage["input_tokens"] == 10
        second = await asyncio.wait_for(adapter.invoke("tool_call", "Question"), timeout=3)
        assert second.data["tool"] == "diagnostic_echo" and second.data["tool_call_id"]
        assert len(requests) == 2
        assert requests[0]["generationConfig"]["maxOutputTokens"] == 2500
        assert requests[1]["toolConfig"]["functionCallingConfig"]["mode"] == "ANY"
    finally:
        await asyncio.wait_for(adapter.close(), timeout=3)


@pytest.mark.parametrize(
    "code, category, retryable",
    [
        (429, "rate_limit", True),
        (503, "provider_unavailable", True),
        (401, "provider_rejected", False),
    ],
)
async def test_provider_errors_never_trigger_hidden_sdk_retry(
    code: int, category: str, retryable: bool
) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            code,
            headers={"Retry-After": "7"},
            json={
                "error": {"code": code, "message": "private-error", "status": "RESOURCE_EXHAUSTED"}
            },
        )

    adapter = GeminiAdapter(settings(), transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(ProviderFailure) as error:
            await adapter.invoke("structured", "private-question")
        assert error.value.category == category
        assert error.value.retryable == retryable
        assert error.value.retry_after == (None if code == 401 else 7)
        assert "private" not in str(error.value)
        assert calls == 1
    finally:
        await adapter.close()


async def test_daily_quota_metadata_and_retry_info() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "error": {
                    "code": 429,
                    "message": "private",
                    "details": [
                        {
                            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                            "violations": [{"quotaId": "GenerateRequestsPerDayPerProject"}],
                        },
                        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "60s"},
                    ],
                }
            },
        )

    adapter = GeminiAdapter(settings(), transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(ProviderFailure) as error:
            await adapter.invoke("structured", "test")
        assert error.value.category == "daily_quota"
        assert error.value.quota and not error.value.retryable
        assert error.value.retry_after == 60
    finally:
        await adapter.close()


@pytest.mark.parametrize(
    "part",
    [
        {"text": "not JSON"},
        {"text": '{"summary":""}'},
        {"text": '{"summary":"valid","extra":true}'},
    ],
)
async def test_invalid_structured_output_is_rejected(part: dict) -> None:
    adapter = GeminiAdapter(
        settings(),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}
                    ]
                },
            )
        ),
    )
    try:
        with pytest.raises(ProviderFailure, match="invalid_response"):
            await adapter.invoke("structured", "test")
    finally:
        await adapter.close()


@pytest.mark.parametrize(
    "name,args", [("delete_everything", {"value": "ok"}), ("diagnostic_echo", {"value": "wrong"})]
)
async def test_unallowlisted_tool_calls_are_rejected(name: str, args: dict) -> None:
    adapter = GeminiAdapter(
        settings(),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"functionCall": {"name": name, "args": args}}],
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
            )
        ),
    )
    try:
        with pytest.raises(ProviderFailure, match="invalid_tool_call"):
            await adapter.invoke("tool_call", "test")
    finally:
        await adapter.close()


def test_negative_usage_rejected() -> None:
    with pytest.raises(ProviderFailure, match="invalid_usage"):
        Result({}, {"input_tokens": -1})


@pytest.mark.parametrize("name", ["GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE"])
def test_ambient_backend_switch_fails_closed(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "true")
    with pytest.raises(ValueError, match="ambient"):
        GeminiAdapter(settings())


async def test_missing_provider_usage_stays_unknown() -> None:
    adapter = GeminiAdapter(
        settings(),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": '{"summary":"ok"}'}]},
                            "finishReason": "STOP",
                        }
                    ]
                },
            )
        ),
    )
    try:
        result = await adapter.invoke("structured", "test")
        assert result.usage == {}
    finally:
        await adapter.close()


async def test_transport_timeout_counts_one_physical_attempt() -> None:
    calls = 0

    def timeout(request):
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("private-url", request=request)

    adapter = GeminiAdapter(settings(), transport=httpx.MockTransport(timeout))
    try:
        with pytest.raises(ProviderFailure) as error:
            await adapter.invoke("structured", "test")
        assert error.value.ambiguous and error.value.retryable
        assert calls == 1
    finally:
        await adapter.close()


async def test_sdk_continuation_cannot_hide_extra_physical_requests() -> None:
    calls = 0

    def respond(request):
        nonlocal calls
        calls += 1
        assert calls == 1
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": '{"summary":"partial"}'}]},
                        "finishReason": "CONTINUATION",
                        "continuationToken": "YWJj",
                    }
                ]
            },
        )

    adapter = GeminiAdapter(settings(), transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(ProviderFailure, match="invalid_response"):
            await asyncio.wait_for(adapter.invoke("structured", "test"), timeout=3)
        assert calls == 1
    finally:
        await adapter.close()
