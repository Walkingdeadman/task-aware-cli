# 给 AI 的 Task-Aware CLI 迭代 SOP 模板

将下面这段提示词直接发给你的 Coding Agent（如 Claude Code / Codex / Antigravity / 本地模型），即可围绕任意目标 CLI 启动一轮可度量的优化：

---

```markdown
请围绕 `<目标 CLI 路径>` 执行一轮 Task-Aware CLI 迭代优化。遵守以下约束：

1. **先测基线，不凭感觉改**：
   - 在 `<目标目录>` 选取 3–5 个代表性场景（至少包含 1 个正常路径 + 2 个典型故障/假成功路径）。
   - 用离线 fixture/mock 保证可复现、零副作用、不碰真实凭据或线上数据。
   - 记录当前基线的：成功率、验证通过率、决策轮数、总输出 Bytes、估算 Tokens、均值候选动作数。

2. **分析上一轮 Trace**：
   - 运行 `<cli> learn` 或检查 `trace.jsonl`，重点找出：
     a) 多次出现且只有 1 个合法动作的状态 → 评估是否可设 `safe_auto=True`（**禁止**把破坏性/不可逆操作设为自动）；
     b) 重复出现的错误码 → 是否可以前移为 preflight 探测或确定性恢复动作；
     c) 体积 > 260 bytes 的响应 → 裁剪冗余字段、空字段、长描述，优先短动作 ID；
     d) 被拒绝的 `INVALID_ACTION_FOR_STATE` → 收紧状态命名与错误提示。

3. **先补反例测试，再改实现（Propose → Test → Promote）**：
   - 把新发现的故障写进离线回归测试集。
   - 保持 `effect_delivered` 与 `goal_verified` 分离；所有外部等待必须带超时。
   - 尽量保留旧 CLI 兼容（必要时通过 `--profile` 或 companion wrapper 渐进迁移）。

4. **跑前后对比门禁**：
   - 重跑全部测试与基准对比脚本，输出 Markdown 对比表。
   - 只有当「验证通过率不降、且总 Tokens / 决策轮数 / 错误率至少一项明显改善、其余不显著退化」时才提交修改。
   - 如果出现“轮数变少但 JSON 变胖导致 Token 变多”的 v1 膨胀现象，如实报告并继续裁剪输出契约。
```
