"""Bounded incremental native response normalization. Proposals stay private until completion."""

import json
import math
from dataclasses import dataclass
from typing import Any

from agentos.models import Family, ModelRequest, ObjectSpec, Scalar, ToolCall

from agentos_server.providers.config import ProviderError
from agentos_server.providers.transport import decode


def validate_object(spec: ObjectSpec, data: dict[str, Any]) -> dict[str, Scalar]:
    types = {"string": (str,), "integer": (int,), "number": (float, int), "boolean": (bool,)}
    if set(data) != set(spec.fields) or any(
        type(data[k]) not in types[t] or (isinstance(data[k], float) and not math.isfinite(data[k]))
        for k, t in spec.fields.items()
    ):
        raise ProviderError("schema_mismatch")
    return data


@dataclass
class Proposal:
    id: str = ""
    name: str = ""
    arguments: str = ""
    signature: str | None = None
    complete: bool = False
    synthetic_id: bool = False


def checked_text(value: object) -> str:
    if not isinstance(value, str):
        raise ProviderError("malformed_response")
    value.encode("utf-8")
    return value


class Decoder:
    def __init__(self, family: Family, stream: bool) -> None:
        self.family = family
        self.stream = stream
        self.text = ""
        self.complete = False
        self.stop_reason = ""
        self.proposals: dict[int, Proposal] = {}
        self.inputs: int | None = None
        self.outputs: int | None = None

    def counts(self, inputs: Any, outputs: Any) -> None:
        for value, prior in ((inputs, self.inputs), (outputs, self.outputs)):
            if value is not None and (
                type(value) is not int
                or not 0 <= value <= 100_000_000
                or (prior is not None and value < prior)
            ):
                raise ProviderError("invalid_usage")
        if inputs is not None:
            self.inputs = inputs
        if outputs is not None:
            self.outputs = outputs

    def add(
        self,
        index: int,
        call_id: str,
        name: str,
        arguments: str,
        *,
        done: bool = False,
        signature: str | None = None,
    ) -> None:
        if type(index) is not int or not 0 <= index < 64:
            raise ProviderError("invalid_tool_index")
        part = self.proposals.setdefault(index, Proposal())
        if part.complete or len(self.proposals) > 8:
            raise ProviderError("invalid_tool_sequence")
        if call_id and part.id:
            raise ProviderError("duplicate_tool")
        part.id += call_id
        part.name += name
        part.arguments += arguments
        part.signature = signature or part.signature
        part.complete = done
        if len(part.arguments) > 16384 or len(part.name) > 64 or len(part.id) > 256:
            raise ProviderError("tool_limit")

    def stop(self, reason: str) -> None:
        if reason in ("length", "max_tokens", "MAX_TOKENS", "model_context_window_exceeded"):
            raise ProviderError("output_truncated")
        if reason in (
            "refusal",
            "content_filter",
            "SAFETY",
            "RECITATION",
            "BLOCKLIST",
            "PROHIBITED_CONTENT",
        ):
            raise ProviderError("refused")
        if reason not in ("stop", "STOP", "end_turn", "tool_use", "tool_calls", "stop_sequence"):
            raise ProviderError("unsupported_finish")
        if reason in ("tool_use", "tool_calls") and not self.proposals:
            raise ProviderError("incomplete_tool")
        self.complete = True

    def consume(self, frame: dict[str, Any]) -> str:
        if frame.get("error") or frame.get("type") == "error":
            raise ProviderError("provider_error")
        if self.complete and not (
            (self.family in ("compatible", "llama_cpp") and frame.get("choices") == [])
            or (
                self.family == "gemini"
                and self.stream
                and not frame.get("candidates")
                and frame.get("usageMetadata")
            )
        ):
            raise ProviderError("duplicate_completion")
        try:
            match self.family:
                case "openai":
                    delta = self.responses(frame)
                case "anthropic":
                    delta = self.messages(frame)
                case "gemini":
                    delta = self.gemini(frame)
                case "compatible" | "llama_cpp":
                    delta = self.chat(frame)
                case "ollama":
                    delta = self.ollama(frame)
            if not isinstance(delta, str) or len(self.text) + len(delta) > 131072:
                raise ProviderError("output_limit")
            self.text += delta
            return delta
        except (AttributeError, ValueError, KeyError, TypeError, IndexError, RecursionError):
            raise ProviderError("malformed_response") from None

    def responses(self, f: dict[str, Any]) -> str:
        event = f.get("type")
        if event in ("response.failed", "response.incomplete"):
            raise ProviderError(
                "output_truncated" if event == "response.incomplete" else "provider_error"
            )
        if event == "response.output_text.delta":
            return checked_text(f["delta"])
        if event == "response.refusal.delta":
            raise ProviderError("refused")
        if event == "response.output_item.added":
            item = f["item"]
            if item["type"] == "function_call":
                self.add(
                    f["output_index"], item["call_id"], item["name"], item.get("arguments", "")
                )
        if event == "response.function_call_arguments.delta":
            index = f["output_index"]
            if index not in self.proposals:
                raise ProviderError("invalid_tool_sequence")
            self.add(index, "", "", f["delta"])
        if self.stream and event != "response.completed":
            return ""
        response = f["response"] if self.stream else f
        if response["status"] == "failed":
            raise ProviderError("provider_error")
        if response["status"] != "completed":
            raise ProviderError("output_truncated")
        usage = response.get("usage") or {}
        self.counts(usage.get("input_tokens"), usage.get("output_tokens"))
        text = ""
        for index, item in enumerate(response["output"]):
            if item["type"] == "message":
                for part in item["content"]:
                    if part["type"] == "refusal":
                        raise ProviderError("refused")
                    if part["type"] == "output_text":
                        text += part["text"]
            elif item["type"] == "function_call":
                existing = self.proposals.get(index)
                if existing is None:
                    self.add(index, item["call_id"], item["name"], item["arguments"], done=True)
                elif (existing.id, existing.name, existing.arguments) == (
                    item["call_id"],
                    item["name"],
                    item["arguments"],
                ):
                    existing.complete = True
                else:
                    raise ProviderError("incomplete_tool")
        self.stop("stop")
        if self.text and text != self.text:
            raise ProviderError("stream_mismatch")
        return "" if self.text else text

    def messages(self, f: dict[str, Any]) -> str:
        event = f["type"]
        usage = f.get("usage") or {}
        if event == "message_start":
            usage = f["message"].get("usage") or {}
        tokens = usage.get("input_tokens")
        if tokens is not None:
            if type(tokens) is not int or tokens < 0:
                raise ProviderError("invalid_usage")
            for key in ("cache_creation_input_tokens", "cache_read_input_tokens"):
                extra = usage.get(key)
                if extra is not None:
                    if type(extra) is not int or extra < 0:
                        raise ProviderError("invalid_usage")
                    tokens += extra
        self.counts(tokens, usage.get("output_tokens"))
        if event == "message":
            pieces = []
            for index, block in enumerate(f["content"]):
                if block["type"] == "text":
                    pieces.append(block["text"])
                elif block["type"] == "tool_use":
                    self.add(
                        index, block["id"], block["name"], json.dumps(block["input"]), done=True
                    )
            self.stop(f["stop_reason"])
            return "".join(pieces)
        if event == "content_block_start":
            block = f["content_block"]
            if block["type"] == "tool_use":
                self.add(f["index"], block["id"], block["name"], "")
        if event == "content_block_delta":
            change = f["delta"]
            if change["type"] == "text_delta":
                return checked_text(change["text"])
            if change["type"] == "input_json_delta":
                self.add(f["index"], "", "", change["partial_json"])
        if event == "content_block_stop" and f["index"] in self.proposals:
            part = self.proposals[f["index"]]
            part.arguments = part.arguments or "{}"
            part.complete = True
        if event == "message_delta":
            self.stop_reason = f["delta"].get("stop_reason")
        if event == "message_stop":
            self.stop(self.stop_reason)
        return ""

    def chat(self, f: dict[str, Any]) -> str:
        usage = f.get("usage") or {}
        inputs, outputs = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if self.complete and (self.inputs is not None or self.outputs is not None):
            raise ProviderError("invalid_usage")
        self.counts(inputs, outputs)
        if usage.get("total_tokens") is not None and inputs is not None and outputs is not None:
            if type(usage["total_tokens"]) is not int or usage["total_tokens"] != inputs + outputs:
                raise ProviderError("invalid_usage")
        choices = f["choices"]
        if choices == [] and (usage or self.stream):
            return ""
        (choice,) = choices
        payload = choice["delta" if self.stream else "message"]
        if payload.get("refusal"):
            raise ProviderError("refused")
        for position, tool in enumerate(payload.get("tool_calls") or []):
            func = tool["function"]
            self.add(
                tool["index"] if self.stream else position,
                tool.get("id") or "",
                func.get("name") or "",
                func.get("arguments") or "",
            )
        reason = choice.get("finish_reason")
        if reason:
            self.stop(reason)
            for part in self.proposals.values():
                part.complete = True
        return payload.get("content") or ""

    def gemini(self, f: dict[str, Any]) -> str:

        if f.get("promptFeedback", {}).get("blockReason"):
            raise ProviderError("refused")
        usage = f.get("usageMetadata") or {}
        incoming = usage.get("promptTokenCount")
        total = usage.get("totalTokenCount")
        outgoing = (
            total - incoming
            if total is not None and incoming is not None
            else usage.get("candidatesTokenCount")
        )
        self.counts(incoming, outgoing)
        if self.stream and usage and not f.get("candidates"):
            return ""
        (candidate,) = f["candidates"]
        text = ""
        for part in (candidate.get("content") or {}).get("parts") or []:
            if part.get("thought"):
                continue
            if part.get("text") is not None:
                text += checked_text(part["text"])
            if part.get("functionCall") is not None:
                fn = part["functionCall"]
                i = len(self.proposals)
                self.add(
                    i,
                    fn.get("id") or f"gemini-{i}",
                    fn["name"],
                    json.dumps({} if fn.get("args") is None else fn["args"]),
                    done=True,
                    signature=part.get("thoughtSignature"),
                )
                self.proposals[i].synthetic_id = not fn.get("id")
        if candidate.get("finishReason"):
            self.stop(candidate["finishReason"])
        return text

    def ollama(self, f: dict[str, Any]) -> str:

        msg = f["message"]
        for tool in msg.get("tool_calls") or []:
            fn = tool["function"]
            i = len(self.proposals)
            self.add(
                i,
                tool.get("id") or f"ollama-{i}",
                fn["name"],
                json.dumps(fn["arguments"]),
                done=True,
            )
        if f["done"] is True:
            self.stop(f.get("done_reason") or "stop")
            self.counts(f.get("prompt_eval_count"), f.get("eval_count"))
        return "" if msg.get("content") is None else checked_text(msg["content"])

    def finish(self, request: ModelRequest) -> tuple[list[ToolCall], dict[str, Scalar] | None]:
        if not self.complete:
            raise ProviderError("truncated_stream")
        tools = {tool.name: tool.parameters for tool in request.tools}
        calls = []
        seen = set()
        for index in sorted(self.proposals):
            part = self.proposals[index]
            if not part.complete or not part.id or part.id in seen or part.name not in tools:
                raise ProviderError("invalid_tool")
            seen.add(part.id)
            arguments = validate_object(tools[part.name], decode(part.arguments))
            try:
                calls.append(
                    ToolCall(
                        id=part.id,
                        name=part.name,
                        arguments=arguments,
                        signature=part.signature,
                        synthetic_id=part.synthetic_id,
                    )
                )
            except ValueError:
                raise ProviderError("invalid_tool") from None
        if not self.text and not calls:
            raise ProviderError("empty_response")
        structured = validate_object(request.output, decode(self.text)) if request.output else None
        return calls, structured
