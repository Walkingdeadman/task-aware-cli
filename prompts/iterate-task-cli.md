# 给 AI 的 Task-Aware CLI 迭代 SOP 模板

将下面这段提示词直接发给你的 Coding Agent，即可围绕任意目标 CLI 启动一轮可度量的优化：

---

```markdown
请围绕 `<目标 CLI 路径>` 执行一轮 Task-Aware CLI 迭代优化。遵守以下约束：

1. **设计紧凑状态契约**：
   - 使用短键名与短动作 ID，避免每步重复输出长字段与操作说明；必要时用 `fact_projector` 投影当前决策所需的最小事实。
   - 紧凑响应仍必须保留 `ed`（`effect_delivered`）与 `gv`（`goal_verified`），统一错误键名（紧凑模式用 `err`，非紧凑模式用 `error_code`）。
   - `dry-run` 跳过真实后置校验时，严禁置 `gv=true` 或标记任务完成。

2. **先测基线，统一口径**：
   - 在 `<目标目录>` 选取 3–6 个代表性场景（至少含正常路径 + 假成功路径 + 副作用/失败路径）。
   - 使用离线 fixture/mock 保证可复现、零副作用、不碰真实凭据或线上数据。
   - **统一用 UTF-8 bytes**（不要用 `len(str)`），同时汇报 `verify_rate`、`avg_turns`、`avg_candidates_per_turn` 与实测路径分支乘积；若含截图/视觉输入，明确标注 JSON 统计仅覆盖控制面 Token。

3. **严格区分 `side_effect` 再开 `auto_advance`**：
   - 为每个动作标注 `read` / `write` / `destructive`。
   - 只有 `read`（只读探测）或已验证幂等低风险的 `write` 才可设 `safe_auto=True`。
   - 破坏性操作及缺少通用安全回滚原语的 `rollback` 必须保持手动显式决策。

4. **分析 Trace → 先补反例 → 过门禁再合入（Propose → Test → Promote）**：
   - 运行 `<cli> learn --min-errors 2 --bytes-threshold 260`（阈值按诊断 `facts` 复杂度调整，非硬上限）。
   - 把新发现的故障固化为离线回归测试；所有外部阻塞等待必须带超时。
   - 只有当 `verify_rate_regression == False` 且 Tokens / 轮数明显改善时才提交修改。
```
