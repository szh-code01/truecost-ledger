"""Append-only JSONL event storage and validation."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

EVENT_TYPES = {"task_defined", "run_start", "run_end", "model_usage", "handoff", "intervention", "rework", "quality_rating"}
MODES = {"human", "single_agent", "multi_agent"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def append_event(path: str | Path, event_type: str, task_id: str, run_id: str | None = None, **fields: Any) -> dict[str, Any]:
    if event_type not in EVENT_TYPES:
        raise ValueError(f"未知事件类型：{event_type}")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    event = {"timestamp": now(), "event_id": new_id("evt"), "type": event_type, "task_id": task_id, "run_id": run_id, **fields}
    with target.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
    return event


def read_events(path: str | Path) -> list[dict[str, Any]]:
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"找不到事件文件：{target}")
    events = []
    with target.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"第 {line_no} 行不是有效 JSON：{exc.msg}") from exc
            if not isinstance(event, dict):
                raise ValueError(f"第 {line_no} 行必须是 JSON 对象")
            events.append(event)
    return events


def validate(events: Iterable[dict[str, Any]]) -> list[str]:
    events = list(events)
    issues: list[str] = []
    tasks: set[str] = set()
    starts: dict[str, dict[str, Any]] = {}
    ends: set[str] = set()
    ids: set[str] = set()
    for i, e in enumerate(events, 1):
        for key in ("timestamp", "event_id", "type", "task_id", "run_id"):
            if key not in e:
                issues.append(f"第 {i} 行缺少 {key}")
        if e.get("event_id") in ids:
            issues.append(f"第 {i} 行 event_id 重复")
        ids.add(e.get("event_id"))
        typ, task, run = e.get("type"), e.get("task_id"), e.get("run_id")
        if typ not in EVENT_TYPES:
            issues.append(f"第 {i} 行事件类型无效：{typ}")
        if typ == "task_defined":
            if not task or task in tasks:
                issues.append(f"第 {i} 行任务 ID 为空或重复：{task}")
            tasks.add(task)
            if not isinstance(e.get("baseline_minutes"), list):
                issues.append(f"第 {i} 行人工基线样本格式无效")
            elif any(not isinstance(value, (int, float)) or value <= 0 for value in e["baseline_minutes"]):
                issues.append(f"第 {i} 行人工基线样本必须是正数")
        elif typ == "run_start":
            if not run or run in starts:
                issues.append(f"第 {i} 行运行 ID 为空或重复：{run}")
            starts[run] = e
            if e.get("mode") not in MODES:
                issues.append(f"第 {i} 行运行模式无效")
        elif typ == "run_end":
            if run not in starts:
                issues.append(f"第 {i} 行结束事件没有对应的开始事件：{run}")
            elif starts[run].get("task_id") != task:
                issues.append(f"第 {i} 行结束事件的任务 ID 与开始事件不一致：{run}")
            if run in ends:
                issues.append(f"第 {i} 行运行重复结束：{run}")
            ends.add(run)
        elif typ in EVENT_TYPES - {"task_defined", "run_start", "run_end"} and run not in starts:
            issues.append(f"第 {i} 行过程事件没有对应的运行：{run}")
        elif typ in EVENT_TYPES - {"task_defined", "run_start", "run_end"} and starts.get(run, {}).get("task_id") != task:
            issues.append(f"第 {i} 行过程事件的任务 ID 与运行不一致：{run}")
        if typ != "task_defined" and task not in tasks:
            issues.append(f"第 {i} 行引用了未定义任务：{task}")
    for run, start in starts.items():
        if run not in ends:
            issues.append(f"运行 {run} 缺少 run_end")
    return issues
