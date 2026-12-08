# TrueCost Ledger · 真账

**Token 便宜，不等于任务划算。**

真账记录 AI 任务里**采集到的人工操作、结果查看估算、后续修改证据、Token 和可靠账单**，并把缺失的数据明确标成未知。它帮助开发者看清 AI 协作的真实投入；数据不完整时，不给 ROI 结论。

> **差异化：不拿 Token 代替 ROI，也不把“没记录到”说成“没有发生”。**

本地运行 · Codex 历史可选导入 · 数据留在自己的电脑

## 立即体验

需要 Python 3.11 或更新版本。

```bash
python -m roiledger demo
python -m roiledger serve
```

打开 <http://127.0.0.1:8765/>。Windows 用户也可以双击 `启动账本窗口.bat`；首次安装桌面快捷方式可运行 `安装稳定窗口.bat`。

## 你能看清什么

- **时间记录覆盖率**：显示多少次运行采集到活动；只称“记录到的时间”，不冒充任务总投入。无法关联任务的活动会单独列出。
- **返工有据可查**：区分返工、微调与无法判断，并保留触发分类的对话片段。
- **质量不靠猜**：没有验收或评分证据时，质量保持“未评分”。没有观察到修改，也不代表结果达标。
- **费用不靠 Token 推算**：没有关联到任务的可靠账单凭据时，费用显示“未知”。
- **本机处理**：Codex 历史由你主动选择导入；不读取屏幕、窗口标题或输入内容，不上传账本数据。

## 当前边界

这是一个早期 Windows Demo，适合试用和检查记录，不适合据此下 ROI 结论。前台活动是采集到的片段；查看时间是短时闲置前台估算，可能包含停顿；返工识别使用对话规则，可能误判或漏判。当前未接入逐任务账单，费用保持未知。多 Agent 自动调度与可靠的质量验收证据尚未实现。

先验证账本能否稳定、可复核地记录，再考虑比较 Agent 模式。

## English

**Tokens are not ROI.** TrueCost Ledger records observed human activity, estimated review time, evidence of follow-up changes, token usage, and verified costs. Missing evidence stays unknown. It runs locally and imports Codex history only when you choose.
