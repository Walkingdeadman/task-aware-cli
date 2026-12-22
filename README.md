# task-aware-cli

> **不要单纯给 Agent 提供越来越多的工具，而是让工具本身理解越来越多的任务。**

一个极简、零第三方依赖（纯 Python 标准库）的 **Task-Aware CLI（任务感知型 CLI）** 参考框架、可运行示例与持续迭代方法论。

用来解决传统 Agent 调用无状态 CLI 时的四大痛点：
1. **工具空间爆炸**：每轮都把十几个原子命令塞进上下文，小模型容易选错。
2. **输出冗余膨胀**：动辄吐出大段原始日志，多轮累积后 Prefill 延迟与 Token 成本飙升。
3. **“假成功”误判**：进程退出码为 0 / 操作已下发，但目标状态并未真正达成。
4. **重复踩坑不沉淀**：踩过的故障经验只躺在聊天记录或长篇 `AGENTS.md` 里，没有变成可验证的程序规则。

> English documentation: [README.en.md](README.en.md)

---

## 快速体验：3 阶段实测对比

仓库内置了一个通用、零网络依赖的示例 [`examples/deploy_guard/`](examples/deploy_guard/)（模拟服务发布、端口冲突、**退出码 0 但 `/health` 503 的假启动**、配置漂移、坏版本回滚验证共 5 个场景）：

```bash
python3 examples/deploy_guard/benchmark.py
```

实测输出（真实运行结果，非估算宣传）：

| 阶段 | 成功率 | 验证通过率 | 总决策轮数 | 自动推进步数 | 总输出 Bytes | 估算 Tokens | 均值候选动作 | 理论搜索空间 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| v0 传统无状态 CLI | 100% | 100% | 29 | 0 | 5,642 | 1,485 | 12.00 | 20,736 |
| v1 Task-Aware（初版） | 100% | 100% | 21 | 0 | **6,724** | **1,769** | 1.12 | 2 |
| v2 Task-Aware（learn 优化） | 100% | 100% | **6** | **14** | **1,103** | **290** | 2.00 | 16 |

**v2 相比 v0 基线的实测提升：**
- 输出 Tokens 降低 **80.5%**（`1,485 → 290`）
- 决策轮数降低 **79.3%**（`29 → 6`）
- 14 个确定性单分支步骤自动推进（`auto_advance`），不浪费模型调用
- 理论动作搜索空间缩小 **1,296×**（`20,736 → 16`）

> 💡 **特别留意 v1 的诚实发现**：初版 Task-Aware CLI 虽然轮数从 `29` 降到 `21`，但因为 JSON 字段与动作描述过于冗长，总输出反而从 `5,642` 字节膨胀到了 `6,724` 字节（**+19.2%**）！正是通过 `task learn` 自动分析 `trace.jsonl` 后，我们裁剪了冗余字段、开启短动作 ID 并把确定性单分支改为 `safe_auto`，才在 v2 真正把 Token 压掉了 80.5%。

---

## 直接跑一下示例 CLI

```bash
# 1. 创建任务（v2 会自动完成 preflight，并在正常场景直接完成发布与健康校验）
python3 -m examples.deploy_guard.task_cli --profile v2 create --scenario port_conflict

# 2. 端口冲突是非平凡分支（不自动杀进程），只返回 2 个合法动作：stop_stale / abort
python3 -m examples.deploy_guard.task_cli --profile v2 act <TASK_ID> stop_stale

# 3. 断点恢复（无需重读历史对话）
python3 -m examples.deploy_guard.task_cli --profile v2 resume <TASK_ID>

# 4. 分析历史 Trace，生成下一步优化提案
python3 -m examples.deploy_guard.task_cli --profile v2 learn
```

运行全部单元测试与 Token 预算门禁：

```bash
python3 -m unittest discover -s tests -v
```

---

## 仓库结构

```text
task-aware-cli/
├── task_aware/
│   ├── core.py             # 极简状态机引擎、原子持久化、8 个标准原语、auto_advance
│   └── metrics.py          # Token/字节估算、trace 分析（learn）、多阶段对比报告
├── examples/deploy_guard/
│   ├── scenarios.py        # 5 个可复现离线故障场景（含假启动与回滚）
│   ├── stateless_cli.py    # v0 基线：12 个传统原子命令
│   ├── task_cli.py         # v1 / v2 Task-Aware CLI（通过 --profile 切换对比）
│   └── benchmark.py        # 一键跑完 v0 → v1 → v2 对比与 learn 提案
├── tests/
│   └── test_example.py     # 状态转换、假成功拦截、resume、learn 与回归门禁测试
├── prompts/
│   └── iterate-task-cli.md # 可直接复制给 AI Agent 的迭代 SOP 提示词
├── METHODOLOGY.md          # 完整方法论：飞轮、反模式、7 条实战铁律
├── README.md               # 中文文档（默认）
└── README.en.md            # English README
```

---

## 核心方法论（摘要）

详见 [METHODOLOGY.md](METHODOLOGY.md) 与 [AI 迭代 SOP](prompts/iterate-task-cli.md)：

1. **分离 `effect_delivered` 与 `goal_verified`**：命令成功返回 ≠ 目标达成。
2. **用 `available_actions` 压缩分支**：每步只给当前状态合法的 1–4 个短动作 ID。
3. **外部状态持久化**：模型上下文保持常数级，支持 4K–8K 上下文的小模型跑长任务。
4. **Propose → Test → Promote 飞轮**：`task learn` 只产出提案，不直接改代码；先补离线反例测试、过 Token/成功率门禁，再合入下一版。
5. **高风险动作禁设 `safe_auto`**：破坏性或不可逆操作永远留给显式决策。

---

## License

[MIT](LICENSE)
