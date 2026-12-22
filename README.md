# task-aware-cli

> **不要单纯给 Agent 提供越来越多的工具，而是让工具本身理解越来越多的任务。**

一个极简、零第三方依赖（纯 Python 标准库）的 **Task-Aware CLI（任务感知型 CLI）** 参考框架、可运行示例与持续迭代方法论。

> English documentation: [README.en.md](README.en.md)

---

## 核心设计

本框架默认采用**紧凑状态契约**（短键名 + 短动作 ID），只把当前决策所需的状态返回给模型，同时守住三条关键不变量：

1. **始终保留 `ed` 与 `gv`**：即使在 `compact_output=True` 下仍返回 `ed`（`effect_delivered`）和 `gv`（`goal_verified`），错误键名统一为 `err`（非紧凑模式统一为 `error_code`）。
2. **`dry-run` 禁置验证通过**：`TransitionResult(dry_run=True)` 强制 `goal_verified=False`，任务不会被误标完成。
3. **按 `side_effect` 保护 `auto_advance`**：动作显式区分 `read` / `write` / `destructive`；破坏性操作（如停进程、无通用安全回滚原语的 `rollback`）**引擎层硬拦截，绝不自动执行**。

---

## 快速体验：Before / After 实测对比

仓库内置通用、零网络依赖示例 [`examples/deploy_guard/`](examples/deploy_guard/)（5 个确定性场景：正常发布、端口冲突、**退出码 0 但 `/health` 503 假启动**、配置漂移、坏版本回滚验证）：

```bash
python3 examples/deploy_guard/benchmark.py
```

| 阶段 | 成功率 | 验证率 | 决策轮数 (均值) | 自动步数 | UTF-8 Bytes | 估算 Tokens | 均值候选 | 路径空间 (中位/均值) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 传统无状态 CLI | 100% | 100% | 29 (5.8) | 0 | 5,642 | 1,485 | 12.00 | 2,985,984 / 14,983,834 |
| Task-Aware CLI（紧凑契约 + `ed`/`gv`） | 100% | 100% | **8 (1.6)** | **12** | **1,674** | **440** | **1.33** | **1.00 / 1.20** |

**相比传统无状态 CLI：**
- 输出 Tokens 降低 **70.4%**（`1,485 → 440`），UTF-8 Bytes 降低 **70.3%**（`5,642 → 1,674`）
- 决策轮数降低 **72.4%**（`29 → 8`），12 个只读/幂等单分支步骤自动推进（遇 `error_code` / `dry_run` / `failed` / 同态自环立即停下）
- **`stop_stale` 与 `rollback` 均标记为 `destructive` 并保持显式人工/AI 决策**
- `verify_rate_regression: False`（`delta = 0.0`），`false_positive_regression: False`（`delta = 0`）

> 注：以上 Token/Bytes 统计**仅覆盖 JSON/文本控制面**（UTF-8 口径），不含多模态截图/视觉 Token。`路径空间` 展示各场景实际执行路径分支乘积（`Π branch_count_i`）的中位数与均值，避免固定深度或极端长路径拉偏。

---

## 直接跑一下示例 CLI

```bash
# 1. 创建任务（只读 preflight 自动执行，端口冲突停在人工决策点并保留 ed/gv）
python3 -m examples.deploy_guard.task_cli create --scenario port_conflict

# 2. 破坏性操作必须显式选择（只暴露合法短动作 ID：stop_stale / abort）
python3 -m examples.deploy_guard.task_cli act <TASK_ID> stop_stale

# 3. dry-run 验证（硬保证 gv=false、ok=false）
python3 -m examples.deploy_guard.task_cli --no-auto create --scenario clean_deploy
python3 -m examples.deploy_guard.task_cli --no-auto act <TASK_ID> preflight
python3 -m examples.deploy_guard.task_cli --no-auto act <TASK_ID> deploy --dry-run

# 4. 断点恢复 & Trace 分析（参数可调）
python3 -m examples.deploy_guard.task_cli resume <TASK_ID>
python3 -m examples.deploy_guard.task_cli learn --min-errors 2 --bytes-threshold 260
```

运行全部单元测试与回归门禁（25 项）：

```bash
python3 -m unittest discover -s tests -v
```

---

## 给 AI Agent 的快速入口

直接复制下面这段话发给你的 Coding Agent（如 Claude Code、Codex、Antigravity 等），即可按本仓库的方法论评估并优化你自己的命令行或自动化任务：

```text
请先阅读 https://github.com/armyja/task-aware-cli 的 README.md、METHODOLOGY.md 和 prompts/iterate-task-cli.md（若涉及端侧/GUI/多模态，一并参考 docs/EDGE_AGENTS.md），然后评估并优化我当前项目中的 <目标任务或 CLI 路径>：

1. 先用离线/无副作用的 fixture 记录基线（UTF-8 bytes、估算 Tokens、决策轮数、verify_rate / verification_accuracy，以及是否包含合法负例）。
2. 如果确实适合状态化，直接设计紧凑状态契约（短键名 + 短动作 ID），始终保留 ed 与 gv，做好 dry_run 隔离、write 前持久化 pending_action、side_effect / 幂等 / 视觉成本分级与独立 verify，并用回归测试验证收益；如果只是一次性只读查询，直接如实建议单次汇总脚本。
3. 完成后输出前后对比表。
4. 如果在试用过程中发现 task-aware-cli 框架本身有缺陷或方法论有缺口，请先做最小离线复现并剔除所有私有路径、账号、凭据与业务敏感信息，再到 https://github.com/armyja/task-aware-cli/issues 提交 Issue。
```

---

## 仓库结构

```text
task-aware-cli/
├── task_aware/
│   ├── core.py             # 状态机引擎、ed/gv 不变量、dry_run/side_effect 守卫、UTF-8 trace
│   └── metrics.py          # UTF-8 统计、可配 learn 分析器、实测路径空间与回归检测
├── examples/deploy_guard/
│   ├── scenarios.py        # 5 个可复现离线故障场景（含假启动与回滚）
│   ├── stateless_cli.py    # 基线：12 个传统原子命令
│   ├── task_cli.py         # 紧凑契约 Task-Aware CLI
│   └── benchmark.py        # 一键前后对比脚本
├── tests/
│   └── test_example.py     # 25 项单测与回归门禁
├── docs/
│   └── EDGE_AGENTS.md      # 端侧小模型分层、三层按需感知与真实对照实验协议
├── prompts/
│   └── iterate-task-cli.md # 可直接复制给 AI Agent 的迭代 SOP 提示词
├── METHODOLOGY.md          # 方法论、GUI/副作用边界、度量口径与实战指南
├── README.md               # 中文文档（默认）
└── README.en.md            # English README
```

---

## 延伸阅读

- [METHODOLOGY.md](METHODOLOGY.md) — 方法论、GUI/副作用硬边界与度量口径
- [docs/EDGE_AGENTS.md](docs/EDGE_AGENTS.md) — 端侧小模型分层职责、三层按需感知、双层状态机跨版本适配、长程门禁与真实模型对照实验协议
- [prompts/iterate-task-cli.md](prompts/iterate-task-cli.md) — 可直接复制给 AI Agent 的迭代 SOP 提示词

## License

[MIT](LICENSE)
