from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, get_args

from litellm.litellm_core_utils.core_helpers import as_object_list, as_str_mapping
from litellm.types.llms.vertex_ai import GeminiFinishReason, GenerateContentResponseBody
from litellm.types.utils import VertexEmptyResponseDiagnostic

from .transformation import candidate_emits_choice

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
    modalities: Final = config.get("responseModalities") or config.get("response_modalities")
    if modalities and modalities != ["TEXT"]:
        return "other"
    response: Final = as_str_mapping(config.get("responseFormat") or config.get("response_format")) or {}
    text: Final = as_str_mapping(response.get("text")) or {}
    if response and (not text or "audio" in response or "image" in response):
        return "other"
    mime: Final = (
        text.get("mimeType")
        or text.get("mime_type")
        or config.get("response_mime_type")
        or config.get("responseMimeType")
    )
    if mime not in (None, "application/json", "APPLICATION_JSON"):
        return "text" if mime in ("text/plain", "TEXT_PLAIN") else "other"
    if text.get("schema") is not None or any(
        config.get(key) is not None
        for key in ("response_schema", "responseSchema", "response_json_schema", "responseJsonSchema")
    ):
        return "json_schema"
    return "json_object" if mime else "text"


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
    config: Final = as_str_mapping(body.get("generationConfig") or body.get("generation_config"))
    if not config:
        return VertexResponseSummary(stream, "text", "default")
    return VertexResponseSummary(
        stream, _format(config), _effort(config), _count(config.get("max_output_tokens", config.get("maxOutputTokens")))
    )


def _output_kind(part: object) -> str | None:
    fields: Final = as_str_mapping(part)
    if not fields:
        return None
    text: Final = fields.get("text")
    if isinstance(text, str) and text and not text.isspace():
        return "thought" if fields.get("thought") is True else "text"
    match fields:
        case {"functionCall": {"name": str() as name}} | {"toolCall": {"toolType": str() as name}} if name:
            return "tool"
        case (
            {"inlineData": {"data": str() as value}}
            | {"fileData": {"fileUri": str() as value}}
            | {"executableCode": {"code": str() as value}}
            | {"codeExecutionResult": {"outcome": str() as value}}
            | {"toolResponse": {"toolType": str() as value}}
            | {"functionResponse": {"name": str() as value}}
        ) if value:
            return "other"
        case _:
            return None


def _first_choice(candidates: Sequence[object]) -> Mapping[str, object]:
    for candidate in candidates:
        if (fields := as_str_mapping(candidate)) is not None and candidate_emits_choice(fields):
            return fields
    return {}


def summarize(previous: VertexResponseSummary, body: GenerateContentResponseBody) -> VertexResponseSummary:
    candidates: Final = as_object_list(body.get("candidates")) or ()
    first: Final = _first_choice(candidates)
    content: Final = as_str_mapping(first.get("content")) or {}
    parts: Final = as_object_list(content.get("parts")) or ()
    usage: Final = as_str_mapping(body.get("usageMetadata")) or {}
    feedback: Final = as_str_mapping(body.get("promptFeedback")) or {}
    outputs: Final = previous.outputs.union(kind for kind in map(_output_kind, parts) if kind is not None)
    finish: Final = _reason(first.get("finishReason"), _FINISH, previous.finish)
    if previous.parts and outputs == previous.outputs and finish == previous.finish and not usage and not feedback:
        return previous
    return VertexResponseSummary(
        previous.stream,
        previous.output_format,
        previous.reasoning_effort,
        previous.limit,
        finish=finish,
        block=_reason(feedback.get("blockReason"), _BLOCK, previous.block),
        candidates=previous.candidates or bool(candidates),
        parts=previous.parts or bool(parts),
        outputs=outputs,
        prompt=_count(usage.get("promptTokenCount"), previous.prompt),
        output=_count(usage.get("candidatesTokenCount"), previous.output),
        thinking=_count(usage.get("thoughtsTokenCount"), previous.thinking),
        total=_count(usage.get("totalTokenCount"), previous.total),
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
