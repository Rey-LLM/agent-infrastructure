"""Map the shared input to each provider's native generation contract."""

import json
from typing import Any

from agentos.models import Family, ModelRequest, ToolExchange

from agentos_server.providers.config import Provider
from agentos_server.providers.responses import validate_object


def build_request(provider: Provider, request: ModelRequest, stream: bool) -> dict[str, Any]:
    functions = [
        {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters.schema_object(),
        }
        for tool in request.tools
    ]
    schema = request.output.schema_object() if request.output else None
    limit = request.max_output_tokens
    prompt = request.prompt
    system_prompt = request.system_prompt
    temperature = request.temperature
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    data: dict[str, Any] = {"model": provider.model, "stream": stream}
    match provider.family:
        case "openai":
            data.update(input=prompt, max_output_tokens=limit, store=False)
            if system_prompt is not None:
                data["instructions"] = system_prompt
            if temperature is not None:
                data["temperature"] = temperature
            if functions:
                data["tools"] = [{"type": "function", "strict": True, **f} for f in functions]
            if schema:
                data["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": "answer",
                        "strict": True,
                        "schema": schema,
                    }
                }
        case "anthropic":
            data.update(messages=messages, max_tokens=limit)
            if system_prompt is not None:
                data["system"] = system_prompt
            if temperature is not None:
                data["temperature"] = temperature
            if functions:
                data["tools"] = [
                    {
                        "name": f["name"],
                        "description": f["description"],
                        "input_schema": f["parameters"],
                    }
                    for f in functions
                ]
            if schema:
                data["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
        case "gemini":
            params: dict[str, Any] = {"maxOutputTokens": limit}
            if temperature is not None:
                params["temperature"] = temperature
            data = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": params,
            }
            if system_prompt is not None:
                data["systemInstruction"] = {"parts": [{"text": system_prompt}]}
            if functions:
                data["tools"] = [
                    {
                        "functionDeclarations": [
                            {
                                "name": f["name"],
                                "description": f["description"],
                                "parametersJsonSchema": f["parameters"],
                            }
                            for f in functions
                        ]
                    }
                ]
            if schema:
                params.update(responseMimeType="application/json", responseJsonSchema=schema)
        case "ollama" | "compatible" | "llama_cpp":
            if system_prompt is not None:
                messages = [{"role": "system", "content": system_prompt}, *messages]
            data["messages"] = messages
            if functions:
                data["tools"] = [{"type": "function", "function": f} for f in functions]
            if provider.family == "ollama":
                effective_ctx = (
                    min(provider.context_tokens, request.max_context_tokens)
                    if request.max_context_tokens is not None
                    else provider.context_tokens
                )
                opts: dict[str, Any] = {"num_predict": limit, "num_ctx": effective_ctx}
                if temperature is not None:
                    opts["temperature"] = temperature
                data["options"] = opts
                if schema:
                    data["format"] = schema
            else:
                data["max_tokens"] = limit
                if temperature is not None:
                    data["temperature"] = temperature
                if stream:
                    data["stream_options"] = {"include_usage": True}
                if schema:
                    data["response_format"] = {
                        "type": "json_schema",
                        "json_schema": {"name": "answer", "schema": schema, "strict": True},
                    }
    if request.continuation:
        tools = {tool.name: tool.parameters for tool in request.tools}
        pairs = request.continuation.exchanges
        for pair in pairs:
            validate_object(tools[pair.call.name], pair.call.arguments)
        append_results(data, provider.family, pairs)
    return data


def append_results(body: dict[str, Any], family: Family, pairs: tuple[ToolExchange, ...]) -> None:
    if family == "openai":
        messages: list[dict[str, Any]] = [{"role": "user", "content": body["input"]}]
        for pair in pairs:
            call = pair.call
            messages.append(
                {
                    "type": "function_call",
                    "call_id": call.id,
                    "name": call.name,
                    "arguments": json.dumps(call.arguments),
                }
            )
            messages.append(
                {"type": "function_call_output", "call_id": call.id, "output": pair.output}
            )
        body["input"] = messages
    elif family == "anthropic":
        body["messages"].extend(
            [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": p.call.id,
                            "name": p.call.name,
                            "input": p.call.arguments,
                        }
                        for p in pairs
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": p.call.id, "content": p.output}
                        for p in pairs
                    ],
                },
            ]
        )
    elif family == "gemini":
        parts: list[dict[str, Any]] = []
        responses = []
        for pair in pairs:
            call = pair.call
            fn: dict[str, Any] = {"name": call.name, "args": call.arguments}
            response: dict[str, Any] = {"name": call.name, "response": {"result": pair.output}}
            if not call.synthetic_id:
                fn["id"] = call.id
                response["id"] = call.id
            part: dict[str, Any] = {"functionCall": fn}
            if call.signature:
                part["thoughtSignature"] = call.signature
            parts.append(part)
            responses.append({"functionResponse": response})
        body["contents"].extend(
            [{"role": "model", "parts": parts}, {"role": "user", "parts": responses}]
        )
    else:
        ollama = family == "ollama"
        tools = []
        for pair in pairs:
            call = pair.call
            arguments = call.arguments if ollama else json.dumps(call.arguments)
            tool: dict[str, Any] = {"function": {"name": call.name, "arguments": arguments}}
            if not ollama:
                tool.update(id=call.id, type="function")
            tools.append(tool)
        body["messages"].append({"role": "assistant", "content": "", "tool_calls": tools})
        for pair in pairs:
            result = {"role": "tool", "content": pair.output}
            if ollama:
                result["tool_name"] = pair.call.name
            else:
                result["tool_call_id"] = pair.call.id
            body["messages"].append(result)
