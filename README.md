# task-aware-cli

**让 Agent 少读日志，中断后能接着做。** 程序核对结果，Agent 处理分支。底层工具尽量无状态。

[English](README.en.md) · Python 标准库 · [MIT](LICENSE)

## 复制给 Agent，无需安装

```text
按 https://github.com/armyja/task-aware-cli 优化 <任务>。
保留原命令和权限，合并重复读取，只回决策所需。
验证成功、假成功、应停三类样例，比较调用和字节（含追查）。
能省才留，补测试和一行用法（触发、命令、停止条件）。
需恢复才存状态，写入结果未知先对账。
```

## 按需接入

| 你的任务 | 最小做法 |
|---|---|
| L0 · 已有作业 ID | [合并只读检查](examples/minimal/inspect_job.py)，核对产物后结束 |
| L1 · 提交后可能丢回执 | 复制[单文件模板](examples/adapter_template.py)，[用一条命令验收](docs/EVALUATION.md#adapter) |
| L2 · 有多个分支或需要回滚 | [限制下一步动作](examples/deploy_guard/task_cli.py)，在分支处交给 Agent |

```bash
python3 -m examples.minimal.compare
```

6 次离线判定，调用 8 → 6 次，回复 248 → 276 字节。只需通过或停止时，[仅返回判定](docs/EVALUATION.md)共 71 字节。

3 个恢复用例中，`[7, 0, 0, 0]` 表示写后退出、恢复、拒绝重发、核验成功。只受理一次。[用自己的文件复现](docs/REGRESSION.md)

核心回归用 `make check`，离线实验用 [`make bench`](docs/BENCHMARKS.md)。`make check-all` 跑完整 Python 验收。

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

`learn` 只提建议。扩展写入权限或自动执行范围须另行审查与验收。

- [接入现有 CLI](docs/EVALUATION.md) · [给 Agent 的工作流](skills/task-aware-cli/SKILL.md) · [报告问题](https://github.com/armyja/task-aware-cli/issues)
- [设计方法](METHODOLOGY.md) · [可选适配器](docs/INTEGRATIONS.md) · [实验与复算](docs/BENCHMARKS.md)
