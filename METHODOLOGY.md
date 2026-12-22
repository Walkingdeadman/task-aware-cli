# 方法论：如何让 AI 打磨出越用越省 Token 的 Task-Aware CLI

> 本文总结的是一套**通用、可复现、不绑定特定业务或模型**的工程闭环：把反复执行、容易出错、上下文膨胀的 Agent 任务，逐步沉淀为**有状态、可验证、能自演化的 Task-Aware CLI**。

---

## 一、直接做紧凑契约，跳过冗长 JSON 版

实践中一个高频反模式是：**先写一版字段齐全、带长说明的冗长 JSON Task-Aware CLI（常被称为 v1）**。实测下来，这种过渡版虽然减少了决策轮数，但因为每步都重复输出 `task_id` / `goal` / `attempts` / 长动作描述，**总字节数反而可能比纯文本无状态 CLI 膨胀 19%–54%**。

因此本仓库推荐**直接跳过冗长 JSON 版**，一步到位采用紧凑契约：

| 对比维度 | 传统无状态 CLI | Task-Aware CLI（推荐紧凑契约） |
|---|---|---|
| 谁掌握状态与流程 | Agent（大模型） | CLI 持久化外部状态，Agent 只在分叉点决策 |
| 响应格式 | 大段原始日志/表格 | 紧凑 JSON（`id` / `st` / `ok` / `acts` / `ed` / `gv`） |
| 动作表示 | 每轮暴露全部十几个命令 | 仅返回当前状态合法的 1–4 个短动作 ID |
| 成功判定 | 易把退出码 `0` 误判为成功 | **始终保留 `ed` 与 `gv` 两个不变量** |
| 自动推进 | 无 | 仅对只读探测或幂等低风险单分支开启 `auto_advance` |

> **关键不变量**：即使开了紧凑模式，也**不能省略 `ed`（`effect_delivered`）和 `gv`（`goal_verified`）**！调用方必须能区分「动作未下发（歧义/前置校验拒收/dry-run）」与「动作已下发但后置校验未通过（退出码 0 但 503/超时）」。

---

## 二、8 个标准原语

| 接口 | 作用 | 是否消耗 LLM 决策 |
|---|---|---|
| `task create` | 按目标创建任务并落盘，返回 `id` 与初始状态 | 1 次（启用 `auto_advance` 后常直接到达首个真实决策点或完成） |
| `task status` | 查询当前精简状态与已探测事实 | 按需 |
| `task actions` | 只返回**当前状态合法**的候选短动作 ID | 按需 |
| `task act <id> <action>` | 执行状态转换 + **自动后置探测** + 返回 `ed`/`gv` 与下一合法动作 | 仅分叉点 |
| `task verify` | 独立校验最终目标是否真的达成（防“假成功”） | 按需 |
| `task resume` | 从磁盘快照恢复中断任务，**无需重读聊天历史** | 恢复时 |
| `task discover` | 探索未知环境状态并写入 `facts` | 仅异常时 |
| `task learn` | 读取 `trace.jsonl`，产出**优化提案**（不直接改代码） | 迭代阶段 |

---

## 三、越用越稳、越省 Token 的飞轮：Propose → Test → Promote

不要让 AI 在生产运行时“边跑边改工具脚本”——一次误判就会污染状态机。正确做法是拆成 **运行时（快、稳、短上下文）** 与 **演进时（有测试、可回滚、有预算门禁）**：

```text
运行任务
   │  记录精简事件到 trace.jsonl（含 UTF-8 bytes / side_effect / ed / gv / err）
   ▼
task learn 分析 Trace（可配 min_error_count 与 bytes_threshold）
   │  自动识别 4 类信号：
   │  ① 单分支高频状态  → 仅 read 推荐 auto_advance；write 需复核；destructive 强制人工
   │  ② 重复错误码      → 达到 min_error_count 才提议前置探测/恢复分支
   │  ③ 响应体偏大      → 高于可调 UTF-8 bytes 阈值时提示裁剪
   │  ④ 非法动作拒绝    → 强化状态契约与统一 err 字段提示
   ▼
Propose → Test & Gate（回归测试 + Token 预算门禁）
   │  1) 所有历史场景 verify_rate 不得退化（compare_stages 显式标记 verify_rate_regression）
   │  2) dry_run 永远不能置 gv=true；destructive 永远不能自动执行
   │  3) tokens / UTF-8 bytes / turns 不得比上一版显著退化
   ▼
Promote（合入下一版）
```

---

## 四、GUI / 有副作用自动化场景的四项硬边界

1. **`dry-run` vs `execute` 边界**：`dry_run=True` 时，框架在 `TransitionResult` **和** `TaskEngine.act()` 双层强制 `ed=False`、`gv=False`、`failed=False`，**即使 handler 忘了透传 `dry_run=True` 也生效**；同时**不推进** `task.state`、**不修改** `facts`、**不递增** `attempts`，只记录 `op="dry_run"` trace 事件。
2. **只读 vs 幂等写入 vs 非幂等写入 / 破坏性 `safe_auto` 边界**：每个 `ActionSpec` 必须声明 `side_effect`（`read` / `write` / `destructive`）与 `idempotent`（默认 `False`；`read` 自动视为 `True`）。
   - `read`（只读探测）：无视觉/成本门时适合 `safe_auto=True`；**注意 `read` 只代表无外部副作用，不等于零成本**——视觉截图/关键帧读取应标注 `cost_class="vision"` 或 `requires_explicit_gate=True`，引擎与 `task learn` 会将其保持在显式决策门后（`review_decision_gate`）；
   - `write` + `idempotent=True`（幂等低风险写入）：经测试确认安全后再开启；
   - `write` + `idempotent=False`（如 GUI 点击“提交/发送”）及 `destructive`（删文件、停进程、**无通用安全回滚原语的 `rollback`**）：**引擎层硬拦截，绝不自动执行**；`_run_auto_chain()` 遇到 `dry_run`、`error_code`、`failed` 或同态自环（`new_state == prev`）立即停止。
3. **超时责任归属**：`TaskEngine` 本身不内置线程/信号级强杀超时，**所有外部阻塞 I/O（网络、子进程、UI 探测、锁等待）必须由 handler 或外层调用方强制加超时**，并将超时映射为显式 `error_code`（必要时置 `failed=True`）交回状态机。
4. **视觉/多模态 Token 边界、证据新鲜度与可调字节阈值**：
   - **短期观测 vs 长期事实**：跨窗口/跨帧的瞬时视觉观测应使用 `discover(task_id, replace_obs=True)` 写入 `task.obs`（整体替换，避免旧窗口的按钮/价格残留到新窗口），并附窗口代次/帧序号/质量；`task.facts` 仅存耐久配置事实。换窗、遮挡、过期或迟到帧时，禁止凭旧观测开放写动作。
   - **指标边界**：本仓库的 `utf8_bytes` / `approx_tokens` **仅覆盖 JSON 控制面与文本元数据**；多模态截图/视觉用量请另行统计（图片数、裁剪像素量、真实视觉 Token）。
   - `bytes_threshold`（默认 `260` UTF-8 bytes）只是**可调参考值**，而非硬上限。
- **单执行者边界、合法负例与回归配对**：最小框架假定单执行者（多调用方请在 Store 适配层加 CAS/版本锁与认领）。高频自动化中「安全停止且 `gv=False`」属合法负例，请用 `expected_negatives` + `correctly_blocked` 计算 `verification_accuracy`，不要为了刷 100% 把合法失败伪装成 `gv=True`。基准回归门禁同时检查**精确交叉相乘的 `verify_rate_regression` / `accuracy_regression`**（避免四舍五入吞掉 `5000→4999` 类小幅回退）以及按稳定 fixture ID 配对的 `lost / gained / missing`。
- **长程 `facts` 视图投影**：持久 `task.facts` 与响应视图应分离；长程任务可注入 `fact_projector(task) -> dict`，让磁盘快照完整可恢复、模型每轮响应保持有界（`trace.jsonl` 记录 `facts_bytes`）。
- **`await-human` 显式人工等待状态**：遇到扫码登录、人工授权/确认或二次验证等必须由人类介入的步骤时，应进入显式 `await-human` 状态（记录等待原因与允许的恢复探测动作），**不得**在自动链里空转重试或误标 `failed` / `done`；人工完成后再通过只读 `discover` / `verify` 确认状态已变化。
- **跨任务共享资源时间戳与新鲜度**：多个任务共享同一登录态、凭据文件、设备或锁时，观测证据应附 `observed_at` 与版本/哈希，并在 `resume` 或跨任务交接时按统一时间线校验是否被其他任务改写或过期，避免沿用旧快照做出误判。

---

## 五、度量口径注意事项

- **统一使用 UTF-8 字节**：不要混用 `len(str)` 与 `len(s.encode("utf-8"))`。中文文本下字符数最多会低估 UTF-8 字节数 **3 倍**。
- **读取与验证调用也要埋点**：`status`、`actions`、`verify`、`discover`、`resume` 都应记录 `bytes`，避免轮询/诊断膨胀变成盲区。
- **路径空间用实测乘积（中位/均值），不用固定指数**：不同方案每任务决策轮数（`avg_turns`）差异极大，强行套同一个固定深度指数会夸大倍数；而极端长路径（如 `12^7`）又会拉高算术均值，因此请同时汇报 `avg_turns`、`avg_candidates_per_turn` 以及每任务实测分支乘积的**中位数与均值**。
- **终态失败与观察字段完整度**：终态失败请显式设 `TransitionResult(failed=True)`（`task.failed=True`、紧凑模式带 `fail:true`）；`status()`/`resume()` 保留最近一步 `ed`/`gv`/`err`/`dry`，`verify()` 保留 `ed` 与最新 `gv`。

---

## 六、哪些任务最值得改成 Task-Aware CLI？

- **最值得**：多步带状态的运维/发布/健康检查；GUI/移动端自动化（点击→验证→回退）；带鉴权/格式回退/断点续传的下载或构建流水线；需要高频巡检并跨轮恢复的工作流。
- **次值得**：工具数量庞大（几十个 API）但当前状态只允许其中 2–5 个操作的服务。
- **不用状态机（强基线边界）**：**一次性、固定的只读核验优先写单次汇总脚本**（往往比有状态 CLI 更省字节）；真正需要**跨进程恢复、写前防重放、`dry_run` 隔离、证据失效与独立 `verify`** 时再上 Task-Aware 状态机。
- **不值得**：一次性的纯文本问答、只需单条命令且几乎不出错的查询。

---

## 七、延伸：端侧小模型与真实评测

关于端侧小模型（`0.27–1B` / `1–3B` / `4–8B`）职责分层、三层按需感知（UI 树 → OCR → 局部截图多模态）、长程门禁对照及**真实模型三组对照实验协议**，详见 [docs/EDGE_AGENTS.md](docs/EDGE_AGENTS.md)。
