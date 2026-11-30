# TrueCost Ledger · 真账

### 看清 AI Agent 到底有没有帮你省钱、省时间。

Token 花得少，不代表任务做得值。**真账把质量、人工检查、返工和费用放在一起算**，帮你判断单 Agent、多 Agent 是否真的划算。

**导入 Codex 对话 → 记录任务结果 → 查看 ROI 报告**  
本地运行 · 数据留在自己的电脑 · 不用复制粘贴对话

## 立即体验

需要 Python 3.11+。克隆项目后，在目录中运行：

```bash
python -m roiledger demo
```

查看生成的示例报告：`reports/demo.md`

启动本地账本网页：

```bash
python -m roiledger serve
```

打开 <http://127.0.0.1:8765/>。Windows 用户也可以双击 `启动账本窗口.bat`。

## 它能帮你看什么

- **质量达标后才算节省**：没通过质量线的运行不计为成功节省。
- **把人工时间算进去**：比较人工基线与 Agent 运行中的实际人工投入。
- **对比单 Agent 和多 Agent**：查看费用、质量、耗时和交接失败。
- **直接导入 Codex 对话**：项目会话完成工作后，在网页点击醒目的“导入对话”即可。
- **生成可复核报告**：数据保存在本机 JSONL 文件，可生成 Markdown 报告。

## 怎么计算

```text
净节省时间 = 人工基线中位数 − Agent 运行的实际人工分钟
净收益 = 净节省时间 ÷ 60 × 人工时间估值 − AI/外部费用
```

实际人工时间包括准备、提示、检查、介入和返工。质量、费用或人工时间未知时，不会猜数补齐。演示报告使用合成数据，不代表真实测量结果。

## 当前版本

早期 Demo：已支持本地账本、Codex 对话导入、人工/单 Agent/多 Agent 记录和 ROI 报告；自动重写率分析、多 Agent 自动调度尚未实现。

## English

**Find out whether AI agents actually save time and money.** TrueCost Ledger compares quality, human review and rework effort, costs, and handoff outcomes—not just tokens. It runs locally, imports Codex conversations, and generates auditable ROI reports. Early demo; automated rewrite analysis and multi-agent orchestration are not implemented yet.
