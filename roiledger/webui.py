"""Tiny localhost web app; uses only the Python standard library."""
from __future__ import annotations

import json
import hashlib
import math
import re
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .ledger import append_event, new_id, read_events, validate
from .report import load_config, summarize
from .codex_history import read_history
from .activity import ForegroundActivityTracker

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "web" / "index.html"
CAPTURE = ROOT / "data" / "codex_conversations.jsonl"


def _read_activity(path: Path):
    if not path.exists(): return []
    rows = []
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            try: row = json.loads(line)
            except json.JSONDecodeError: continue
            if isinstance(row, dict): rows.append(row)
    return rows


def _report_payload(events, config, activity_events=None):
    tasks = [e for e in events if e.get("type") == "task_defined"]
    activity_events = activity_events or []
    rows = summarize(events, config, activity_events)
    unassigned = [e for e in activity_events if not e.get("session_id") or e.get("association") == "unassigned"]
    unassigned_summary = {}
    for category in ("human_active", "review_estimate"):
        matching = [e for e in unassigned if e.get("category") == category]
        unassigned_summary[category] = {"segments": len(matching), "seconds": round(sum(float(e.get("seconds") or 0) for e in matching), 1)}
    return {"tasks": tasks, "runs": rows, "config": config,
            "unassigned_activity": unassigned_summary,
            "issues": validate(events) if events else []}


def _read_capture(path: Path):
    if not path.exists(): return []
    records = []
    with path.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip(): continue
            try: row = json.loads(line)
            except json.JSONDecodeError as exc:
                if not line.endswith("\n") and stream.read() == "": break
                raise ValueError(f"对话缓存第 {line_no} 行损坏") from exc
            if isinstance(row, dict): records.append(row)
    return records


def _conversation_list(records, ledger_events):
    grouped = {}
    for event in records:
        session = event.get("session_id")
        if not session: continue
        conv = grouped.setdefault(session, {"session_id": session, "workspace": event.get("workspace", ""), "title": event.get("session_title", ""), "turns": {}})
        key = event.get("turn_key")
        if not key: continue
        turn = conv["turns"].setdefault(key, {"turn_key": key, "usage": [], "subagents": []})
        if event.get("kind") == "prompt": turn.update(prompt=event.get("prompt", ""), prompt_at=event.get("timestamp"), model=event.get("model"), workspace=event.get("workspace"))
        elif event.get("kind") == "usage": turn["usage"].append(event)
        elif event.get("kind") in {"response", "interrupt"}: turn.update(response=event.get("response", ""), status=event.get("status"), response_at=event.get("timestamp"), transcript_path=event.get("transcript_path"))
        elif event.get("kind") == "subagent": turn["subagents"].append(event)
    imported = {e.get("turn_id") for e in ledger_events if e.get("type") == "run_start" and e.get("source") == "codex_conversation"}
    result = []
    for session, conv in grouped.items():
        turns = list(conv["turns"].values())
        turns.sort(key=lambda t: t.get("prompt_at", ""))
        turns = [t for t in turns if "prompt" in t]
        if not turns: continue
        for turn in turns: turn["imported"] = turn["turn_key"] in imported
        first = turns[0]["prompt"].strip()
        title = conv.get("title") or next((line.strip().lstrip("#*- ") for line in first.splitlines() if line.strip()), "Codex 对话")
        title = title[:72] + ("…" if len(title) > 72 else "")
        imported_count = sum(t["turn_key"] in imported for t in turns)
        result.append({"session_id": session, "workspace": conv.get("workspace", ""), "title": title,
                       "started_at": turns[0].get("prompt_at"), "turn_count": len(turns),
                       "imported_count": imported_count, "imported": imported_count == len(turns),
                       "turns": turns})
    return sorted(result, key=lambda c: c.get("started_at") or "", reverse=True)


def _import_conversation(data_path, records, payload):
    session_id = payload.get("session_id")
    conversations = _conversation_list(records, read_events(data_path) if Path(data_path).exists() else [])
    conv = next((c for c in conversations if c["session_id"] == session_id), None)
    if not conv: raise ValueError("找不到这段对话；如果刚执行完，请先刷新对话列表")
    ready = [t for t in conv["turns"] if t.get("status") in {"completed", "interrupted"}]
    if not ready: raise ValueError("这段对话还没有完成的轮次")
    events = read_events(data_path) if Path(data_path).exists() else []
    tasks = {e["task_id"]: e for e in events if e.get("type") == "task_defined"}
    task_id = payload.get("task_id")
    if task_id and task_id not in tasks: raise ValueError("所选任务不存在")
    if not task_id:
        task_name, category, signature = _classify_task(conv)
        candidates = [e for e in tasks.values() if e.get("category", "待归类") == category]
        scored = sorted(((_task_similarity(signature, e.get("task_signature") or _task_signature(str(e.get("name", "")).removeprefix("待归类 · "))), e)
                         for e in candidates), key=lambda pair: pair[0], reverse=True)
        similarity, existing_task = scored[0] if scored else (0.0, None)
        if similarity < 0.76:
            existing_task = None
        task_id = existing_task["task_id"] if existing_task else "task-auto-" + hashlib.sha256((category + ":" + signature).encode("utf-8")).hexdigest()[:12]
        if task_id not in tasks:
            append_event(data_path, "task_defined", task_id, name=task_name, category=category, task_signature=signature,
                         classification_status="auto" if category != "待归类" else "待归类",
                         task_match_similarity=round(similarity, 3) if existing_task else None,
                         baseline_minutes=[], quality_standard="质量待观察；不依据没有后续要求判为达标",
                         source="codex_conversation")
    existing = {e.get("turn_id") for e in events if e.get("type") == "run_start" and e.get("source") == "codex_conversation"}
    existing_reworks = {(e.get("run_id"), e.get("followup_turn_id")) for e in events if e.get("type") == "rework"}
    added = 0
    ready.sort(key=lambda item: item.get("prompt_at") or "")
    for turn_index, turn in enumerate(ready):
        run_id = "dialog_" + turn["turn_key"]
        following = ready[turn_index + 1] if turn_index + 1 < len(ready) else None
        rework_status, rework_kind, rework_confidence, rework_evidence = _classify_followup(following.get("prompt", "") if following else None)
        if turn["turn_key"] in existing:
            rework_key = (run_id, following.get("turn_key") if following else None)
            if rework_kind and rework_key not in existing_reworks:
                append_event(data_path, "rework", task_id, run_id, kind=rework_kind, minutes=None,
                             classification="automatic_keyword_rule_v2", confidence=rework_confidence,
                             evidence=rework_evidence, followup_turn_id=rework_key[1])
                existing_reworks.add(rework_key)
            continue
        mode = "multi_agent" if turn.get("subagents") else "single_agent"
        append_event(data_path, "run_start", task_id, run_id, mode=mode, model=turn.get("model"),
                     source="codex_conversation", session_id=session_id, turn_id=turn["turn_key"],
                     source_prompt_at=turn.get("prompt_at"), source_response_at=turn.get("response_at"),
                     prompt_text=turn.get("prompt", ""), prompt_chars=len(turn.get("prompt", "")), workspace=turn.get("workspace", ""))
        for usage in turn.get("usage", []):
            append_event(data_path, "model_usage", task_id, run_id, model=usage.get("model"), status=usage.get("status", "unknown"),
                         usage=usage.get("token_usage"), agent_id=usage.get("agent_id"), agent_type=usage.get("agent_type"))
        for agent in turn.get("subagents", []):
            append_event(data_path, "handoff", task_id, run_id, from_role="supervisor", to_role=agent.get("agent_type") or "subagent",
                         agent_id=agent.get("agent_id"), status=agent.get("status", "unknown"), retries=0,
                         reason="" if agent.get("status") == "success" else "子 Agent 未返回最终消息", state_conflict=False)
        started = datetime.fromisoformat(turn["prompt_at"].replace("Z", "+00:00"))
        ended_raw = turn.get("response_at") or turn["prompt_at"]
        ended = datetime.fromisoformat(ended_raw.replace("Z", "+00:00"))
        elapsed = max(0.0, (ended - started).total_seconds() / 60)
        answer = turn.get("response", "")
        append_event(data_path, "run_end", task_id, run_id, status=turn.get("status"), duration_minutes=round(elapsed, 4),
                     output_text=answer, output_chars=len(answer), output_location=turn.get("transcript_path"),
                     rework_status=rework_status, rework_kind=rework_kind,
                     rework_confidence=rework_confidence, rework_evidence=rework_evidence)
        if rework_kind:
            append_event(data_path, "rework", task_id, run_id, kind=rework_kind, minutes=None,
                         classification="automatic_keyword_rule_v2", confidence=rework_confidence,
                         evidence=rework_evidence, followup_turn_id=following.get("turn_key"))
            existing_reworks.add((run_id, following.get("turn_key")))
        added += 1
    return task_id, added


def _classify_task(conv):
    title = str(conv.get("title") or "").strip()
    prompts = [t.get("prompt", "") for t in conv.get("turns", [])]
    first = next((line.strip() for p in prompts for line in p.splitlines() if line.strip()), "")
    generic = not title or bool(re.match(r"^(codex 对话|chat|new chat|conversation|untitled)(\b|\s|$)", title, re.I))
    base = first if generic else title
    haystack = (title + " " + " ".join(prompts[:2])).casefold()
    rules = [
        ("问题排查", r"报错|无法|不能打开|排查|故障|异常|error|bug|debug|troubleshoot"),
        ("软件开发", r"代码|开发|实现|编写|功能|接口|程序|python|javascript|typescript|build|implement|coding|refactor"),
        ("文档处理", r"文档|报告|说明|总结|润色|精炼|翻译|readme|documentation|write|summar"),
        ("数据分析", r"数据|统计|分析|表格|excel|csv|dashboard|analytics"),
        ("产品设计", r"设计|界面|窗口|布局|交互|视觉|ui|ux|mockup"),
        ("信息研究", r"调研|研究|资料|查找|比较|来源|research|survey"),
    ]
    category = next((name for name, pattern in rules if re.search(pattern, haystack, re.I)), "待归类")
    base = re.sub(r"\s+", " ", base).strip(" -:：#")[:72] or "未命名任务"
    task_name = base if category != "待归类" else f"待归类 · {base}"
    return task_name, category, _task_signature(base)


def _task_signature(value):
    text = str(value).casefold()
    normalized = re.sub(r"[^\w\u3400-\u9fff]+", "", text)
    latin = set(re.findall(r"[a-z0-9]{2,}", text))
    chinese = re.findall(r"[\u3400-\u9fff]", text)
    grams = {"zh:" + "".join(chinese[i:i + 2]) for i in range(max(0, len(chinese) - 1))}
    return " ".join(sorted(latin | grams)) or normalized[:48]


def _task_similarity(left, right):
    a, b = set(str(left).split()), set(str(right).split())
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return len(a & b) / len(a | b)


def _classify_followup(prompt):
    if not prompt or not prompt.strip():
        return "未观察到后续修改", None, None, None
    text = prompt.casefold()
    # Goal statements such as "做到 0 返工" describe what to avoid; they do
    # not ask the agent to redo its previous answer.
    if re.search(r"(?:0|零|避免|减少|杜绝|不要|不想|不希望).{0,5}(?:返工|重做|重写)", text):
        return "未识别到明确修改要求", None, None, None
    major_patterns = (
        r"(?:请|麻烦|重新)?(?:返工重做|推倒重来|从头(?:做|写|来)|全部重做|完全重做|重写一遍|重新做一遍)|(?:请|please)\s*(?:redo|rewrite|start over)",
        r"不符合要求|没有按(?:要求|我说的)|没按(?:要求|我说的)|不是我想要的|答非所问|仍然(?:错误|失败)|还是(?:错|不对)|不能用|没有解决|not what i asked|still fails|still wrong",
    )
    minor_patterns = (
        r"请把.{1,50}(?:改成|改为|换成|调整为|移到|删掉|删除|补上|加上)|把.{1,50}(?:改成|改为|换成|调整为|移到|删掉|删除|补上|加上)",
        r"(?:请|再|帮我)?(?:修改|调整|改一下|改成|改为|补充|加上|删掉|删除|精简|缩短|润色|换成|移动到)|(?<![a-z])(?:update|change|modify|adjust|add|remove|shorten|rephrase)(?![a-z])",
    )
    for patterns, kind, label in ((major_patterns, "rework", "检测到明确返工要求"),
                                  (minor_patterns, "fine_tune", "检测到明确修改要求")):
        for pattern in patterns:
            match = re.search(pattern, text, re.I)
            if match:
                evidence = prompt[max(0, match.start() - 18):min(len(prompt), match.end() + 18)].replace("\n", " ").strip()
                return label, kind, "high", evidence[:120]
    uncertain_patterns = (r"(?:有点|还是|似乎|好像|不太|不够).{0,12}(?:对|好|合适|清楚|完整|准确|满意)?",
                          r"(?:再|继续)(?:看看|检查|确认|完善|处理)|(?:something|something else|not quite|kind of|maybe).{0,30}")
    for pattern in uncertain_patterns:
        match = re.search(pattern, text, re.I)
        if match:
            evidence = prompt[max(0, match.start() - 18):min(len(prompt), match.end() + 18)].replace("\n", " ").strip()
            return "无法判断：后续内容含模糊信号", "unknown", "low", evidence[:120]
    return "未识别到明确修改要求", None, None, None


def make_handler(data_path: str, config_path: str, tracker=None):
    config = load_config(config_path if Path(config_path).exists() else None)
    activity_path = Path(data_path).parent / "activity.jsonl"
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "ROILedger/0.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, status, body, content_type="application/json; charset=utf-8"):
            body = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status, obj):
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                try: self._send(200, PAGE.read_text(encoding="utf-8"), "text/html; charset=utf-8")
                except OSError: self._json(500, {"error": "找不到界面文件 web/index.html"})
            elif path == "/api/state":
                try:
                    source = "data/demo.jsonl" if urlparse(self.path).query == "source=demo" else data_path
                    with lock:
                        events = read_events(source) if Path(source).exists() else []
                        activity = [] if source != data_path else _read_activity(activity_path)
                    self._json(200, _report_payload(events, config, activity))
                except (OSError, ValueError) as exc: self._json(400, {"error": str(exc)})
            elif path == "/api/activity":
                self._json(200, {"tracker": tracker.status() if tracker else {"supported": False, "enabled": False},
                                 "tracked_apps": ["Codex", "VS Code", "Cursor", "Windsurf", "Visual Studio", "JetBrains IDEs", "Sublime Text", "Notepad++"],
                                 "privacy": "仅进程名称、前台时长和系统空闲时长；不读取窗口标题、屏幕或输入内容"})
            elif path == "/api/conversations":
                try:
                    with lock:
                        events = read_events(data_path) if Path(data_path).exists() else []
                        records = _read_capture(CAPTURE)
                        live = _conversation_list(records, events)
                        history, history_error = read_history()
                    by_id = {c["session_id"]: c for c in history}
                    for conv in live:
                        existing = by_id.get(conv["session_id"])
                        if existing:
                            known = {t["turn_key"] for t in existing["turns"]}
                            existing["turns"].extend(t for t in conv["turns"] if t["turn_key"] not in known)
                            existing["turns"].sort(key=lambda t: t.get("prompt_at") or "")
                        else:
                            by_id[conv["session_id"]] = conv
                    conversations = list(by_id.values())
                    for conv in conversations:
                        turns = conv["turns"]
                        imported = {e.get("turn_id") for e in events if e.get("type") == "run_start" and e.get("source") == "codex_conversation"}
                        for turn in turns: turn["imported"] = turn["turn_key"] in imported
                        conv["imported_count"] = sum(t["imported"] for t in turns)
                        conv["imported"] = bool(turns) and conv["imported_count"] == len(turns)
                    conversations.sort(key=lambda c: c.get("started_at") or "", reverse=True)
                    # Large transcript bodies stay on the server; the browser
                    # receives only enough text to identify/search each task.
                    compact = []
                    for conv in conversations:
                        summary = {k: v for k, v in conv.items() if k != "turns"}
                        summary["turns"] = [{k: t.get(k) for k in ("turn_key", "prompt_at", "status", "imported")} for t in conv["turns"]]
                        summary["preview"] = next((t.get("prompt", "")[:500] for t in conv["turns"] if t.get("prompt")), "")
                        summary["search_text"] = "\n".join(
                            text for turn in conv["turns"]
                            for text in (turn.get("prompt", ""), turn.get("response", "")) if text
                        )[:16000]
                        compact.append(summary)
                    self._json(200, {"conversations": compact, "history_error": history_error,
                                     "tasks": [e for e in events if e.get("type") == "task_defined"]})
                except (OSError, ValueError) as exc: self._json(400, {"error": str(exc)})
            else: self._json(404, {"error": "页面不存在"})

        def do_POST(self):
            request_path = urlparse(self.path).path
            if request_path not in {"/api/record", "/api/import-conversation", "/api/settings"}:
                self._json(404, {"error": "接口不存在"}); return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 2 or length > 100_000: raise ValueError("提交内容长度无效")
                payload = json.loads(self.rfile.read(length))
                with lock:
                    if request_path == "/api/settings":
                        raw_rate = payload.get("hourly_value")
                        rate = None if raw_rate in (None, "") else float(raw_rate)
                        if rate is not None and (not math.isfinite(rate) or rate <= 0): raise ValueError("时薪必须是正数；留空则只显示时间")
                        config["hourly_value"] = rate
                        config["hourly_value_source"] = "用户设置" if rate is not None else "未设置；仅显示时间"
                        config["currency"] = "CNY"
                        Path(config_path).write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                        events = read_events(data_path) if Path(data_path).exists() else []
                        result = {"message": "时间估值已保存" if rate is not None else "已清空时薪；只显示时间",
                                  **_report_payload(events, config, _read_activity(activity_path))}
                        self._json(200, result)
                        return
                    if request_path == "/api/import-conversation":
                        records = _read_capture(CAPTURE)
                        history, _ = read_history()
                        session_ids = payload.get("session_ids") or [payload.get("session_id")]
                        if not isinstance(session_ids, list) or not session_ids or len(session_ids) > 100:
                            raise ValueError("请选择要导入的对话")
                        all_records = {}
                        live = _conversation_list(records, read_events(data_path) if Path(data_path).exists() else [])
                        for conv in history:
                            all_records[conv["session_id"]] = conv
                        for conv in live:
                            existing = all_records.get(conv["session_id"])
                            if existing:
                                known = {t["turn_key"] for t in existing["turns"]}
                                existing["turns"].extend(t for t in conv["turns"] if t["turn_key"] not in known)
                                existing["turns"].sort(key=lambda t: t.get("prompt_at") or "")
                            else:
                                all_records[conv["session_id"]] = conv
                        imported_sessions = 0
                        added = 0
                        task_id = None
                        for session_id in dict.fromkeys(session_ids):
                            conv = all_records.get(session_id)
                            if not conv:
                                raise ValueError("找不到所选 Codex 历史对话；请刷新列表")
                            synthetic = []
                            for turn in conv["turns"]:
                                base = {"session_id": session_id, "workspace": conv.get("workspace", ""),
                                        "session_title": conv.get("title", ""),
                                        "turn_key": turn["turn_key"], "model": turn.get("model"),
                                        "transcript_path": turn.get("transcript_path")}
                                synthetic.append({**base, "kind": "prompt", "prompt": turn.get("prompt", ""),
                                                  "timestamp": turn.get("prompt_at")})
                                for usage in turn.get("usage", []):
                                    synthetic.append({**base, **usage, "kind": "usage"})
                                synthetic.append({**base, "kind": "response", "response": turn.get("response", ""),
                                                  "status": turn.get("status"), "timestamp": turn.get("response_at")})
                            task_id, count = _import_conversation(data_path, synthetic,
                                                                 {"session_id": session_id, "task_id": payload.get("task_id")})
                            added += count
                            imported_sessions += 1
                        events = read_events(data_path)
                        result = {"message": f"已处理 {imported_sessions} 段对话，共导入 {added} 个新轮次", "task_id": task_id, "imported_turns": added,
                                  "conversations": []}
                        result.update(_report_payload(events, config, _read_activity(activity_path)))
                        self._json(200, result)
                        return
                    events = read_events(data_path) if Path(data_path).exists() else []
                    action = payload.get("action")
                    if action == "task":
                        task_id = (payload.get("task_id") or "").strip()
                        name = (payload.get("name") or "").strip()
                        quality_standard = (payload.get("quality_standard") or "").strip()
                        baseline = payload.get("baseline")
                        if not task_id or not name or not quality_standard or not isinstance(baseline, list) or len(baseline) < 3:
                            raise ValueError("请填写任务名称、质量标准和至少 3 个基线样本")
                        if any(not isinstance(x, (int, float)) or x <= 0 for x in baseline): raise ValueError("基线分钟必须都是正数")
                        if any(e.get("type") == "task_defined" and e.get("task_id") == task_id for e in events): raise ValueError("任务 ID 已存在，请更换 ID")
                        append_event(data_path, "task_defined", task_id, name=name, baseline_minutes=baseline, quality_standard=quality_standard)
                        result = {"message": "任务已创建"}
                    elif action == "run":
                        task_id = payload.get("task_id")
                        if not any(e.get("type") == "task_defined" and e.get("task_id") == task_id for e in events): raise ValueError("请先创建或选择任务")
                        mode = payload.get("mode")
                        if mode not in {"human", "single_agent", "multi_agent"}: raise ValueError("运行模式无效")
                        minutes = float(payload.get("human_minutes"))
                        quality = int(payload.get("quality"))
                        duration = float(payload.get("duration_minutes"))
                        if minutes < 0 or duration <= 0 or quality not in range(1, 6): raise ValueError("分钟数或质量评分无效")
                        cost_raw = payload.get("cost")
                        cost = float(cost_raw) if cost_raw not in (None, "") else None
                        if cost is not None and cost < 0: raise ValueError("费用不能为负数")
                        run_id = new_id("run")
                        cost_fields = {"api_cost": cost, "currency": payload.get("currency") or config["currency"],
                                       "cost_source": (payload.get("cost_source") or "未记录"),
                                       "cost_estimated": bool(payload.get("cost_estimated", False))}
                        append_event(data_path, "run_start", task_id, run_id, mode=mode, model=payload.get("model") or None,
                                     tokens_input=payload.get("tokens_input"), tokens_output=payload.get("tokens_output"), **cost_fields)
                        append_event(data_path, "run_end", task_id, run_id, human_minutes_actual=minutes, duration_minutes=duration,
                                     status="completed", quality_score=quality, **cost_fields, note=payload.get("note", ""))
                        append_event(data_path, "quality_rating", task_id, run_id, score=quality, note=payload.get("note", ""))
                        if mode == "multi_agent" and payload.get("handoff_status"):
                            append_event(data_path, "handoff", task_id, run_id, from_role="supervisor", to_role="worker",
                                         status=payload["handoff_status"], retries=int(payload.get("handoff_retries") or 0),
                                         reason=payload.get("handoff_reason") or "", state_conflict=bool(payload.get("state_conflict")))
                        result = {"message": "运行已记录", "run_id": run_id}
                    else: raise ValueError("未知记录类型")
                    events = read_events(data_path)
                result.update(_report_payload(events, config, _read_activity(activity_path)))
                self._json(200, result)
            except (ValueError, TypeError, KeyError, json.JSONDecodeError, OSError) as exc:
                self._json(400, {"error": str(exc)})

    return Handler


def serve(data_path="data/interactive.jsonl", config_path="config.json", host="127.0.0.1", port=8765, open_browser=False):
    activity_path = Path(data_path).parent / "activity.jsonl"
    tracker = ForegroundActivityTracker(activity_path)
    tracker.start()
    server = ThreadingHTTPServer((host, port), make_handler(data_path, config_path, tracker))
    url = f"http://{host}:{port}/"
    print(f"AI 协作 ROI 账本已启动：{url}（仅本机可访问；Ctrl+C 停止）", flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        server.server_close()
        tracker.stop()
