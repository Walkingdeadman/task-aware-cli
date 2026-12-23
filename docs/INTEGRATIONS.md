# 接入现有项目

[English](INTEGRATIONS.en.md)

按需要选一项。已有任务只需读一次时，先试[单次核验](../examples/minimal/inspect_job.py)。所有示例从仓库根目录运行。

使用 Python 3.10+。直接运行 `make check` 无需安装。其他项目需要导入 `task_aware` 时，可在虚拟环境中运行 `python3 -m pip install -e .`。构建工具单独安装，核心没有第三方运行依赖。安装包包含 v1 验收数据，示例程序和实验留在源码仓库。

| 需要 | 可复核的入口 |
| --- | --- |
| 工具用其他语言实现 | [同一份契约](../contracts/v1/README.md)和 [JSON Schema](../contracts/v1/profiles.schema.json)。`make ports` 验收四种语言的读取和两种语言的恢复 |
| 用自己的模型判断 | [选择与回调](ROUTING.md)。`python3 -m examples.minimal.judge` 演示只调用已达门槛的领域 |
| 把历史失败变成回归测试 | [从日志选出脱敏用例](REGRESSION.md)。未知错误待审，预期答案由模板提供 |
| 多个本地进程争抢一次提交 | [SQLite 快照和冲突处理](CONTRACTS.md)。用同一任务 ID 和同一个本地数据库 |
| 为多个客户端提供一致入口 | [Runner](../task_aware/runner.py) 接收宿主许可的请求。可选的 [MCP 适配器](../task_aware/mcp.py) 只查状态和候选动作 |

## 同一个导出任务，多个独立进程

下方每行启动一个新进程。执行前用新目录，保留它供 MCP 读取。示例只写入本地合成数据。

```sh
root="$(mktemp -d)"
printf '%s\n' '{"op":"create"}' | python3 -m examples.minimal.runner --root "$root"
printf '%s\n' '{"op":"actions","describe":true}' | python3 -m examples.minimal.runner --root "$root"
printf '%s\n' '{"op":"act","action":"send","params":{"target":"report"},"expected_state":"ready","expected_attempts":0}' | python3 -m examples.minimal.runner --root "$root"
printf '%s\n' '{"op":"resume"}' | python3 -m examples.minimal.runner --root "$root"
printf '%s\n' '{"op":"verify"}' | python3 -m examples.minimal.runner --root "$root"
```

提交后看 `ed=true, gv=false`。独立读取 `export.txt` 后才有 `gv=true`。再次提交应被拒绝，`accepted.log` 只有一行。一个目录绑定一个任务，不能复用旧产物开启新任务。

仿照[绑定示例](../examples/minimal/runner.py)，由宿主选择引擎、任务 ID、目标和动作白名单。使用紧凑 ID 视图与 `auto_advance=False`，在适配器中校验参数、权限和证据。`create` 的 `dry_run` 只列初始选项，`act` 的预演标志放在 `params.dry_run`。还可使用 `status`、`actions`、`resume`、`verify`、`discover`。对账、收尾、任意命令和动态加载均不开放给客户端。

一次提交一个 UTF-8 JSON 对象，最多 64 KiB，随后关闭标准输入。宿主负责超时。退出 0 表示收到业务响应，仍需检查 `err`、`ed`、`gv`。退出 2 表示请求格式或范围不合法。退出 1、超时或无回执时先恢复和对账，禁止盲目重发。接入已有系统时，使用明确的任务归属和隔离目录，勿将原始事实直接传出信任边界。

## 可选的本地 MCP 查询

核心与 Runner 均只需标准库。可用独立虚拟环境安装 [MCP Python SDK v1](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/README.md)，再用真实客户端和服务端做一次有时限的本机验收。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[mcp]'
.venv/bin/python -m examples.minimal.mcp_check
```

将客户端工作目录设为仓库根目录，程序指定为该环境里的 Python，参数为 `-m examples.minimal.mcp_server --root <上面目录的绝对路径>`。通过标准输入输出通信，不开放网络端口。客户端只看到 `task_status` 和 `task_actions`，均无参数。前者只读已保存的布尔标志，不会重新核验。后者只给出允许的动作 ID。查询会在本地记日志，任务快照与接收账本保持不变。宿主需要确保动作 ID 可公开、查询回调无业务副作用。
