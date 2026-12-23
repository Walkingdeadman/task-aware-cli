# 用同一套样例验收现有命令

先选最小方案。已有作业 ID，只想知道能否取到正确产物时，先用[一次汇总](../examples/minimal/inspect_job.py)。需要发起导出并在丢回执后续跑时，复用同一验证器，加上[持久化和对账](../examples/minimal/export_job.py)。

## 一条命令复现实验

在仓库根目录运行 `python3 -m examples.minimal.compare`。只用 Python 标准库，无需模型、账号或网络。输出 JSON，任一判定或恢复用例失败时退出码非零。

[对照脚本](../examples/minimal/compare.py) 对 [read.json](../examples/minimal/read.json) 的 4 个用例、6 次判定使用同一个验证器。逐步方案先取状态和目标标识，只有已完成且标识有效才取产物。汇总方案在工具内核对产物。两者逐条对照预期，6 次判定都正确，误放行 0 次。

| 模拟给 Agent 的返回 | 调用数 | 合计 UTF-8 字节 |
|---|---:|---:|
| 逐步取状态与产物 | 8 | 248 |
| 一次汇总，含判定和原因 | 6 | 276 |
| 同一汇总只投影 `gv` | 6 | 71 |

按紧凑 JSON 计量，排除换行、请求、工具定义和最终实验报告。第三行只是第二行的字段裁剪。只有调用者仅需通过或停止时才这样裁剪，后续分支依赖原因时仍要保留。这里没有测 Token、模型正确率或执行耗时。

用同一份输入试试短输出。以下例子里，作业已结束，但产物不匹配。

```bash
job='{"phase":"complete","requested":"report","artifact":"other"}'
printf '%s\n' "$job" | python3 -m examples.minimal.inspect_job --verdict-only
printf '%s\n' "$job" | python3 -m examples.minimal.inspect_job
```

第一条返回 `{"gv":false}`，第二条额外返回原因。只有 `gv=true` 才通过。默认接口仍满足 v1 只读契约，短输出只供明确接受单字段的调用方使用。若每次失败都需要详情，把追加查询也算进成本。必要时直接保留原因。

下一步只在需要中断恢复时进行。[导出命令](../examples/minimal/export_job.py)复用同一个 `inspect_job` 函数，额外核对意图、收据和文件。把复用命令和停止条件留给下一次任务即可。

恢复部分在独立临时目录中运行 [recovery.json](../examples/minimal/recovery.json) 的 3 个用例。`lost_ack_exits` 应为 `[7, 0, 0, 0]`，依次对应受理后进程退出、恢复、拒绝重发和读回核验。第三步命令正常完成，业务层拒绝了写入。验收器还要核对接收记录始终只有一行、产物匹配。恢复次数与只读调用数分开统计。

## 单独查看每步结果

以下命令输出逐例详情。Node.js 仅用于可选的第二种实现。

```bash
python3 -m task_aware.evaluate examples/minimal/read.json -- python3 -m examples.minimal.inspect_job
python3 -m task_aware.evaluate examples/minimal/read.json -- node examples/minimal/inspect_job.mjs
python3 -m task_aware.evaluate examples/minimal/recovery.json -- python3 -m examples.minimal.export_job
```

前两条共用 [read.json](../examples/minimal/read.json)，验证正常、产物不匹配、缺少标识和任务仍在排队。第三条使用 [recovery.json](../examples/minimal/recovery.json)，覆盖正常写入与重复请求、错误目标、已写入但未返回结果。最后一例中子进程在模拟下游受理后以 7 退出。后续进程恢复快照、拒绝重放、独立核对产物。验收器读取接收记录，重复提交会多出一行，导致用例失败。

<a id="adapter"></a>
## 5 分钟试接已有 CLI

从仓库根目录运行[预约模板](../examples/adapter_template.py)和[验收样例](../examples/adapter_template.json)。一个空目录只处理一笔预约，接收端用本地文件模拟。

```sh
python3 -m task_aware.evaluate examples/adapter_template.json -- python3 -m examples.adapter_template
```

预期 3/3 通过，覆盖正常提交、目标不符、受理后丢回执。最后一例跨进程返回 `[7, 0, 0, 0]`。重发被拒，最终核对预约时段和回执编号，允许 `ed=false, gv=true`。

1. 先改 `book` 和 `read_state`。用固定命令和参数列表调用自己的沙箱 CLI，设超时、检查退出码、传入操作 ID，从接收端独立读回结果。勿将模型输入拼成命令。
2. `record_intent` 通过引擎在写前保存意图。绑定宿主授权的目标，保留重复提交保护。超时或回执不明时禁止重发。
3. `reconcile` 比对原操作 ID，`verify_goal` 核对实际结果。同步修改 JSON 中的目标和独立文件断言。生产接入需自行验证权限、并发和下游去重，移除模拟退出逻辑。

已有相同 JSON 接口的工具可直接替换 `--` 后的命令。只需读取时跳过这个模板。

## 接自己的工具

每个用例一个独立临时目录，通过环境变量 `TASK_CASE_DIR` 提供。每一步新开进程，共享该用例目录。命令从标准输入读取一个 JSON 对象，正常时向标准输出写一个 JSON 对象。命令由调用者指定，样例中只放数据。

```json
[{"id":"stale-export","steps":[
  {"input":{"requested":"a","artifact":"b","phase":"complete"},
   "expect":{"gv":false},"files":{"accepted.log":null}}
]}]
```

- 按步骤检查退出码 `exit`（默认 0）、`expect` 中列出的顶层字段和 `files` 指定的目录内文件。字段值精确比较，布尔与数字有别。文件内容按 UTF-8 字节比较，null 表示必须不存在。至少提供一项字段或文件断言。
- 自定义样例同样检查紧凑字段。判定标志必须是布尔值，`ok=true` 必须有 `gv=true`。失败、预演、待复验和锁定的任务都不能宣告成功。即便只检查文件，非空标准输出也须为 JSON 对象。
- 一个用例追踪一笔操作。未决或已受理时保持动作名和已返回的 `pin`，不得重发。对账请求中的 `intent_id` 或 `pin`、最终核验返回的 `pin` 如有提供，均须与原操作一致。只读诊断可保留，只有 ID 时无法推断其他动作的副作用。明确对账后才可按 `not_accepted` 或 `step_settled` 进入下一步。`closed=true` 后不再开放动作或宣告成功。
- 单次写入演练中，`input.drop_ack=true` 且 `files` 有非空文本时，这些文本作为受理凭据，后续每步都要保持原样。恢复时保留未决锁，不开放动作，必须另有 `op=verify` 或 `reconcile` 核对。核对失败可继续锁定。验收器能检查对外可见的步骤和实物，无法证明程序内部读取了哪些证据。
- 预期值不放进输入。工具是否达成目标，尽可能查模拟下游的实际记录。生产适配应由独立可信来源提供证据。只读样例展示字段契约，单靠自报字段无法证明副作用。
- 命令行 `--timeout 5` 放在样例路径之前，默认每步 5 秒。一步失败终止该用例，继续其余用例。退出码 0 全部通过，1 有失败，2 用法或样例错误。报告按 ID 分组，统计标准输出字节（含换行），不含模型请求与推理。
- 只运行可信、无真实副作用、输出有界的离线命令。临时目录用于组织样例，子进程仍在原工作目录运行并继承宿主权限与环境。不要使用生产凭据或让样例启动后台进程。

## 验收逻辑能发现什么错误？

先写清目标，再故意交付一个看似成功的错误结果。例如[商品导入](../examples/transfer_suite.py)要求逐行一致。`4 × 12.50 + 2 × 8.00` 和 `4 × 13.00 + 2 × 7.00` 都等于 `66.00`，只查行数和金额会漏掉两处错价。示例用独立的上游清单核对接收端的商品编号、数量、单价和出现次数，允许行序改变。解析器拿不到这份清单。

运行 `python3 -m unittest discover -s tests -p test_cross_domain.py -k x04 -v`。漏行、重复、改价都应使 `gv=false`，即使写入已成功。真实来源只能证明合计时，明细仍需核实。测试专用的标准答案只供离线评分。

## 比较前后

在相同用例上分别运行原实现、一次汇总和按需状态化方案。先逐 ID 排查退化、遗漏、假成功与重复写入，再比较开销。将新增故障固定为最小样例，先证实旧实现失败，再保留为回归用例。单次成功和正确停止分开计数。真实模型接入另记开发用量、修复轮数、首次通过、工具定义、说明查询、视觉与人工成本。

## 跨语言验收

从仓库根目录运行 `make ports`。Python、Node.js、Go、Rust 各跑 6 个只读用例，Python 和 Node.js 再各跑 5 个跨进程恢复用例。需要对应工具链，Cargo 首次构建可能联网获取锁定依赖。仅验收自己的程序时可单独替换下方 `--` 后的命令。

```sh
python3 -m task_aware.evaluate --conformance read -- python3 -m examples.minimal.inspect_job
python3 -m task_aware.evaluate --conformance recovery -- python3 -m examples.minimal.export_job
```

[协议与示例](../contracts/v1/README.md) · [JSON Schema](../contracts/v1/profiles.schema.json)。每步启动新进程，相同用例共享证据目录。除响应类型和字段组合，还检查退出码、预演零写入、丢回执后拒绝重发与最终实物。只读通过仅代表只读能力。请只运行可信命令。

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
