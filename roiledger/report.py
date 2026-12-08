"""Transparent summaries and Markdown report generation."""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from .ledger import MODES

MODE_NAMES = {"human": "人工", "single_agent": "单 Agent", "multi_agent": "多 Agent"}


def _is_rework_avoidance_goal(text):
    import re
    return bool(text and re.search(r"(?:0|零|避免|减少|杜绝|不要|不想|不希望).{0,5}(?:返工|重做|重写)", str(text).casefold()))


def load_config(path: str | Path | None) -> dict[str, Any]:
    defaults = {"hourly_value": None, "currency": "CNY", "hourly_value_source": "未设置；仅显示时间", "quality_pass_threshold": 4}
    if path:
        with Path(path).open("r", encoding="utf-8") as f:
            supplied = json.load(f)
        defaults.update(supplied)
    return defaults


def summarize(events: list[dict[str, Any]], config: dict[str, Any], activity_events: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    tasks = {e["task_id"]: e for e in events if e.get("type") == "task_defined"}
    starts = {e.get("run_id"): e for e in events if e.get("type") == "run_start"}
    ends = {e.get("run_id"): e for e in events if e.get("type") == "run_end"}
    quality = {e.get("run_id"): e for e in events if e.get("type") == "quality_rating"}
    interventions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    reworks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    handoffs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    usage_events: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in events:
        if e.get("type") == "intervention": interventions[e.get("run_id")].append(e)
        elif e.get("type") == "rework": reworks[e.get("run_id")].append(e)
        elif e.get("type") == "handoff": handoffs[e.get("run_id")].append(e)
        elif e.get("type") == "model_usage": usage_events[e.get("run_id")].append(e)
    threshold = int(config["quality_pass_threshold"])
    rows = []
    for run_id, start in starts.items():
        end = ends.get(run_id, {})
        if not end: continue
        mode = start.get("mode")
        if mode not in MODES: continue
        task = tasks.get(start.get("task_id"), {})
        score_event = quality.get(run_id, {})
        score = score_event.get("score", end.get("quality_score"))
        quality_pass = score >= threshold if isinstance(score, (int, float)) else None
        manual = end.get("human_minutes_actual", start.get("human_minutes_actual"))
        if mode == "human" and manual is None:
            manual = end.get("duration_minutes")
        baseline_samples = task.get("baseline_minutes", [])
        baseline = statistics.median(baseline_samples) if baseline_samples else None
        raw_cost = end.get("api_cost", start.get("api_cost"))
        cost_source = end.get("cost_source", start.get("cost_source", "未记录"))
        estimated = end.get("cost_estimated", start.get("cost_estimated", True))
        # Only expose fees backed by an actual provider bill explicitly linked
        # to this run. Token-derived or user-entered estimates remain unknown.
        reliable_cost = (isinstance(raw_cost, (int, float)) and not estimated and
                         end.get("billing_verified", start.get("billing_verified", False)) is True and
                         bool(end.get("billing_reference", start.get("billing_reference"))))
        cost = raw_cost if reliable_cost else None
        hourly_value = config.get("hourly_value")
        # A human baseline is intentionally optional. Without it we report
        # measured effort and compare modes, but never claim time saved/profit.
        net_minutes = None
        cost_currency = end.get("currency", start.get("currency", config["currency"]))
        net_value = None
        if quality_pass is not True and mode != "human":
            # Do not call a failed run a saving; show its raw time delta separately.
            net_value = None
        usage = usage_events[run_id]
        def token_sum(keys: tuple[str, ...]) -> int | None:
            values = []
            for entry in usage:
                raw = entry.get("usage")
                if not isinstance(raw, dict): continue
                value = next((raw.get(key) for key in keys if isinstance(raw.get(key), (int, float))), None)
                if value is not None: values.append(value)
            return int(sum(values)) if values else None
        tokens_input = end.get("tokens_input", start.get("tokens_input"))
        tokens_output = end.get("tokens_output", start.get("tokens_output"))
        if tokens_input is None: tokens_input = token_sum(("input_tokens", "total_input_tokens", "prompt_tokens"))
        if tokens_output is None: tokens_output = token_sum(("output_tokens", "total_output_tokens", "completion_tokens"))
        active_seconds, review_seconds, observed_activity, interruptions, recovery_seconds = _activity_for_run(start, starts, activity_events or [])
        active_observed = active_seconds > 0
        review_observed = review_seconds > 0
        active_minutes = active_seconds / 60 if active_observed else None
        review_minutes = review_seconds / 60 if review_observed else None
        labor_cost = ((active_seconds + review_seconds) / 3600 * hourly_value
                      if observed_activity and isinstance(hourly_value, (int, float)) and hourly_value > 0 else None)
        valid_rework_events = [r for r in reworks[run_id]
                               if r.get("kind") in {"fine_tune", "rework"}
                               and not _is_rework_avoidance_goal(r.get("evidence"))]
        detected_reworks = [r.get("kind") for r in valid_rework_events]
        end_evidence = end.get("rework_evidence")
        flagged_goal_evidence = end_evidence or next((r.get("evidence") for r in reversed(reworks[run_id])
                                                       if _is_rework_avoidance_goal(r.get("evidence"))), None)
        end_kind = None if _is_rework_avoidance_goal(flagged_goal_evidence) else end.get("rework_kind")
        detected_kind = "rework" if "rework" in detected_reworks else ("fine_tune" if detected_reworks else end_kind)
        observed_status = ("检测到返工" if detected_kind == "rework" else "检测到微调" if detected_kind == "fine_tune"
                           else end.get("rework_status", "尚未评估"))
        rework_evidence = next((r.get("evidence") for r in reversed(valid_rework_events) if r.get("evidence")),
                               None if _is_rework_avoidance_goal(end_evidence) else end_evidence)
        if _is_rework_avoidance_goal(flagged_goal_evidence): observed_status = "未识别到明确修改要求"
        rows.append({"run_id": run_id, "task_id": start.get("task_id"), "task_name": task.get("name", start.get("task_id")),
                     "mode": mode, "baseline": baseline, "manual": manual, "net_minutes": net_minutes,
                     "human_active_minutes": active_minutes, "review_minutes_estimated": review_minutes,
                     "human_minutes_total": (active_seconds + review_seconds) / 60 if observed_activity else None,
                     "interruption_count": interruptions,
                     "recovery_operation_minutes": recovery_seconds / 60 if observed_activity else None,
                     "human_cost": labor_cost, "activity_observed": active_observed,
                     "duration": end.get("duration_minutes"), "cost": cost, "currency": cost_currency,
                     "cost_estimated": estimated, "score": score, "passed": quality_pass, "net_value": net_value,
                     "cost_source": cost_source if reliable_cost else "未知；无逐任务账单凭据",
                     "tokens_in": tokens_input, "tokens_out": tokens_output,
                     "source": start.get("source", "manual"), "status": end.get("status", "unknown"),
                     "task_category": task.get("category", "待归类"),
                     "rework_status": observed_status,
                     "rework_kind": detected_kind,
                     "rework_evidence": rework_evidence,
                     "output_chars": end.get("output_chars"), "output_location": end.get("output_location"),
                     "prompt_text": start.get("prompt_text"), "output_text": end.get("output_text"),
                     "handoffs": handoffs[run_id], "interventions": interventions[run_id], "reworks": reworks[run_id],
                     "handoff_failures": sum(1 for h in handoffs[run_id] if h.get("status") == "failed"),
                     "intervention_minutes": sum(float(i.get("minutes") or 0) for i in interventions[run_id]),
                     "rework_minutes": sum(float(r.get("minutes") or 0) for r in reworks[run_id])})
    return rows


def _parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        return __import__("datetime").datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _activity_for_run(start, starts, activity_events):
    session_id = start.get("session_id")
    start_at = _parse_time(start.get("source_prompt_at"))
    if not session_id or not start_at:
        return 0.0, 0.0, False, 0, 0.0
    same_session = [e for e in starts.values() if e.get("session_id") == session_id and _parse_time(e.get("source_prompt_at"))]
    same_session.sort(key=lambda e: _parse_time(e["source_prompt_at"]))
    run_id = start.get("run_id")
    index = next((i for i, item in enumerate(same_session) if item.get("run_id") == run_id), -1)
    next_at = _parse_time(same_session[index + 1].get("source_prompt_at")) if 0 <= index < len(same_session) - 1 else None
    response_at = _parse_time(start.get("source_response_at"))
    matching = [e for e in activity_events if e.get("session_id") == session_id]
    if next_at is None:
        ends = [_parse_time(e.get("ended_at")) for e in matching]
        latest_activity = max((t for t in ends if t), default=None)
        next_at = max([t for t in (response_at, latest_activity) if t], default=response_at or start_at)
    active = review = 0.0
    intervals = []
    observed = False
    for event in matching:
        event_start, event_end = _parse_time(event.get("started_at")), _parse_time(event.get("ended_at"))
        if not event_start or not event_end or event_end <= start_at or event_start >= next_at:
            continue
        span = (event_end - event_start).total_seconds()
        if span <= 0:
            continue
        overlap = max(0.0, (min(event_end, next_at) - max(event_start, start_at)).total_seconds())
        if overlap <= 0:
            continue
        observed = True
        # Use the timestamp intersection so a segment spanning turns is split
        # between them without double-counting.
        if event.get("category") == "human_active": active += overlap
        elif event.get("category") == "review_estimate": review += overlap
        intervals.append((max(event_start, start_at), min(event_end, next_at), event.get("category"), overlap))
    intervals.sort(key=lambda item: item[0])
    interruptions = 0
    recovery_seconds = 0.0
    recovering = False
    previous_end = None
    for interval_start, interval_end, category, overlap in intervals:
        if previous_end and (interval_start - previous_end).total_seconds() >= 300:
            interruptions += 1
            recovering = True
        if recovering and category == "human_active":
            recovery_seconds += overlap
        elif category == "review_estimate":
            recovering = False
        previous_end = max(previous_end, interval_end) if previous_end else interval_end
    return active, review, observed, interruptions, recovery_seconds


def _fmt(value: Any, digits: int = 1) -> str:
    return "未知" if value is None else f"{value:.{digits}f}" if isinstance(value, (int, float)) else str(value)


def render_report(events: list[dict[str, Any]], config: dict[str, Any], source: str = "", activity_events=None) -> str:
    rows = summarize(events, config, activity_events or [])
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows: by_task[row["task_id"]].append(row)
    rate = config.get("hourly_value")
    rate_text = f"{rate:g} {config.get('currency', 'CNY')}/小时" if isinstance(rate, (int, float)) else "未设置（仅显示时间）"
    out = ["# AI 协作 ROI 账本报告", "", f"数据：`{source or '未注明'}`　·　生成：{__import__('datetime').datetime.now().astimezone().isoformat(timespec='minutes')}",
           f"时薪：{rate_text}　·　自动采集：Codex / 常见编辑器前台活动", ""]
    for task_id, task_rows in by_task.items():
        task = next((e for e in events if e.get("type") == "task_defined" and e.get("task_id") == task_id), {})
        out += [f"## {task.get('name', task_id)}", "", f"类别：{task.get('category', '待归类')}　·　质量：按后续对话观察；未观察到返工不代表达标", "", "> 以下为描述性汇总，不代表 Agent 模式导致了结果差异。同一任务类别不保证难度、模型、工具权限或验收标准相同；样本少、配置缺失或指标未知时，不据此判定哪种模式更划算。", "",
                "| Agent 模式 | 运行数 | 记录到的操作中位数（非总量；覆盖） | 结果查看估算（覆盖） | 中断 / 恢复操作 | 人工时间价值 | Token 输入/输出 | API 费用 | 观察到的返工 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for mode in ("single_agent", "multi_agent", "human"):
            subset = [r for r in task_rows if r["mode"] == mode]
            if not subset: continue
            active = [r["human_active_minutes"] for r in subset if r["human_active_minutes"] is not None]
            review = [r["review_minutes_estimated"] for r in subset if r["review_minutes_estimated"] is not None]
            active_n = sum(r["activity_observed"] for r in subset)
            review_n = sum(r["review_minutes_estimated"] is not None for r in subset)
            labor = [r["human_cost"] for r in subset if r["human_cost"] is not None]
            tins = [r["tokens_in"] for r in subset if isinstance(r["tokens_in"], (int, float))]
            touts = [r["tokens_out"] for r in subset if isinstance(r["tokens_out"], (int, float))]
            costs = [r["cost"] for r in subset if isinstance(r["cost"], (int, float))]
            reworks = sum(r["rework_kind"] == "rework" for r in subset)
            tweaks = sum(r["rework_kind"] == "fine_tune" for r in subset)
            interruptions = sum(r["interruption_count"] for r in subset)
            recovery = [r["recovery_operation_minutes"] for r in subset if r["recovery_operation_minutes"] is not None]
            cost_text = f"{sum(costs):.4f} {config.get('currency', 'CNY')}" if costs else "未知"
            labor_text = f"{statistics.median(labor):.2f} {config.get('currency', 'CNY')}" if labor else "未设置"
            interruption_text = f"{interruptions} 次 / {_fmt(sum(recovery) if recovery else None)} 分"
            out.append(f"| {MODE_NAMES[mode]} | {len(subset)} | {_fmt(statistics.median(active) if active else None)} 分（{active_n}/{len(subset)} 次有片段） | {_fmt(statistics.median(review) if review else None)} 分（估算；{review_n}/{len(subset)} 次） | {interruption_text} | {labor_text} | {sum(tins) if tins else '未知'}/{sum(touts) if touts else '未知'} | {cost_text} | 返工 {reworks} · 微调 {tweaks} |")
        out += ["", "### 运行明细", "", "| 时间 | 模式 | 记录到的操作（非总量） | 查看估算 | 中断 / 恢复操作 | 人工时间价值 | Token 输入/输出 | 质量观察 | 返工观察 |", "|---|---|---:|---:|---:|---:|---:|---|---|"]
        for row in task_rows:
            tokens = f"{row['tokens_in'] if row['tokens_in'] is not None else '未知'}/{row['tokens_out'] if row['tokens_out'] is not None else '未知'}"
            quality = (f"{row['score']}/5（{'达标' if row['passed'] is True else '未达标' if row['passed'] is False else '已评分'}）"
                       if row["score"] is not None else "未评分")
            labor_text = f"{row['human_cost']:.2f} {config.get('currency', 'CNY')}" if row["human_cost"] is not None else "未设置"
            recovery = _fmt(row["recovery_operation_minutes"])
            out.append(f"| `{row['run_id']}` | {MODE_NAMES[row['mode']]} | {_fmt(row['human_active_minutes'])} 分 | {_fmt(row['review_minutes_estimated'])} 分 | {row['interruption_count']} 次 / {recovery} 分 | {labor_text} | {tokens} | {quality} | {row['rework_status']} |")
        out.append("")
    if not rows: out += ["## 暂无运行记录", "", "导入 Codex 历史对话后，任务、提示、回复和 Token 会自动进入账本。", ""]
    out += ["### 口径", "", "实际操作时间来自 Codex 与常见编辑器的前台时长，并使用系统空闲计时暂停；查看时间只在 Codex 响应完成后以闲置前台时长估算，单列展示。应用切换按单一前台时间轴记录，不重复累计。中断暂按连续活动区间间隔至少 5 分钟识别；恢复操作时间是中断后实际检测到的操作时长子集，已包含在实际操作时间内，不另加固定惩罚。未设置时薪时仅显示时间。没有可靠账单时 API 费用为未知，不从 Token 推算。未观察到后续返工不等于质量通过；任务无人工基线时不声称净节省或净收益。", ""]
    return "\n".join(out)


def write_report(events: list[dict[str, Any]], config: dict[str, Any], output: str | Path, source: str = "", activity_events=None) -> None:
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_report(events, config, source, activity_events), encoding="utf-8")
