"""The text and function-calling subset of Chat Completions used by Pi."""

import json
import re

DEFAULT_MAX_TOKENS = 4096


def require(condition):
    if not condition:
        raise ValueError("Unsupported completion request")


def fields(obj, required, optional=frozenset()):
    require(isinstance(obj, dict) and required <= obj.keys() <= required | optional)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def schema(value, depth=0):
    # Tool parameters describe data. Don't give a schema resolver any references
    # to follow, even inside a nested property or alternative.
    require(depth <= 32)
    if isinstance(value, dict):
        for key, child in value.items():
            require(not key.startswith("$"))
            schema(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            schema(child, depth + 1)


def function(item, *, call):
    fields(item, {"type", "function", "id"} if call else {"type", "function"})
    require(item["type"] == "function")
    fn = item["function"]
    if call:
        fields(fn, {"name", "arguments"})
        require(isinstance(item["id"], str) and isinstance(fn["arguments"], str))
    else:
        fields(fn, {"name", "parameters"}, {"description"})
        require(isinstance(fn.get("description", ""), str) and isinstance(fn["parameters"], dict))
        schema(fn["parameters"])
    require(isinstance(fn["name"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", fn["name"]))


def message(item):
    require(isinstance(item, dict))
    role = item.get("role")
    if role == "assistant":
        fields(item, {"role", "content"}, {"tool_calls", "reasoning_content"})
        require(isinstance(item.get("reasoning_content", ""), str))
        calls = item.get("tool_calls", [])
        require(isinstance(calls, list) and len(calls) <= 128)
        for call in calls:
            function(call, call=True)
        if calls and item["content"] is None:
            return
    elif role == "tool":
        fields(item, {"role", "content", "tool_call_id"})
        require(isinstance(item["tool_call_id"], str))
    else:
        fields(item, {"role", "content"})
        require(role in ("system", "user"))
    content = item["content"]
    if isinstance(content, str):
        return
    require(isinstance(content, list) and 0 < len(content) <= 1024)
    for part in content:
        fields(part, {"type", "text"})
        require(part["type"] == "text" and isinstance(part["text"], str))


def completion(raw, alias, preset, *, max_tokens=DEFAULT_MAX_TOKENS):
    """Validate on the trusted side and re-encode; never forward the original bytes."""
    body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    fields(
        body, {"model", "messages", "stream"}, {"store", "stream_options", "max_completion_tokens", "tools"}
    )
    require(body["model"] == alias and body["stream"] is True and body.get("store", False) is False)
    if "stream_options" in body:
        fields(body["stream_options"], {"include_usage"})
        require(isinstance(body["stream_options"]["include_usage"], bool))
    tokens = body.get("max_completion_tokens", max_tokens)
    require(type(tokens) is int and 0 < tokens <= max_tokens)
    messages = body["messages"]
    require(isinstance(messages, list) and 0 < len(messages) <= 4096)
    for item in messages:
        message(item)
    tools = body.get("tools", [])
    require(isinstance(tools, list) and len(tools) <= 128)
    for tool in tools:
        function(tool, call=False)
    body.update(model=preset, max_completion_tokens=tokens, store=False)
    return json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
