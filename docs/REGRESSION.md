# 从失败轨迹生成回归用例

用轨迹中的操作和错误码选择已审核的离线用例。轨迹只负责触发，输入、预期和证据都由模板提供。同类事件只生成一例，摘要保留命中次数。下面的命令会在临时目录模拟一次丢回执，再验证重复提交被拒绝、接收记录只有一行。

```sh
export TASK_CASE_DIR="$(mktemp -d)"
printf '%s\n' '{"op":"submit","params":{"target":"report"},"drop_ack":true}' | python3 -m examples.minimal.export_job || test "$?" = 7
printf '%s\n' '{"op":"submit","params":{"target":"report"}}' | python3 -m examples.minimal.export_job
python3 -m task_aware.regression "$TASK_CASE_DIR/trace.jsonl" --export-example --output "$TASK_CASE_DIR/regression.json"
python3 -m task_aware.evaluate "$TASK_CASE_DIR/regression.json" -- python3 -m examples.minimal.export_job
```

## 接到自己的项目

把 `--export-example` 换成 `--recipes approved.json`。文件是受信任的模板列表，每个操作与错误码组合、每个用例 ID 都要唯一。以下模板适合一个返回 `gv` 的只读检查器。核验为假且没有错误码时使用 `VERIFY_FAILED`。

```json
[{"op":"verify","error_code":"VERIFY_FAILED","case":{"id":"wrong-copy","steps":[
  {"input":{"phase":"complete","requested":"a","artifact":"b"},"expect":{"gv":false}}
]}}]
```

- 不传 `--output` 时只显示统计，指定时只新建文件。返回 0 表示已匹配且无需复核。未知错误、损坏行或无匹配返回 1，有匹配的部分仍可导出。参数、模板或路径错误返回 2。
- 原始 ID、路径、参数、消息和模型回复不写入生成文件。模板需自行脱敏。SQLite 存储也可直接调用 `select(store.read_trace(), recipes)`。
- 错误码相同可能有多种原因。模板覆盖该类风险，无法还原未记录的参数或崩溃前未写入的事件。新失败先核对实物，再添加最小正反例。生成器不会执行命令、重放原请求或修改任务。
