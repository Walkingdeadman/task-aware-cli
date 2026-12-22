# 用同一套样例验收现有命令

先选最小方案。已有作业 ID，只想知道能否取到正确产物时，先用[一次汇总](../examples/minimal/inspect_job.py)。需要发起导出并在丢回执后续跑时，复用同一验证器，加上[持久化和对账](../examples/minimal/export_job.py)。

在仓库根目录执行，Python 入口用标准库。Node.js 仅用于可选的第二种实现。

```bash
python3 -m task_aware.evaluate examples/minimal/read.json -- python3 -m examples.minimal.inspect_job
python3 -m task_aware.evaluate examples/minimal/read.json -- node examples/minimal/inspect_job.mjs
python3 -m task_aware.evaluate examples/minimal/recovery.json -- python3 -m examples.minimal.export_job
```

前两条共用 [read.json](../examples/minimal/read.json)，验证正常、产物不匹配、缺少标识和任务仍在排队。第三条使用 [recovery.json](../examples/minimal/recovery.json)，覆盖正常写入与重复请求、错误目标、已写入但未返回结果。最后一例中子进程在模拟下游受理后以 7 退出。后续进程恢复快照、拒绝重放、独立核对产物。验收器读取接收记录，重复提交会多出一行，导致用例失败。

## 接自己的工具

每个用例一个独立临时目录，通过环境变量 `TASK_CASE_DIR` 提供。每一步新开进程，共享该用例目录。命令从标准输入读取一个 JSON 对象，正常时向标准输出写一个 JSON 对象。命令由调用者指定，样例中只放数据。

```json
[{"id":"stale-export","steps":[
  {"input":{"requested":"a","artifact":"b","phase":"complete"},
   "expect":{"gv":false},"files":{"accepted.log":null}}
]}]
```

- 按步骤检查退出码 `exit`（默认 0）、`expect` 中列出的顶层字段和 `files` 指定的目录内文件。字段值精确比较，布尔与数字有别。文件内容按 UTF-8 字节比较，null 表示必须不存在。至少提供一项字段或文件断言。
- 预期值不放进输入。工具是否达成目标，尽可能查模拟下游的实际记录。生产适配应由独立可信来源提供证据。只读样例展示字段契约，单靠自报字段无法证明副作用。
- 命令行 `--timeout 5` 放在样例路径之前，默认每步 5 秒。一步失败终止该用例，继续其余用例。退出码 0 全部通过，1 有失败，2 用法或样例错误。报告按 ID 分组，统计标准输出字节（含换行），不含模型请求与推理。
- 只运行可信、无真实副作用、输出有界的离线命令。临时目录用于组织样例，子进程仍在原工作目录运行并继承宿主权限与环境。不要使用生产凭据或让样例启动后台进程。

## 比较前后

在相同用例上分别运行原实现、一次汇总和按需状态化方案。先逐 ID 排查退化、遗漏、假成功与重复写入，再比较开销。将新增故障固定为最小样例，先证实旧实现失败，再保留为回归用例。单次成功和正确停止分开计数。真实模型接入另记开发用量、修复轮数、首次通过、工具定义、说明查询、视觉与人工成本。
