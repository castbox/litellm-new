import asyncio
import datetime
import json
from collections.abc import Iterator, Mapping
from itertools import chain
from typing import Final
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from prometheus_client import REGISTRY
from prometheus_client.samples import Sample

import litellm
from litellm.integrations.prometheus import PrometheusLogger
from litellm.litellm_core_utils.litellm_logging import Logging
from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler, HTTPHandler

MODEL: Final = "vertex_ai/gemini-4-argon"
CORE: Final = "litellm_vertex_empty_response_total"
SHAPE: Final = "litellm_vertex_empty_response_request_shape_total"
TOKENS: Final = "litellm_vertex_empty_response_tokens"
SKIPPED: Final = "litellm_vertex_unvalidated_empty_stream_total"
USAGE: Final = {"promptTokenCount": 3, "candidatesTokenCount": 0, "totalTokenCount": 3}
SCHEMA: Final = {
    "type": "json_schema",
    "json_schema": {
        "name": "private",
        "schema": {"type": "object", "required": ["answer"], "properties": {"answer": {"type": "string"}}},
    },
}


@pytest.fixture(autouse=True)
def metrics(monkeypatch: pytest.MonkeyPatch) -> Iterator[asyncio.Event]:
    previous: Final = tuple(REGISTRY._collector_to_names)
    for collector in previous:
        REGISTRY.unregister(collector)
    credentials: Final = Mock(token="synthetic", expired=False, quota_project_id=None)
    try:
        monkeypatch.setattr(litellm, "custom_prometheus_metadata_labels", ["purpose"])
        logger: Final = PrometheusLogger()
        logged: Final = asyncio.Event()

        async def done(*args: object, **kwargs: object) -> None:
            logged.set()

        monkeypatch.setattr(litellm, "_async_failure_callback", [logger, done])
        monkeypatch.setattr(litellm, "_async_success_callback", [logger])
        with patch("google.auth.default", return_value=(credentials, "unit")):
            yield logged
    finally:
        for collector in tuple(REGISTRY._collector_to_names):
            REGISTRY.unregister(collector)
        for collector in previous:
            REGISTRY.register(collector)


def samples(name: str) -> tuple[Sample, ...]:
    return tuple(sample for sample in chain.from_iterable(m.samples for m in REGISTRY.collect()) if sample.name == name)


def candidate(reason: str, *parts: Mapping[str, object]) -> Mapping[str, object]:
    return {"candidates": [{"finishReason": reason, "content": {"role": "model", "parts": list(parts)}}]}


def client(*bodies: Mapping[str, object]) -> AsyncHTTPHandler:
    def reply(request: httpx.Request) -> httpx.Response:
        if "streamGenerateContent" in request.url.path:
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(body)}\n\n" for body in bodies),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(200, json={"usageMetadata": USAGE, **bodies[-1]})

    return AsyncHTTPHandler(transport=httpx.MockTransport(reply))


def request(provider: AsyncHTTPHandler) -> Mapping[str, object]:
    return {
        "model": MODEL,
        "api_base": "http://127.0.0.1:1/scripted",
        "vertex_project": "unit",
        "vertex_location": "global",
        "client": provider,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw", "finish", "block", "state"),
    [
        (candidate("STOP", {"text": " "}), "STOP", "none", "empty_content"),
        (candidate("MAX_TOKENS"), "MAX_TOKENS", "none", "empty_content"),
        (candidate("SAFETY"), "SAFETY", "none", "empty_content"),
        (candidate("SAFETY", {"text": "private"}), "SAFETY", "none", "lost_in_translation"),
        ({"candidates": [{"finishReason": "SAFETY", "content": {"parts": [None]}}]}, "SAFETY", "none", "empty_content"),
        (candidate("SAFETY", {"fileData": {"mimeType": "image/png"}}), "SAFETY", "none", "empty_content"),
        (
            candidate("SAFETY", {"fileData": {"fileUri": "gs://example/result"}}),
            "SAFETY",
            "none",
            "lost_in_translation",
        ),
        (candidate("RECITATION"), "RECITATION", "none", "empty_content"),
        (candidate("MALFORMED_FUNCTION_CALL"), "MALFORMED_FUNCTION_CALL", "none", "empty_content"),
        ({"candidates": [{"finishReason": "STOP"}]}, "STOP", "none", "empty_content"),
        ({"candidates": [{"content": {"role": "model"}}]}, "none", "none", "empty_content"),
        (
            {"candidates": [{"index": 0}, {"index": 1, "finishReason": "MAX_TOKENS"}]},
            "MAX_TOKENS",
            "none",
            "empty_content",
        ),
        ({"candidates": []}, "none", "none", "no_candidates"),
        ({}, "none", "none", "no_candidates"),
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "none", "SAFETY", "no_candidates"),
        ({"promptFeedback": {"blockReason": "private"}}, "none", "unknown", "no_candidates"),
        (candidate("private"), "unknown", "none", "empty_content"),
    ],
)
async def test_raw_reason_survives_empty_validation(
    raw: Mapping[str, object], finish: str, block: str, state: str
) -> None:
    with pytest.raises(litellm.APIResponseValidationError, match="empty completion response"):
        await litellm.acompletion(**request(client(raw)), messages=[{"role": "user", "content": "private"}])
    (event,) = samples(CORE)
    assert event.value == 1
    assert event.labels == {
        "model_group": "unknown",
        "model_id": "unknown",
        "attempt_phase": "unknown",
        "endpoint": "chat_completions",
        "stream": "false",
        "finish_reason": finish,
        "block_reason": block,
        "content_state": state,
    }


@pytest.mark.asyncio
async def test_responses_bridge_counts_once_and_skips_unreported_tokens() -> None:
    raw: Final = {
        **candidate("MAX_TOKENS"),
        "usageMetadata": {"thoughtsTokenCount": 4, "candidatesTokenCount": 0, "totalTokenCount": 4},
    }
    with pytest.raises(litellm.APIResponseValidationError):
        await litellm.aresponses(
            **request(client(raw)), input="private", max_output_tokens=4, reasoning={"effort": "high"}
        )
    (event,) = samples(CORE)
    assert (event.value, event.labels["endpoint"], event.labels["content_state"]) == (
        1,
        "responses",
        "hidden_thoughts_only",
    )
    (shape,) = samples(SHAPE)
    assert (shape.value, shape.labels["reasoning_effort"], shape.labels["max_output_tokens_bucket"]) == (
        1,
        "high",
        "le_4",
    )
    assert {s.labels["token_type"]: s.value for s in samples(TOKENS + "_count")} == {"thinking": 1, "output": 1}
    assert {s.labels["token_type"]: s.value for s in samples(TOKENS + "_sum")} == {"thinking": 4, "output": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "part",
    [
        {"text": "ok"},
        {"text": "private", "thought": True},
        {"text": '{"answer":"yes"}'},
        {"functionCall": {"name": "lookup", "args": {}}},
    ],
)
async def test_usable_output_does_not_count_as_empty(part: Mapping[str, object]) -> None:
    response: Final = await litellm.acompletion(
        **request(client(candidate("STOP", part))), messages=[{"role": "user", "content": "test"}]
    )
    message: Final = response.choices[0].message
    assert message.content or message.tool_calls or message.reasoning_content
    assert samples(CORE) == ()


@pytest.mark.asyncio
async def test_schema_failure_is_not_empty() -> None:
    with pytest.raises(litellm.JSONSchemaValidationError):
        await litellm.acompletion(
            **request(client(candidate("STOP", {"text": "{}"}))),
            messages=[{"role": "user", "content": "test"}],
            response_format=SCHEMA,
            enable_json_schema_validation=True,
        )
    assert samples(CORE) == ()


@pytest.mark.asyncio
async def test_incomplete_responses_output_survives_business_json_error() -> None:
    response: Final = await litellm.aresponses(
        **request(client(candidate("MAX_TOKENS", {"text": '{"answer":'}))), input="test"
    )
    assert response.status == "incomplete"
    with pytest.raises(json.JSONDecodeError):
        json.loads(response.output[0].content[0].text)
    assert samples(CORE) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("responses", [False, True])
@pytest.mark.parametrize(
    "terminal",
    [
        candidate("MAX_TOKENS"),
        {
            "candidates": [
                {"index": 1, "finishReason": "MAX_TOKENS", "content": {"parts": [{"text": ""}]}},
                {"index": 0, "finishReason": "STOP", "content": {"parts": [{"text": "other choice"}]}},
            ]
        },
    ],
    ids=["single", "out-of-order"],
)
async def test_empty_stream_uses_only_its_terminal_outcome(
    responses: bool, terminal: Mapping[str, object], monkeypatch: pytest.MonkeyPatch, metrics: asyncio.Event
) -> None:
    upstream: Final = client({"usageMetadata": {"thoughtsTokenCount": 7}}, terminal)
    if responses:
        monkeypatch.setattr(litellm, "_async_failure_callback", [])
        stream: Final = await litellm.aresponses(**request(upstream), input="test", stream=True)
        events: Final = [event.type async for event in stream]
        await stream.litellm_logging_obj.stream_success_logged()
        assert "response.created" in events
        assert samples(CORE) == ()
        (observed,) = samples(SKIPPED)
    else:
        chat: Final = await litellm.acompletion(
            **request(upstream), messages=[{"role": "user", "content": "test"}], stream=True
        )
        with pytest.raises(litellm.exceptions.MidStreamFallbackError):
            async for _ in chat:
                pass
        await asyncio.wait_for(metrics.wait(), 5)
        (observed,) = samples(CORE)
        assert observed.labels["stream"] == "true"
        assert samples(SKIPPED) == ()
    assert (observed.value, observed.labels["content_state"], observed.labels["finish_reason"]) == (
        1,
        "hidden_thoughts_only",
        "MAX_TOKENS",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["answer", "x" * 1_000_000], ids=["normal", "large"])
async def test_empty_intermediate_chunks_and_incomplete_text_are_not_failures(text: str) -> None:
    empty: Final = {"candidates": [{"content": {"parts": [{"text": ""}]}}]}
    upstream: Final = client(*((empty,) * 256), candidate("MAX_TOKENS", {"text": text}))
    stream: Final = await litellm.acompletion(
        **request(upstream), messages=[{"role": "user", "content": "test"}], stream=True
    )
    chunks: Final = [chunk async for chunk in stream]
    assert "".join(c.choices[0].delta.content or "" for c in chunks if c.choices) == text
    assert samples(CORE) == ()


@pytest.mark.asyncio
async def test_disabled_callback_preserves_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm, "_async_failure_callback", [])
    monkeypatch.setattr(litellm, "_async_success_callback", [])
    with pytest.raises(litellm.APIResponseValidationError):
        await litellm.acompletion(**request(client(candidate("STOP"))), messages=[{"role": "user", "content": "test"}])
    assert samples(CORE) == ()


@pytest.mark.asyncio
async def test_google_ai_studio_empty_response_is_not_vertex() -> None:
    with pytest.raises(litellm.APIResponseValidationError):
        await litellm.acompletion(
            model="gemini/gemini-4-argon",
            api_key="synthetic",
            client=client(candidate("STOP")),
            api_base="http://127.0.0.1:1/scripted",
            messages=[{"role": "user", "content": "test"}],
        )
    assert samples(CORE) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, "text"),
        ({"response_format": SCHEMA}, "json_schema"),
        ({"response_format": {"type": "json_object"}}, "json_object"),
        ({"modalities": ["audio"]}, "other"),
        ({"modalities": ["text", "image"]}, "other"),
        ({"modalities": ["text"]}, "text"),
        ({"response_mime_type": "text/x.enum", "response_schema": {"type": "STRING", "enum": ["a", "b"]}}, "other"),
    ],
)
async def test_output_format_tracks_outbound_settings_without_schema_or_prompt(
    options: Mapping[str, object], expected: str
) -> None:
    with pytest.raises(litellm.APIResponseValidationError):
        await litellm.acompletion(
            **request(client(candidate("STOP"))),
            messages=[{"role": "user", "content": "private"}],
            **options,
        )
    (shape,) = samples(SHAPE)
    assert shape.labels == {
        "model_group": "unknown",
        "model_id": "unknown",
        "endpoint": "chat_completions",
        "stream": "false",
        "purpose": "None",
        "output_format": expected,
        "reasoning_effort": "default",
        "max_output_tokens_bucket": "unknown",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["recovered", "failed", "retry"])
async def test_router_attempts_are_counted_once_when_sharing_a_logger(
    outcome: str, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    ordinary: Final = AsyncMock()
    monkeypatch.setattr(litellm, "_async_failure_callback", [*litellm._async_failure_callback, ordinary])
    messages: Final = [{"role": "user", "content": "test"}]
    logging_obj: Final = Logging(
        model="a",
        messages=messages,
        stream=False,
        call_type="acompletion",
        start_time=datetime.datetime.now(),
        litellm_call_id="test",
        function_id="test",
    )
    router: Final = litellm.Router(
        model_list=[
            {
                "model_name": name,
                "model_info": {"id": f"id-{name}"},
                "litellm_params": {
                    "model": MODEL,
                    "vertex_project": "unit",
                    "vertex_location": "global",
                    "api_base": f"http://127.0.0.1:1/{name}",
                },
            }
            for name in ("a", "b")
        ],
        num_retries=1 if outcome == "retry" else 0,
        disable_cooldowns=True,
        fallbacks=[] if outcome == "retry" else [{"a": ["b"]}],
    )

    request.addfinalizer(router.discard)

    def upstream(req: httpx.Request) -> httpx.Response:
        raw: Final = (
            candidate("STOP", {"text": "ok"}) if outcome == "recovered" and "/b:" in req.url.path else candidate("STOP")
        )
        return httpx.Response(200, json={"usageMetadata": USAGE, **raw})

    attempt: Final = router.acompletion(
        model="a",
        messages=messages,
        client=AsyncHTTPHandler(transport=httpx.MockTransport(upstream)),
        litellm_logging_obj=logging_obj,
    )
    if outcome == "recovered":
        result: Final = await attempt
        assert result.choices[0].message.content == "ok"
    else:
        with pytest.raises(litellm.APIResponseValidationError):
            await attempt
    ordinary.assert_awaited_once()
    assert {(s.labels["model_group"], s.labels["model_id"]) for s in samples(CORE)} == (
        {("a", "id-a"), ("b", "id-b")} if outcome == "failed" else {("a", "id-a")}
    )
    assert {s.labels["attempt_phase"]: s.value for s in samples(CORE)} == (
        {"initial": 1} if outcome == "recovered" else {"initial": 1, "retry" if outcome == "retry" else "fallback": 1}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("responses", [False, True])
async def test_visible_thought_stream_preserves_reasoning_without_counting_failure(responses: bool) -> None:
    upstream: Final = client(candidate("MAX_TOKENS", {"text": "visible thought", "thought": True}))
    if responses:
        stream: Final = await litellm.aresponses(**request(upstream), input="test", stream=True)
        events: Final = [event async for event in stream]
        await stream.litellm_logging_obj.stream_success_logged()
        assert any(getattr(event, "delta", None) == "visible thought" for event in events)
    else:
        chat: Final = await litellm.acompletion(
            **request(upstream), messages=[{"role": "user", "content": "test"}], stream=True
        )
        chunks: Final = [chunk async for chunk in chat]
        assert any(
            getattr(c.choices[0].delta, "reasoning_content", None) == "visible thought" for c in chunks if c.choices
        )
    assert samples(CORE) == samples(SKIPPED) == ()


@pytest.mark.asyncio
async def test_stream_without_a_filter_finish_chunk_retains_the_raw_safety_reason(metrics: asyncio.Event) -> None:
    stream: Final = await litellm.acompletion(
        **request(client(candidate("SAFETY"))), messages=[{"role": "user", "content": "test"}], stream=True
    )
    with pytest.raises(litellm.exceptions.MidStreamFallbackError) as failure:
        async for _ in stream:
            pass
    await asyncio.wait_for(metrics.wait(), 5)
    assert isinstance(failure.value.original_exception, litellm.APIResponseValidationError)
    (event,) = samples(CORE)
    assert (event.value, event.labels["finish_reason"]) == (1, "SAFETY")


def test_sync_failure_includes_only_configured_shape_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm, "failure_callback", litellm._async_failure_callback[:1])
    monkeypatch.setattr(litellm, "_async_failure_callback", [])

    def reply(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"usageMetadata": USAGE, **candidate("STOP")})

    with (
        httpx.Client(transport=httpx.MockTransport(reply)) as transport,
        pytest.raises(litellm.APIResponseValidationError),
    ):
        litellm.completion(
            model=MODEL,
            api_base="http://127.0.0.1:1/scripted",
            vertex_project="unit",
            vertex_location="global",
            client=HTTPHandler(client=transport),
            messages=[{"role": "user", "content": "test"}],
            metadata={"metadata": {"purpose": "qa", "private": "secret"}},
        )
    (shape,) = samples(SHAPE)
    assert shape.labels["purpose"] == "qa"
    assert "private" not in shape.labels
    (event,) = samples(CORE)
    assert event.value == 1 and "purpose" not in event.labels
    assert all("purpose" not in sample.labels for sample in samples(TOKENS + "_count"))


@pytest.mark.asyncio
async def test_invalid_key_guard_skips_empty_response_metrics() -> None:
    logger: Final = litellm._async_failure_callback[0]
    denied: Final = litellm.AuthenticationError(message="unauthorized", llm_provider="vertex_ai", model=MODEL)
    kwargs: Final = {"standard_logging_object": {"vertex_empty_response": {}}, "exception": denied}
    await logger.async_log_failure_event(kwargs, None, None, None)
    logger.log_failure_event(kwargs, None, None, None)
    await logger.async_log_success_event(kwargs, None, None, None)
    logger.log_success_event(kwargs, None, None, None)
    assert samples(CORE) == samples(SHAPE) == samples(SKIPPED) == ()
