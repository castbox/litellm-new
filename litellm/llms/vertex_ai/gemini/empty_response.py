from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, get_args

from litellm.litellm_core_utils.core_helpers import as_str_mapping
from litellm.types.llms.vertex_ai import GeminiFinishReason, GenerateContentResponseBody, HttpxPartType
from litellm.types.utils import VertexEmptyResponseDiagnostic

_FINISH: Final = frozenset(get_args(GeminiFinishReason))
_BLOCK: Final = frozenset(
    {
        "BLOCKED_REASON_UNSPECIFIED",
        "SAFETY",
        "OTHER",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "IMAGE_SAFETY",
        "MODEL_ARMOR",
        "JAILBREAK",
    }
)
_LEVELS: Final = frozenset({"minimal", "low", "medium", "high", "xhigh", "none"})


def _reason(value: object, allowed: frozenset[str], previous: str) -> str:
    if value is None:
        return previous
    return value if isinstance(value, str) and len(value) <= 40 and value in allowed else "unknown"


def _count(value: object, previous: int | None = None) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else previous


def _format(config: Mapping[str, object]) -> str:
    response: Final = as_str_mapping(config.get("responseFormat") or config.get("response_format")) or {}
    text: Final = as_str_mapping(response.get("text")) or {}
    if "schema" in text or any(
        config.get(key) is not None
        for key in ("response_schema", "responseSchema", "response_json_schema", "responseJsonSchema")
    ):
        return "json_schema"
    match (
        text.get("mimeType")
        or text.get("mime_type")
        or config.get("response_mime_type")
        or config.get("responseMimeType")
    ):
        case "application/json" | "APPLICATION_JSON":
            return "json_object"
        case None | "text/plain" | "TEXT_PLAIN":
            return "other" if response and not text else "text"
        case _:
            return "other"


def _effort(config: Mapping[str, object]) -> str:
    thinking: Final = as_str_mapping(config.get("thinkingConfig") or config.get("thinking_config")) or {}
    level: Final = thinking.get("thinkingLevel", thinking.get("thinking_level"))
    if isinstance(level, str) and len(level) <= 8 and level.lower() in _LEVELS:
        return level.lower()
    if thinking.get("thinkingBudget", thinking.get("thinking_budget")) == 0:
        return "none"
    return "unknown" if thinking else "default"


@dataclass(frozen=True, slots=True)
class VertexResponseSummary:
    stream: bool = False
    output_format: str = "unknown"
    reasoning_effort: str = "unknown"
    limit: int | None = None
    finish: str = "none"
    block: str = "none"
    candidates: bool | None = None
    parts: bool = False
    outputs: frozenset[str] = frozenset()
    prompt: int | None = None
    output: int | None = None
    thinking: int | None = None
    total: int | None = None

    @property
    def content_state(self) -> str:
        if self.candidates is None:
            return "unknown"
        if not self.candidates:
            return "no_candidates"
        if self.outputs:
            return "lost_in_translation"
        return "hidden_thoughts_only" if self.thinking else "empty_content"


def request_summary(body: Mapping[str, object], *, stream: bool = False) -> VertexResponseSummary:
    config: Final = as_str_mapping(body.get("generationConfig") or body.get("generation_config")) or {}
    return VertexResponseSummary(
        stream, _format(config), _effort(config), _count(config.get("max_output_tokens", config.get("maxOutputTokens")))
    )


def _output_kind(part: HttpxPartType) -> str | None:
    text: Final = part.get("text")
    if isinstance(text, str) and text and not text.isspace():
        return "thought" if part.get("thought") else "text"
    if (as_str_mapping(part.get("functionCall")) or {}).get("name") or part.get("toolCall"):
        return "tool"
    if (
        (as_str_mapping(part.get("inlineData")) or {}).get("data")
        or part.get("fileData")
        or part.get("executableCode")
        or part.get("codeExecutionResult")
        or part.get("toolResponse")
        or part.get("functionResponse")
    ):
        return "other"
    return None


def summarize(previous: VertexResponseSummary, body: GenerateContentResponseBody) -> VertexResponseSummary:
    candidates: Final = body.get("candidates") or ()
    first: Final = (
        candidates[0]
        if candidates and not previous.stream
        else next((c for c in candidates if c.get("index", 0) == 0), None)
    )
    content: Final = first.get("content") if first else None
    parts: Final = (content.get("parts") or ()) if content else ()
    usage: Final = body.get("usageMetadata")
    feedback: Final = body.get("promptFeedback")
    outputs: Final = previous.outputs.union(kind for kind in map(_output_kind, parts) if kind is not None)
    finish: Final = _reason(first.get("finishReason") if first else None, _FINISH, previous.finish)
    if previous.parts and outputs == previous.outputs and finish == previous.finish and not usage and not feedback:
        return previous
    return VertexResponseSummary(
        previous.stream,
        previous.output_format,
        previous.reasoning_effort,
        previous.limit,
        finish=finish,
        block=_reason(feedback.get("blockReason") if feedback else None, _BLOCK, previous.block),
        candidates=previous.candidates or bool(candidates),
        parts=previous.parts or bool(parts),
        outputs=outputs,
        prompt=_count(usage.get("promptTokenCount") if usage else None, previous.prompt),
        output=_count(usage.get("candidatesTokenCount") if usage else None, previous.output),
        thinking=_count(usage.get("thoughtsTokenCount") if usage else None, previous.thinking),
        total=_count(usage.get("totalTokenCount") if usage else None, previous.total),
    )


def diagnostic(summary: VertexResponseSummary, responses: bool, phase: str) -> VertexEmptyResponseDiagnostic:
    return VertexEmptyResponseDiagnostic(
        stream=summary.stream,
        endpoint="responses" if responses else "chat_completions",
        attempt_phase=phase,
        finish_reason=summary.finish,
        block_reason=summary.block,
        content_state=summary.content_state,
        output_format=summary.output_format,
        reasoning_effort=summary.reasoning_effort,
        max_output_tokens=summary.limit,
        prompt=summary.prompt,
        output=summary.output,
        thinking=summary.thinking,
        total=summary.total,
        has_parts=summary.parts,
        has_text="text" in summary.outputs,
        has_thought="thought" in summary.outputs,
        has_tool="tool" in summary.outputs,
        has_other="other" in summary.outputs,
    )
