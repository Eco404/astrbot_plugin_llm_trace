"""Measure the text and media in one Provider request before serialization."""

import os
from urllib.parse import unquote_to_bytes


_MEDIA_PARTS = {"image_url": "image", "audio_url": "audio", "video_url": "video"}


def _media_size(ref):
    if ref.startswith("data:"):
        header, _, data = ref.partition(",")
        if not header.lower().endswith(";base64"):
            return len(unquote_to_bytes(data))
    elif ref.startswith("base64://"):
        data = ref[9:]
    else:
        path = ref.removeprefix("file://")
        return os.path.getsize(path) if os.path.isfile(path) else None
    # Three decoded bytes per four base64 characters, excluding padding.
    symbol_count = len(data) - sum(data.count(c) for c in "=\r\n\t ")
    return symbol_count * 6 // 8


def measure_request(req, serializer, schema_chars):
    media = {"image_bytes": 0, "audio_bytes": 0, "video_bytes": 0, "unknown_refs": 0}

    def add_media(kind, ref):
        size = _media_size(ref)
        if size is None:
            media["unknown_refs"] += 1
        else:
            media[f"{kind}_bytes"] += size

    def content_chars(content):
        if isinstance(content, str):
            return len(content)
        if not isinstance(content, list):
            return serializer.character_count(content)
        chars = 0
        for part in content:
            if hasattr(part, "model_dump"):
                part = part.model_dump()
            if not isinstance(part, dict):
                chars += serializer.character_count(part)
                continue
            kind = part.get("type")
            if kind in _MEDIA_PARTS:
                ref = part[kind]
                add_media(
                    _MEDIA_PARTS[kind], ref["url"] if isinstance(ref, dict) else ref
                )
            elif kind == "input_audio":
                add_media("audio", "base64://" + part[kind]["data"])
            elif kind == "text":
                chars += content_chars(part["text"])
            else:
                chars += serializer.message_character_count([{"content": [part]}])
        return chars

    for kind, refs in (("image", req.image_urls), ("audio", req.audio_urls)):
        for ref in refs or []:
            add_media(kind, ref)

    def message_chars(message):
        fields = {
            key: message[key]
            for key in ("reasoning_content", "tool_calls", "function_call")
            if key in message
        }
        return content_chars(
            message.get("content")
        ) + serializer.message_character_count([fields])

    stats = {
        "prompt_chars": len(req.prompt or ""),
        "system_prompt_chars": len(req.system_prompt or ""),
        "extra_user_chars": content_chars(req.extra_user_content_parts),
        "context_chars": 0,
        "tool_result_chars": 0,
        "tool_schema_chars": schema_chars,
    }
    contexts = req.contexts or []
    messages = [m.model_dump() if hasattr(m, "model_dump") else m for m in contexts]
    latest_user = None
    if not req.prompt:
        latest_user = next(
            (
                i
                for i in reversed(range(len(messages)))
                if messages[i].get("role") == "user"
            ),
            None,
        )
    for i, message in enumerate(messages):
        role = message.get("role")
        if role in ("system", "developer"):
            field = "system_prompt_chars"
        elif role == "tool":
            field = "tool_result_chars"
        elif i == latest_user:
            field = "prompt_chars"
        else:
            field = "context_chars"
        stats[field] += message_chars(message)
    results = req.tool_calls_result or []
    for result in results if isinstance(results, list) else [results]:
        if hasattr(result, "to_openai_messages"):
            for message in result.to_openai_messages():
                stats["tool_result_chars"] += message_chars(message)
        else:
            stats["tool_result_chars"] += serializer.character_count(result)
    stats["input_chars"] = sum(stats.values())
    media["total_bytes"] = sum(
        media[f"{kind}_bytes"] for kind in ("image", "audio", "video")
    )
    stats["media_bytes"] = media["total_bytes"]
    return stats, media
