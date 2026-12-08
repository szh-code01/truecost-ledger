"""Read Codex's local session index and transcripts for historical import.

Codex's on-disk transcript format is not a public API. This reader therefore
uses only the session index plus tolerant JSONL parsing and skips unknown rows.
It never modifies files in the Codex data directory.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def codex_home() -> Path | None:
    candidates = []
    if os.environ.get("CODEX_HOME"):
        candidates.append(Path(os.environ["CODEX_HOME"]))
    candidates.extend([Path.home() / ".codex", Path(r"D:\Codex\Home")])
    for candidate in candidates:
        if (candidate / "session_index.jsonl").is_file():
            return candidate
    return None


def latest_session_info() -> tuple[str, str] | None:
    """Return the newest indexed thread id and update time, without reading transcripts."""
    home = codex_home()
    if home is None:
        return None
    index = home / "session_index.jsonl"
    try:
        rows = [json.loads(line) for line in index.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    except (OSError, json.JSONDecodeError):
        return None
    rows = [row for row in rows if isinstance(row, dict) and row.get("id")]
    if not rows:
        return None
    latest = max(rows, key=lambda row: row.get("updated_at") or "")
    return str(latest["id"]), str(latest.get("updated_at") or "")


def latest_session_id() -> str | None:
    info = latest_session_info()
    return info[0] if info else None


def latest_response_complete(session_id: str | None) -> bool:
    """Check the newest matching rollout marker, without extracting message text."""
    home = codex_home()
    if home is None or not session_id:
        return False
    paths = [p for p in (home / "sessions").rglob("rollout-*.jsonl") if session_id in p.name]
    if not paths:
        return False
    path = max(paths, key=lambda p: p.stat().st_mtime)
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 512_000))
            lines = stream.read().splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        payload = row.get("payload")
        if row.get("type") == "event_msg" and isinstance(payload, dict):
            marker = payload.get("type")
            if marker in {"task_started", "task_complete", "turn_aborted"}:
                return marker == "task_complete"
    return False


def _text_content(content, wanted):
    pieces = []
    if not isinstance(content, list):
        return ""
    for item in content:
        if isinstance(item, dict) and item.get("type") in wanted:
            value = item.get("text")
            if isinstance(value, str):
                pieces.append(value)
    return "\n".join(x for x in pieces if x).strip()


def _timestamp(value):
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
        except (OverflowError, OSError, ValueError):
            return None
    return value if isinstance(value, str) else None


def _usage(payload):
    value = payload.get("turn_token_usage") or payload.get("usage") or {}
    if not isinstance(value, dict):
        return None, None
    # Codex may nest provider data or change names; accept common spellings.
    input_tokens = value.get("input_tokens", value.get("input"))
    output_tokens = value.get("output_tokens", value.get("output"))
    for key in ("total_token_usage", "last_token_usage"):
        nested = value.get(key)
        if isinstance(nested, dict):
            input_tokens = input_tokens if input_tokens is not None else nested.get("input_tokens")
            output_tokens = output_tokens if output_tokens is not None else nested.get("output_tokens")
    return input_tokens, output_tokens


def read_history():
    home = codex_home()
    if home is None:
        return [], "Codex 历史目录未找到"
    index = home / "session_index.jsonl"
    by_id = {}
    for line in index.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(row, dict) and row.get("id"):
            by_id[str(row["id"])] = row

    transcripts = {session_id: [] for session_id in by_id}
    for path in (home / "sessions").rglob("rollout-*.jsonl"):
        # The common layout embeds the session id in the filename. For older
        # names, inspect the small session_meta record while parsing below.
        for session_id in by_id:
            if session_id in path.name:
                transcripts[session_id].append(path)

    conversations = []
    for session_id, meta in by_id.items():
        paths = sorted(transcripts.get(session_id, []), key=lambda p: p.name)
        if not paths:
            continue
        turns = {}
        workspace = meta.get("cwd", "")
        active_turn_id = None
        for path in paths:
            try:
                stream = path.open("r", encoding="utf-8", errors="replace")
            except OSError:
                continue
            with stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except (json.JSONDecodeError, TypeError):
                        continue
                    typ = event.get("type")
                    payload = event.get("payload")
                    if typ == "session_meta" and isinstance(payload, dict):
                        workspace = payload.get("cwd") or workspace
                        actual_id = payload.get("session_id") or payload.get("id")
                        if actual_id and str(actual_id) != session_id:
                            # Thread rollouts can have a separate session id;
                            # the indexed thread id must still be present in its filename.
                            if session_id not in path.name:
                                continue
                    if typ == "response_item" and isinstance(payload, dict) and payload.get("type") == "message":
                        role = payload.get("role")
                        md = payload.get("internal_chat_message_metadata_passthrough") or {}
                        turn_id = md.get("turn_id") if isinstance(md, dict) else None
                        if not turn_id:
                            continue
                        if role == "user":
                            text = _text_content(payload.get("content"), {"input_text"})
                            if not text:
                                continue
                            turn = turns.setdefault(str(turn_id), {"turn_key": str(turn_id), "usage": [], "subagents": [], "_usage_ids": set(), "_response_items": []})
                            active_turn_id = str(turn_id)
                            turn["prompt"] = text
                            turn["prompt_at"] = _timestamp(md.get("create_time")) or event.get("timestamp")
                            turn["transcript_path"] = str(path)
                        elif role == "assistant":
                            text = _text_content(payload.get("content"), {"output_text"})
                            if text:
                                turn = turns.setdefault(str(turn_id), {"turn_key": str(turn_id), "usage": [], "subagents": [], "_usage_ids": set(), "_response_items": []})
                                active_turn_id = str(turn_id)
                                if text not in turn["_response_items"]:
                                    turn["_response_items"].append(text)
                                    turn["response"] = "\n\n".join(turn["_response_items"])
                                turn["response_at"] = _timestamp(md.get("create_time")) or event.get("timestamp")
                                turn["transcript_path"] = str(path)
                                turn["model"] = payload.get("model") or turn.get("model")
                    elif typ == "response_item" and isinstance(payload, dict) and payload.get("type") in {"function_call", "custom_tool_call"}:
                        name = str(payload.get("name") or "").casefold()
                        if any(token in name for token in ("spawn_agent", "subagent", "delegate", "create_agent")):
                            call_turn = str(payload.get("turn_id") or active_turn_id or "")
                            if call_turn:
                                turn = turns.setdefault(call_turn, {"turn_key": call_turn, "usage": [], "subagents": [], "_usage_ids": set(), "_response_items": []})
                                turn["subagents"].append({"agent_type": name, "status": "unknown"})
                    elif typ == "token_usage_record" and isinstance(payload, dict):
                        turn_id = payload.get("turn_id")
                        if turn_id:
                            turn = turns.setdefault(str(turn_id), {"turn_key": str(turn_id), "usage": [], "subagents": [], "_usage_ids": set(), "_response_items": []})
                            tin, tout = _usage(payload)
                            identity = json.dumps([payload.get("response_id"), tin, tout], ensure_ascii=False)
                            if (tin is not None or tout is not None) and identity not in turn["_usage_ids"]:
                                turn["_usage_ids"].add(identity)
                                turn["usage"].append({"model": payload.get("model"), "token_usage": {"input_tokens": tin, "output_tokens": tout}})

        clean_turns = []
        for turn in turns.values():
            if not turn.get("prompt"):
                continue
            turn["status"] = "completed" if turn.get("response") else "interrupted"
            turn["workspace"] = workspace
            turn.pop("_usage_ids", None)
            turn.pop("_response_items", None)
            clean_turns.append(turn)
        if not clean_turns:
            continue
        clean_turns.sort(key=lambda item: item.get("prompt_at") or "")
        title = str(meta.get("thread_name") or "Codex 对话").strip()
        conversations.append({
            "session_id": session_id,
            "workspace": workspace,
            "title": title[:120],
            "started_at": clean_turns[0].get("prompt_at"),
            "turn_count": len(clean_turns),
            "turns": clean_turns,
        })
    conversations.sort(key=lambda item: item.get("started_at") or "", reverse=True)
    return conversations, None
