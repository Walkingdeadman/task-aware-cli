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
