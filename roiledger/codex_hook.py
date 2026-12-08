"""Capture Codex conversation turns locally for one-click import into the ledger."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CAPTURE = ROOT / "data" / "codex_conversations.jsonl"


def _append(record: dict[str, Any]) -> None:
    CAPTURE.parent.mkdir(parents=True, exist_ok=True)
    lock_path = CAPTURE.with_suffix(".lock")
    with lock_path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"\0"); lock_file.flush()
            lock_file.seek(0); msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try: _write(record)
            finally: lock_file.seek(0); msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try: _write(record)
            finally: fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _write(record: dict[str, Any]) -> None:
    record = {"timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
              "capture_id": uuid.uuid4().hex, **record}
    with CAPTURE.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def _turn_key(payload: dict[str, Any]) -> str:
    value = f"{payload.get('session_id', '')}:{payload.get('turn_id', '')}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _capture(action: str, payload: dict[str, Any]) -> None:
    base = {"kind": action, "session_id": payload.get("session_id"), "turn_id": payload.get("turn_id"),
            "turn_key": _turn_key(payload), "workspace": Path(str(payload.get("cwd") or ROOT)).name,
            "model": payload.get("model")}
    if action == "prompt":
        base["prompt"] = payload.get("prompt") if isinstance(payload.get("prompt"), str) else ""
        base["prompt_chars"] = len(base["prompt"])
    elif action == "usage":
        usage = payload.get("token_usage")
        base.update(status=payload.get("status", "unknown"), token_usage=usage if isinstance(usage, dict) else None,
                    agent_id=payload.get("agent_id"), agent_type=payload.get("agent_type"))
    elif action == "response":
        answer = payload.get("last_assistant_message")
        base.update(response=answer if isinstance(answer, str) else "",
                    status="completed", transcript_path=payload.get("transcript_path"),
                    stop_hook_active=bool(payload.get("stop_hook_active", False)))
    elif action == "interrupt":
        base.update(response="", status="interrupted", transcript_path=payload.get("transcript_path"))
    elif action == "subagent":
        message = payload.get("last_assistant_message")
        base.update(agent_id=payload.get("agent_id"), agent_type=payload.get("agent_type"),
                    response=message if isinstance(message, str) else "",
                    status="success" if isinstance(message, str) and message.strip() else "failed")
    _append(base)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    action = args[0] if args else ""
    try:
        payload = json.load(sys.stdin)
        if isinstance(payload, dict):
            normalized = {"prompt": "prompt", "usage": "usage", "stop": "response",
                          "interrupt": "interrupt", "subagent-stop": "subagent"}.get(action)
            if normalized: _capture(normalized, payload)
    except Exception as exc:
        try:
            log = ROOT / "logs" / "conversation-capture-error.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as stream:
                stream.write(f"{datetime.now().isoformat()} {type(exc).__name__}: {exc}\n")
        except OSError:
            pass
    if action in {"stop", "interrupt", "subagent-stop"}:
        sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
