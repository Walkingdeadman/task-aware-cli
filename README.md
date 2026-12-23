# task-aware-cli

**让程序执行可确定的步骤，让 Agent 只处理需要判断的分支。** 把重复任务封装成可恢复、可验证的命令行工具。程序保留任务状态和证据，Agent 每次只看当前事实与合法动作。核心仅需 Python 标准库，MIT 许可。

[English](README.en.md) · [给 Agent 的短提示](prompts/iterate-task-cli.md) · [Agent 工作流](skills/task-aware-cli/SKILL.md) · [按需查阅](llms.txt) · [设计方法](METHODOLOGY.md) · [端侧与 GUI](docs/EDGE_AGENTS.md)

## 先跑一个小实验

从仓库根目录运行。只用 Python 标准库，无需安装项目、下载模型或连接外部服务。

```bash
python3 -m examples.minimal.compare
```

- **已有作业 ID**。6 次只读判定全部符合预期，模拟调用从 8 次降到 6 次。附带原因的返回从 248 增至 276 字节，仅返回判定为 71 字节。按下一步需要保留字段。
- **需要自己提交**。3 个恢复用例全部通过。丢回执时，`[7, 0, 0, 0]` 表示受理后子进程退出、恢复、拒绝重发、独立核验。接收记录只有一行。

[复核过程与计量口径](docs/EVALUATION.md) · [用已有模型记录复算选择策略](docs/ROUTING.md)

如需同时复算模型选择实验，运行 `make quick`。也可单独运行 `python3 -m examples.minimal.routing`。回放使用 144 条记录选方案，另用 72 条计分，不发起新的模型请求。

[五组本地模型实验与脱敏记录](docs/BENCHMARKS.md) · `python3 -m experiments.five_arms` 从 500 次运行复算程序复用与中断恢复的收益。

[换模型继续处理工单](experiments/handoff/README.md) · [两个模型意见一致时还会错吗？](experiments/agreement/README.md)

## 选最小实现

| 任务 | 从这里开始 |
|---|---|
| L0 · 已有结果，只需检查一次 | [合并只读探测](examples/minimal/inspect_job.py)，核对产物身份。满足目标就停在这里 |
| L1 · 写入后可能丢回执 | [可恢复提交](examples/minimal/export_job.py)，写前记录意图，结果未知先对账 |
| L2 · 多阶段、分支或断点 | [部署与回滚](examples/deploy_guard/task_cli.py)，只向 Agent 提供当前事实和合法动作 |
| 一次性开放探索 | 保留 Agent 判断，只封装可重复、可验证的局部步骤 |

框架提供状态管理和动作边界。怎样判断版本正确、按钮仍有效、用户是否授权，需要接入方实现。默认文件存储适合单执行者。多个本地进程可用 [SQLite 条件写入](docs/CONTRACTS.md)保护同一任务，跨任务共享资源仍需单独协调。

推荐采用**混合架构**——**底层工具尽量无状态，上层任务按需有状态**：

```text
AI Agent → Task-Aware CLI（流程、恢复、决策） → 无状态聚合 CLI（检查、执行、验证） → 操作系统 / 应用程序
```

## 给 AI Agent 的快速入口

复制这段话给你的 Coding Agent，替换尖括号内容。也可以直接让它读本仓库的 [SKILL.md](skills/task-aware-cli/SKILL.md)。修改本仓库时先读 [AGENTS.md](AGENTS.md)。

```text
请按 https://github.com/armyja/task-aware-cli/blob/main/prompts/iterate-task-cli.md
优化 <任务或 CLI 路径>。先用离线样例对比现状与一次汇总，明确成功证据、应该停止的条件、
写入风险和恢复需求。只在确有收益时加入状态机。给我可运行的最小实现、按场景配对的回归测试
和前后数据，区分模拟结果与真实模型测量。发现框架问题时请先生成脱敏复现和 Issue 草稿。
```

提交反馈前请检查样例已去除凭证、私有路径和业务数据。[报告问题](https://github.com/armyja/task-aware-cli/issues)

## 用相同样例验收现有 CLI

同一个导出任务，有作业 ID 时用[一次汇总](examples/minimal/inspect_job.py)检查产物。需要自己提交时再用[可恢复的实现](examples/minimal/export_job.py)。下面的第二条命令在提交后让子进程强制退出，随后检查重启、拒绝重发和独立复验。

```bash
python3 -m task_aware.evaluate examples/minimal/read.json -- python3 -m examples.minimal.inspect_job
python3 -m task_aware.evaluate examples/minimal/recovery.json -- python3 -m examples.minimal.export_job
```

验收器能运行任何遵循标准输入输出 JSON 约定的可信离线命令。[接入步骤与 Node.js 示例](docs/EVALUATION.md) · [参数、预演、对账和证据时效](docs/CONTRACTS.md)

对外报告请区分流程自报成功率 `success_rate`、已验证正例占比 `verify_rate` 和包含正确拦截的判定准确率 `verification_accuracy`。同时列出误放行和重复写入。

## 按需接入

- [判断接口](docs/ROUTING.md) · 把自己的模型接到有限选项中，未达门槛的领域留给复核。
- [跨语言验收](contracts/v1/README.md) · `make ports` 检查 Python、Node.js、Go、Rust。用[失败轨迹生成回归用例](docs/REGRESSION.md)。
- [同一个任务接入 Runner 和 MCP](docs/INTEGRATIONS.md) · 命令行提交和复验，MCP 只查状态与动作。可选接入独立安装依赖。

## 更多离线实验

在仓库根目录运行，无需网络、模型或设备。安装了 Make 时可用 `make check` 运行整套 Python 离线检查。

```bash
python3 examples/deploy_guard/benchmark.py        # 分开测输出格式与自动推进
python3 examples/deploy_guard/benchmark.py --json # 机器可读的逐场景结果
python3 -m examples.player                       # 三种布局、失效观测、丢回执等 8 个场景
python3 -m examples.snapshot_budget              # 比较保留全量历史与最近 8 步
python3 -m unittest discover -s tests -v
```

### 1. 部署任务中，哪一部分省了调用

[部署示例](examples/deploy_guard/benchmark.py) 使用固定策略。5 个场景中，4 个预期上线目标版本，1 个预期恢复旧版本。计分会单独读取模拟环境，检查实际版本、配置、端口、迁移与回滚状态。

| 接口与执行方式 | 外部调用总数 | 内部自动步数 | 输出 UTF-8 字节 | 估算输出 Tokens | 结果符合预期 |
|---|---:|---:|---:|---:|---:|
| 原子命令与原始日志 | 29 | 0 | 5,642 | 1,485 | 5/5 |
| 完整输出，逐步调用 | 20 | 0 | 5,479 | 1,440 | 5/5 |
| 紧凑输出，逐步调用 | 20 | 0 | 3,002 | 790 | 5/5 |
| 完整输出，自动推进 | 8 | 12 | 2,728 | 720 | 5/5 |
| 紧凑输出，自动推进 | **8** | **12** | **1,674** | **440** | **5/5** |

后四行共用任务逻辑、动作 ID 和决策策略。自动推进把外部调用从 20 次降到 8 次。在自动推进下切换成紧凑输出，字节从 2,728 降到 1,674。持久化的作用要通过中断恢复实验验证。

原子命令与任务接口也有业务逻辑差异，例如后者默认先迁移再启动。单测另行关闭预迁移，验证退出码 0 但 HTTP 503 的路径。这里没有调用模型，只统计工具返回的文本。真实输入、图片、推理时间和成功率需要[独立评测](docs/EDGE_AGENTS.md)。分支数乘积仅描述候选规模。

需要查动作说明和额外复验时，可以运行 `python3 -m examples.deploy_guard.interactions`。五个场景都保留 16 次底层调用，将动作说明放在决策点、核验结果放在终态后，对外返回由 16 次降到 8 次，3,536 字节降到 2,607 字节。[合并响应示例](task_aware/agent.py)

### 2. 一套语义动作适配三种界面

[播放器示例](examples/player.py) 对底部播放栏、工具栏、浮窗统一暴露 `open_player` 和 `next_track`。适配器在操作前重读窗口代次和控件，操作后读取曲目。布局未知、匹配不唯一或窗口过期时不会点击。回执丢失时新建引擎读取原快照，验证曲目后结束，切歌只执行一次。点击无效时返回 `TRACK_MISMATCH`。这些结果来自模拟界面。

### 3. 长任务的快照开销

[快照实验](examples/snapshot_budget.py) 固定事实和返回内容，执行 256 次只读操作。可用 `TaskEngine(..., history_limit=8)` 仅在快照里保留最近 8 步，同时保留总步数与独立事件日志。默认保留完整历史。只有当处理器不依赖更早的历史时才开启。累计字节统计不含日志和文件系统开销。

## 试用一次带人工决策的流程

```bash
python3 -m examples.deploy_guard.task_cli create --scenario port_conflict --task-id demo
python3 -m examples.deploy_guard.task_cli actions demo --describe
python3 -m examples.deploy_guard.task_cli act demo stop_stale
python3 -m examples.deploy_guard.task_cli resume demo
python3 -m examples.deploy_guard.task_cli verify demo
python3 -m examples.deploy_guard.task_cli learn --min-errors 2 --bytes-threshold 260
```

示例只改变本地模拟状态。真实项目中，显式选择动作仍须遵守执行方的授权规则。同一 ID 和相同创建参数会返回已有任务，变更输入会收到 `TASK_ID_CONFLICT`。重跑新任务请换 ID。

```bash
python3 -m examples.deploy_guard.task_cli --no-auto create --scenario clean_deploy --task-id preview
python3 -m examples.deploy_guard.task_cli --no-auto act preview preflight
python3 -m examples.deploy_guard.task_cli --no-auto act preview deploy --dry-run
```

- `ok` 表示任务目标已达成。宿主命令的执行状态请另记为 `exec_ok`。`accepted` 表示下游已受理，目标仍需验证，不能重新提交。
- 已受理但无法继续核验时，可信适配器可[凭理由和证据显式收尾](docs/CONTRACTS.md#已受理无法继续核验)。`closed=true` 表示停止跟踪，`ok` 和 `gv` 仍为假。
- `ed` 表示动作下发已确认，`gv` 表示目标已验证。拒绝执行和预演的 `ed` 为假。看到 `pending` 时，结果未知，先核对下游，禁止直接重试。即使回执丢失，仍可凭新证据得到 `gv=true`。
- `acts` 只列当前合法动作。`actions --describe` 按需给出副作用、幂等性、成本与预演支持。破坏性操作、非幂等写入和显式门控动作不会自动推进。
- `--dry-run` 只调用独立预演或只读探测。没有预演实现的写动作返回 `DRY_RUN_UNSUPPORTED`。任务处理器负责 I/O 超时、验证依据与证据有效期。

## 继续阅读

[状态机与存储](task_aware/core.py) · [度量与改进提案](task_aware/metrics.py) · [回归测试](tests/) · [MIT](LICENSE)

### 更多参考适配器（离线可运行）

- 响应预算、脱敏与流式尾读：[examples/compact_report.py](examples/compact_report.py)
- 批处理文件与断点下载：[examples/batch_files.py](examples/batch_files.py)
- 异步作业与退避调度：[examples/async_job.py](examples/async_job.py)
- 人工等待、授权与账号隔离：[examples/approval.py](examples/approval.py)
- 发布核验与部分完成矩阵：[examples/release_checks.py](examples/release_checks.py)
- 跨领域迁移与强基线对照：[examples/transfer_suite.py](examples/transfer_suite.py)
