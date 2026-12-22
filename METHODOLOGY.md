# 方法论：如何让 AI 打磨出越用越省 Token 的 Task-Aware CLI

> 本文总结的是一套**通用、可复现、不绑定特定业务或模型**的工程闭环：把反复执行、容易出错、上下文膨胀的 Agent 任务，逐步沉淀为**有状态、可验证、能自演化的 Task-Aware CLI**。

---

## 一、紧凑状态契约设计

先定义验收证据和停止条件。将稳定的步骤写进程序，让模型面对当前决策。日常响应使用短键名与短动作 ID，必要时通过 `fact_projector` 投影当前事实。首次接入或遇到陌生动作时，用 `engine.actions(task_id, describe=True)` 查询动作含义、副作用、成本、幂等性和预演能力。

| 对比维度 | 传统无状态 CLI | Task-Aware CLI（推荐紧凑契约） |
|---|---|---|
| 谁掌握状态与流程 | Agent（大模型） | CLI 持久化外部状态，Agent 只在分叉点决策 |
| 响应格式 | 大段原始日志/表格 | 紧凑 JSON（`id` / `st` / `ok` / `acts` / `ed` / `gv`） |
| 动作表示 | 每轮暴露全部十几个命令 | 仅返回当前状态合法的 1–4 个短动作 ID |
| 成功判定 | 易把退出码 `0` 误判为成功 | **始终保留 `ed` 与 `gv` 两个不变量** |
| 自动推进 | 无 | 仅对只读探测或幂等低风险单分支开启 `auto_advance` |

> `ed` 表示已确认下发，`gv` 表示已验证目标。初始值均为假。`act` 的 `ed` 对应该次显式请求，状态查询展示最近一步的记录。若存在 `pending`，即使 `ed=false` 也不能假定没有执行，必须先核对外部状态。收到拒绝的终态重试可以同时出现 `ed=false`、`gv=true`。

---

## 二、8 个标准原语

| 接口 | 作用 | 是否消耗 LLM 决策 |
|---|---|---|
| `task create` | 按目标创建任务。同 ID 和原始输入返回已有任务，变更输入返回 `TASK_ID_CONFLICT` | 1 次（自动推进后常直接到达首个决策点或完成） |
| `task status` | 查询当前精简状态与已探测事实 | 按需 |
| `task actions` | 默认只返回当前合法动作 ID，可按需查询详细信息 | 按需 |
| `task act <id> <action>` | 处理器执行转换，可自行探测或转入只读验证步骤，返回 `ed`/`gv` 与下一合法动作 | 分叉点和显式决策 |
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
- **长程任务拆开控制三项开销**。用 `fact_projector(task) -> dict` 控制输出事实，用 `history_limit=N` 控制快照内的最近 N 步，另行管理追加日志的保留周期。N 必须为正整数，默认保留全部步骤。限制历史后 `attempts` 仍为累计值，独立日志继续记事件，但不包含全部快照内容。需要的游标、业务证据和恢复依据应存入事实或外部存储。[可运行对照](examples/snapshot_budget.py)
- **写入与证据失败**。自动和显式写入都先保存 `pending_action`。处理器遇到不确定结果时显式返回 `TransitionResult(outcome_unknown=True)`，框架保留待确认标识，禁止凭错误码字符串猜测。成功验证才解锁并结束；若权威下游明确证实从未受理，可调用 `reconcile_pending(task_id, intent_id, not_accepted=True, evidence=...)` 受控解锁。异步/队列命令可传入 `act(..., expected_state=..., expected_attempts=...)` 拒绝陈旧重投。若下游不能证明结果，先人工核对，不能清标识后盲重试。验证器异常、返回类型错误或矛盾结果会使旧成功失效或拒绝转换；终态 `failed` 且无待确认写入的任务不会被 `verify()` 复活。`discover(replace_obs=True)` 探测异常会清空上次观测。适配器必须在动作前核对当前窗口和目标。
- **参数契约**。安全开关和验证结果使用布尔值。字符串 `"false"` 不能充当布尔值。动作成本只支持 `control`、`vision`、`external`，昂贵的外部操作应设置 `requires_explicit_gate=True`。相同 ID 复用时按原始目标与场景输入校验，旧版缺少输入摘要的快照只能核对目标。
- **`await-human` 显式人工等待状态**：遇到扫码登录、人工授权/确认或二次验证等必须由人类介入的步骤时，应进入显式 `await-human` 状态（记录等待原因与允许的恢复探测动作），**不得**在自动链里空转重试或误标 `failed` / `done`；人工完成后再通过只读 `discover` / `verify` 确认状态已变化。
- **跨任务共享资源时间戳与新鲜度**：多个任务共享同一登录态、凭据文件、设备或锁时，观测证据应附 `observed_at` 与版本/哈希，并在 `resume` 或跨任务交接时按统一时间线校验是否被其他任务改写或过期，避免沿用旧快照做出误判。

---

## 五、度量口径注意事项

- **按用例比对**。在 `RunReport.fixture_results` 传入稳定 ID 到“结果是否符合预期”的布尔映射。合法停止且没有产生副作用可以为真。比较前后的 `fixture_comparison`，检查 `lost`、`gained`、`missing`、`added`。已启用配对时，旧用例丢失、退化或数据不完整会设置 `fixture_regression`。未提供配对数据时 `enabled=false`，不能宣称逐例通过。
- **控制变量**。先比较原子命令和一次汇总。需要持久化时，再固定处理器与决策策略分别开关紧凑输出和自动推进。用[部署基准](examples/deploy_guard/benchmark.py)检验脚本调用数和输出载荷，用[播放器](examples/player.py)检验结果未知时能否避免重复动作。后者的识别与复查逻辑来自适配器。评估长期收益时，把接入、维护、异常处理和人工干预一起计入每次正确完成的成本。
- **统一使用 UTF-8 字节**：不要混用 `len(str)` 与 `len(s.encode("utf-8"))`。中文文本下字符数最多会低估 UTF-8 字节数 **3 倍**。
- **读取与验证调用也要埋点**：`status`、`actions`、`verify`、`discover`、`resume` 都应记录 `bytes`，避免轮询/诊断膨胀变成盲区。
- **路径空间用实测乘积（中位/均值），不用固定指数**：不同方案每任务决策轮数（`avg_turns`）差异极大，强行套同一个固定深度指数会夸大倍数；而极端长路径（如 `12^7`）又会拉高算术均值，因此请同时汇报 `avg_turns`、`avg_candidates_per_turn` 以及每任务实测分支乘积的**中位数与均值**。
- **终态失败与观察字段完整度**：终态失败请显式设 `TransitionResult(failed=True)`（`task.failed=True`、紧凑模式带 `fail:true`）；`status()`/`resume()` 保留最近一步 `ed`/`gv`/`err`/`dry`，`verify()` 保留 `ed` 与最新 `gv`。

---

## 六、混合架构原则：底层无状态聚合，上层按需有状态

不要把所有工具都过度封装成状态机。更稳、更省 Token 的分层是：

```text
AI Agent
   │
Task-Aware CLI      负责流程、恢复、决策（按需有状态）
   │
无状态聚合 CLI       负责检查、执行、验证（尽量无状态）
   │
操作系统 / 应用程序
```

**底层工具尽量无状态，上层任务按需有状态。** 这样既能用无状态聚合压低日常调用与输出 Token，又能在需要跨轮恢复、写前防重放和独立验收时获得 Task-Aware 的执行可靠性。

### 哪些任务最值得引入 Task-Aware 层？

- **最值得**：多步带状态的运维/发布/健康检查；GUI/移动端自动化（点击→验证→回退）；带鉴权/格式回退/断点续传的下载或构建流水线；需要高频巡检并跨轮恢复的工作流。
- **次值得**：工具数量庞大（几十个 API）但当前状态只允许其中 2–5 个操作的服务。
- **只做到无状态聚合即可**：**一次性、固定的只读核验优先写单次汇总脚本**（通常比有状态 CLI 更省字节）；真正需要**跨进程恢复、写前防重放、`dry_run` 隔离、证据失效与独立 `verify`** 时再叠加上层 Task-Aware 状态机。
- **不值得**：一次性的纯文本问答、只需单条命令且几乎不出错的查询。

---

## 七、延伸：端侧小模型与真实评测

关于端侧小模型（`0.27–1B` / `1–3B` / `4–8B`）职责分层、三层按需感知（UI 树 → OCR → 局部截图多模态）、**双层状态机（通用任务层 × 版本适配层）**、长程门禁对照及**真实模型三组对照实验协议**，详见 [docs/EDGE_AGENTS.md](docs/EDGE_AGENTS.md)。
