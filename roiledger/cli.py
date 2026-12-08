"""Command line interface."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .ledger import append_event, new_id, read_events, validate
from .report import load_config, write_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="roiledger", description="本地 AI 协作 ROI 事件账本")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("task", help="定义任务和人工基线")
    p.add_argument("--data", required=True); p.add_argument("--id", required=True); p.add_argument("--name", required=True)
    p.add_argument("--baseline", required=True, help="逗号分隔的人工分钟样本，建议至少 3 次")
    p.add_argument("--quality-standard", required=True)
    p = sub.add_parser("run", help="记录一次完整运行")
    p.add_argument("--data", required=True); p.add_argument("--task", required=True); p.add_argument("--mode", choices=["human", "single_agent", "multi_agent"], required=True)
    p.add_argument("--minutes", type=float, required=True, help="实际人工分钟；包含准备、提示、检查、介入、修正、返工")
    p.add_argument("--duration", type=float, help="墙钟延迟分钟")
    p.add_argument("--quality", type=int, choices=range(1, 6), required=True); p.add_argument("--model")
    p.add_argument("--tokens-in", type=int); p.add_argument("--tokens-out", type=int); p.add_argument("--cost", type=float)
    p.add_argument("--currency", default="DEMO"); p.add_argument("--cost-source", default="未记录")
    p.add_argument("--cost-estimated", choices=["true", "false"], default="true"); p.add_argument("--note", default="")
    p = sub.add_parser("handoff", help="记录 Agent 交接")
    p.add_argument("--data", required=True); p.add_argument("--task", required=True); p.add_argument("--run", required=True); p.add_argument("--from-role", required=True); p.add_argument("--to-role", required=True)
    p.add_argument("--status", choices=["success", "failed"], required=True); p.add_argument("--retries", type=int, default=0); p.add_argument("--reason", default=""); p.add_argument("--state-conflict", action="store_true")
    for name, help_text in (("intervention", "记录人工介入"), ("rework", "记录返工")):
        p = sub.add_parser(name, help=help_text); p.add_argument("--data", required=True); p.add_argument("--task", required=True); p.add_argument("--run", required=True); p.add_argument("--minutes", type=float, required=True)
        if name == "intervention": p.add_argument("--kind", choices=["confirmation", "correction", "rescue"], default="correction")
        else: p.add_argument("--reason", required=True)
        p.add_argument("--note", default="")
    p = sub.add_parser("quality", help="追加质量评分")
    p.add_argument("--data", required=True); p.add_argument("--task", required=True); p.add_argument("--run", required=True); p.add_argument("--score", type=int, choices=range(1, 6), required=True); p.add_argument("--note", default="")
    p = sub.add_parser("validate", help="校验 JSONL 结构和引用")
    p.add_argument("--data", required=True)
    p = sub.add_parser("report", help="生成 Markdown 报告")
    p.add_argument("--data", required=True); p.add_argument("--output", required=True); p.add_argument("--config", default="config.json")
    p = sub.add_parser("demo", help="生成合成演示数据和报告")
    p.add_argument("--data", default="data/demo.jsonl"); p.add_argument("--report", default="reports/demo.md"); p.add_argument("--config", default="config.json")
    p = sub.add_parser("serve", help="启动本地账本窗口")
    p.add_argument("--data", default="data/interactive.jsonl"); p.add_argument("--config", default="config.json")
    p.add_argument("--host", default="127.0.0.1"); p.add_argument("--port", type=int, default=8765); p.add_argument("--open", action="store_true")
    return parser


def _check_run(events: list[dict], task: str, run: str) -> None:
    starts = [e for e in events if e.get("type") == "run_start" and e.get("run_id") == run]
    if not starts or starts[0].get("task_id") != task:
        raise ValueError(f"运行 {run} 不存在，或不属于任务 {task}")


def _demo(path: Path) -> None:
    if path.exists():
        raise FileExistsError(f"演示数据已存在，为避免覆盖已停止：{path}。请指定一个新文件名。")
    task = "synthetic-email-triage"
    append_event(path, "task_defined", task, name="合成邮件分类", baseline_minutes=[18, 20, 22], quality_standard="类别正确，摘要不超过两句")
    samples = [
        ("human", 20, 20, 4, None, None, None, "人工基线示例"),
        ("single_agent", 5, 1.2, 4, 1200, 280, 0.012, "抽检通过；成本来自合成估算"),
        ("single_agent", 8, 1.5, 3, 1500, 350, 0.016, "发现分类错误，未达质量线"),
        ("multi_agent", 7, 2.8, 5, 2100, 510, 0.024, "主管复核后通过"),
    ]
    run_ids = []
    for mode, human_minutes, duration, score, tin, tout, cost, note in samples:
        run_id = new_id("run"); run_ids.append(run_id)
        append_event(path, "run_start", task, run_id, mode=mode, model="合成示例模型" if mode != "human" else None)
        append_event(path, "run_end", task, run_id, human_minutes_actual=human_minutes, duration_minutes=duration,
                     tokens_input=tin, tokens_output=tout, api_cost=cost, currency="DEMO",
                     cost_source="合成示例估算" if cost is not None else "不适用", cost_estimated=cost is not None,
                     status="completed", quality_score=score)
        append_event(path, "quality_rating", task, run_id, score=score, note="合成示例记录")
    append_event(path, "handoff", task, run_ids[3], from_role="supervisor", to_role="worker", status="failed", retries=1,
                 reason="首次响应缺少必填分类字段；重试后修复", state_conflict=True)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "task":
            baseline = [float(v.strip()) for v in args.baseline.split(",") if v.strip()]
            if not baseline or any(v <= 0 for v in baseline): raise ValueError("基线分钟必须是正数")
            append_event(args.data, "task_defined", args.id, name=args.name, baseline_minutes=baseline, quality_standard=args.quality_standard)
            print(f"已定义任务 {args.id}，基线样本 {len(baseline)} 次")
        elif args.command == "run":
            events = read_events(args.data)
            if not any(e.get("type") == "task_defined" and e.get("task_id") == args.task for e in events): raise ValueError(f"任务未定义：{args.task}")
            run_id = new_id("run")
            common = {"mode": args.mode, "model": args.model, "tokens_input": args.tokens_in, "tokens_output": args.tokens_out,
                      "api_cost": args.cost, "currency": args.currency, "cost_source": args.cost_source, "cost_estimated": args.cost_estimated == "true"}
            append_event(args.data, "run_start", args.task, run_id, **common)
            append_event(args.data, "run_end", args.task, run_id, human_minutes_actual=args.minutes, duration_minutes=args.duration,
                         status="completed", quality_score=args.quality, **common, note=args.note)
            append_event(args.data, "quality_rating", args.task, run_id, score=args.quality, note=args.note)
            print(f"已记录运行：{run_id}")
        elif args.command in {"handoff", "intervention", "rework", "quality"}:
            events = read_events(args.data); _check_run(events, args.task, args.run)
            if args.command == "handoff":
                fields = {"from_role": args.from_role, "to_role": args.to_role, "status": args.status, "retries": args.retries, "reason": args.reason, "state_conflict": args.state_conflict}
                typ = "handoff"
            elif args.command == "intervention": fields = {"minutes": args.minutes, "kind": args.kind, "note": args.note}; typ = "intervention"
            elif args.command == "rework": fields = {"minutes": args.minutes, "reason": args.reason, "note": args.note}; typ = "rework"
            else: fields = {"score": args.score, "note": args.note}; typ = "quality_rating"
            append_event(args.data, typ, args.task, args.run, **fields); print(f"已追加 {typ} 事件")
        elif args.command == "validate":
            issues = validate(read_events(args.data))
            if issues:
                print("发现问题：\n" + "\n".join(f"- {x}" for x in issues), file=sys.stderr); return 1
            print("校验通过")
        elif args.command == "report":
            events = read_events(args.data); issues = validate(events)
            if issues: raise ValueError("数据未通过校验：" + "; ".join(issues[:5]))
            activity_path = Path(args.data).parent / "activity.jsonl"
            activity = []
            if activity_path.exists():
                for line in activity_path.read_text(encoding="utf-8").splitlines():
                    try: row = json.loads(line)
                    except json.JSONDecodeError: continue
                    if isinstance(row, dict): activity.append(row)
            write_report(events, load_config(args.config if Path(args.config).exists() else None), args.output, args.data, activity)
            print(f"报告已写入：{args.output}")
        elif args.command == "demo":
            _demo(Path(args.data)); events = read_events(args.data); issues = validate(events)
            if issues: raise ValueError("示例数据校验失败：" + "; ".join(issues))
            write_report(events, load_config(args.config if Path(args.config).exists() else None), args.report, args.data)
            print(f"示例数据：{args.data}\n报告：{args.report}")
        elif args.command == "serve":
            from .webui import serve
            serve(args.data, args.config, args.host, args.port, args.open)
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr); return 2
