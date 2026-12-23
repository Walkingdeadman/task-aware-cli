# task-aware-cli

**让 Agent 在任务中断后知道下一步能做什么。** 程序保存进度、核对结果，Agent 只处理需要判断的分支。底层工具尽量无状态，需要恢复时再保存任务状态。

[English](README.en.md) · Python 标准库 · [MIT](LICENSE)

| 你的任务 | 最小做法 |
|---|---|
| L0 · 已有作业 ID | [合并只读检查](examples/minimal/inspect_job.py)，核对产物后结束 |
| L1 · 提交后可能丢回执 | [写前保存意图](examples/minimal/export_job.py)，重启后先对账 |
| L2 · 有多个分支或需要回滚 | [限制下一步动作](examples/deploy_guard/task_cli.py)，在分支处交给 Agent |

在仓库根目录运行一条命令，无需安装依赖或连接模型。

```bash
python3 -m examples.minimal.compare
```

应看到 6 次只读判定和 3 个恢复用例通过。`[7, 0, 0, 0]` 表示导出文件后进程退出，随后恢复、拦下重发、读回验证。接收记录只有一条。[用自己的文件复现](docs/REGRESSION.md)

## 丢了回执，能再发吗？

| 返回字段 | 怎么处理 |
|---|---|
| `acts` | 只从当前允许的动作中选择。空列表也可能在等对账 |
| `ed` | 动作是否已确认送达。`false` 时仍可能已经写入 |
| `pending` | 写入结果未知。先按 `pin` 查下游，禁止盲目重发 |
| `accepted` | 已确认受理，继续核验，不能重复提交 |
| `gv` / `ok` | 目标已验证 / 任务成功。丢回执后可能出现 `ed=false, gv=true` |
| `closed` | 已受理但无法核验，显式停止跟踪。不能算成功或重发 |

接入方负责授权、证据时效和下游防重。只有可信证据明确证明从未受理，才可解除未决写入锁并重新评估。默认文件存储适合单执行者。[对账与存储契约](docs/CONTRACTS.md)

## 交给你的 Agent

```text
请按 https://github.com/armyja/task-aware-cli 的方法优化 <任务或 CLI 路径>。
先定义成功证据和停止条件，与一次只读汇总对照。只有需要恢复时才加入状态。
用相同任务检查误放行、重复写入和中断恢复，再比较调用数和字节。
交付最小实现和回归测试。框架问题请整理成脱敏复现与 Issue 草稿。
```

`learn` 只提出候选改进。失败轨迹可以选出已审核的回归用例。放宽写入权限或自动执行范围前，须单独审查并通过验收。

- [接入现有 CLI](docs/EVALUATION.md) · [给 Agent 的工作流](skills/task-aware-cli/SKILL.md) · [报告问题](https://github.com/armyja/task-aware-cli/issues)
- [设计方法](METHODOLOGY.md) · [可选适配器](docs/INTEGRATIONS.md) · [实验与复算](docs/BENCHMARKS.md)
