# 接入与恢复契约

## 快照和事件日志

单执行者下，`TaskStore` 先刷新临时快照，再原子替换目标。仅在替换遇到 EACCES、EPERM 或 EBUSY 时，依次等待 10、20、30 毫秒重试同一份数据。其它错误立即上抛。写前保存失败时不会调用处理器，写后保存失败时从磁盘上的未决意图恢复。不要重跑处理器来重试保存。

日志末尾因中断缺少换行时，下一个事件另起一行。`read_trace()` 按行解码，坏记录计入 `last_skipped_trace_lines`。恢复以快照为准。多进程需另加互斥与版本检查。

## 预演

- `create(..., dry_run=True)` 在临时副本上跟随唯一、安全且允许自动推进的只读步骤。响应的 `plan` 列出已探测步骤，`acts` 给出停点候选。不会调用写处理器或写预演，不保存任务或日志。已有 ID 会被拒绝。
- `act(..., {"dry_run": True})` 只调用独立预演或只读处理器。预演记录持久化的 `last_dry_run`，不改变业务状态、事实或尝试次数。冷启动后 `status` 和 `resume` 保留标记。`verify` 拒绝用预演证明执行，返回 `DRY_RUN_NOT_EXECUTED`，后续真实转换会清除标记。预演回调本身必须无副作用。

```bash
python3 -m examples.deploy_guard.task_cli create --scenario clean_deploy --dry-run
```

## 写入对账

写入前先保存意图，向下游传递操作 ID。处理器捕获超时却无法判断结果时，返回 `TransitionResult(..., outcome_unknown=True)`。仅有错误码不会触发锁定。紧凑响应中 `pending` 是动作名，`pin` 是对账所需的意图 ID。适配器须为当前状态声明只读查询，例如 `diag`。引擎不会凭空生成探测，也不会替使用者决定证据的权威性。

| 权威下游的结论 | 如何继续 |
|---|---|
| 未知 | 保留 pending。允许显式只读动作取样，只合并成功返回的 facts，忽略状态转换和自报成功。禁止重放写入 |
| 已受理，目标尚不能验证 | 调用 `resolve_pending(tid, pin, delivered=True, evidence=ref)`，得到 `accepted`、`ed=true` 和 `gv=false`。读探测和独立验证仍可用，写入继续锁定 |
| 明确从未受理 | 用相同接口传 `delivered=False`，等效于 `reconcile_pending(..., not_accepted=True, evidence=ref)`，重新计算候选 |
| 目标已经独立确认 | 直接 `verify(tid)`。验证器可以从 `task.pending_action or task.accepted_action` 取意图，核对主体、目标和收据 |

仅由可信适配器执行对账。传入经核实、可公开记录的证据引用，勿把任意模型文本当作下游证明。ID 不符或证据为空均拒绝。查询无记录可能源于索引延迟，不足以证明从未受理。
