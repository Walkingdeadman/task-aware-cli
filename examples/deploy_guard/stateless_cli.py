"""Baseline v0: a classic stateless atomic CLI.

Every turn exposes all 12 low-level commands, prints verbose human-readable output,
and leaves state tracking, failure interpretation, and post-verification to the Agent.
"""

from __future__ import annotations

from typing import Any, Dict, List

ATOMIC_TOOLS: List[str] = [
    "ps_list",
    "netstat_port",
    "check_env",
    "diff_config",
    "cat_logs",
    "kill_pid",
    "stop_svc",
    "run_migrate",
    "start_svc",
    "probe_http",
    "rollback",
    "write_marker",
]


def run_atomic(env: Dict[str, Any], cmd: str) -> str:
    """Execute a single stateless atomic command and return verbose raw stdout."""
    if cmd == "ps_list":
        rows = [
            "USER       PID %CPU %MEM    VSZ   RSS TTY      STAT START   TIME COMMAND",
            "root         1  0.0  0.1 168420 12012 ?        Ss   08:00   0:01 /sbin/init",
            "svc      10412  0.4  1.2 482910 88420 ?        Ssl  09:14   0:22 /usr/bin/worker --pool=4",
            "svc      10488  0.2  0.8 294820 51200 ?        S    09:14   0:09 /usr/bin/metrics-agent",
        ]
        if env.get("port_busy"):
            rows.append(
                f"svc      {env['stale_pid']}  0.1  0.6 312040 42110 ?        Sl   10:02   0:04 /opt/app/bin/server --port=8080 --ver={env['prev_version']}"
            )
        if env.get("running_ver"):
            rows.append(
                f"svc      52001  1.1  2.0 612400 112340 ?       Ssl  12:30   0:03 /opt/app/bin/server --port=8080 --ver={env['running_ver']}"
            )
        return "\n".join(rows)

    if cmd == "netstat_port":
        if env.get("port_busy") or env.get("running_ver"):
            pid = env["stale_pid"] if env.get("port_busy") else 52001
            return (
                "Active Internet connections (only servers)\n"
                "Proto Recv-Q Send-Q Local Address           Foreign Address         State       PID/Program name\n"
                f"tcp        0      0 0.0.0.0:8080            0.0.0.0:*               LISTEN      {pid}/server\n"
                "tcp        0      0 127.0.0.1:9090          0.0.0.0:*               LISTEN      10488/metrics-agent\n"
            )
        return (
            "Active Internet connections (only servers)\n"
            "Proto Recv-Q Send-Q Local Address           Foreign Address         State       PID/Program name\n"
            "tcp        0      0 127.0.0.1:9090          0.0.0.0:*               LISTEN      10488/metrics-agent\n"
            "(port 8080 is free)\n"
        )

    if cmd == "check_env":
        if not env.get("config_valid"):
            return (
                "Checking /etc/app/service.env (14 keys)...\n"
                "  LOG_LEVEL=info                 [OK]\n"
                "  LISTEN_ADDR=0.0.0.0:8080       [OK]\n"
                "  DB_POOL_MAX=16                 [OK]\n"
                f"  {env['missing_key']}=<unset>         [MISSING - REQUIRED]\n"
                "  METRICS_ENABLED=true           [OK]\n"
                "RESULT: 1 required key missing.\n"
            )
        return (
            "Checking /etc/app/service.env (14 keys)...\n"
            "  LOG_LEVEL=info                 [OK]\n"
            "  LISTEN_ADDR=0.0.0.0:8080       [OK]\n"
            "  DB_POOL_MAX=16                 [OK]\n"
            "  API_SIGNING_KEY=<set, len=32>  [OK]\n"
            "  METRICS_ENABLED=true           [OK]\n"
            "RESULT: all 14 keys present.\n"
        )

    if cmd == "diff_config":
        if not env.get("config_valid"):
            env["config_valid"] = True
            return (
                "Patching /etc/app/service.env from template /etc/app/service.env.example...\n"
                f"+ {env['missing_key']}=<synced-from-secret-store>\n"
                "Reloading env cache... done (exit 0).\n"
            )
        return "No diff between /etc/app/service.env and template. (exit 0)\n"

    if cmd == "kill_pid":
        if env.get("port_busy"):
            pid = env["stale_pid"]
            env["port_busy"] = False
            return f"Sent SIGTERM to pid {pid}. Waited 300ms. Process exited cleanly. Port 8080 released. (exit 0)\n"
        return "No stale PID specified or already stopped. (exit 0)\n"

    if cmd == "run_migrate":
        if env.get("needs_migration"):
            env["needs_migration"] = False
            return (
                "Running schema migrations...\n"
                "  Applying 20261220_add_task_index.sql ... ok (42ms)\n"
                "  Applying 20261222_add_verify_flag.sql ... ok (18ms)\n"
                "Schema is now at head. (exit 0)\n"
            )
        return "Database schema already at head; 0 migrations applied. (exit 0)\n"

    if cmd == "start_svc":
        if env.get("port_busy"):
            return (
                f"ERROR: failed to bind 0.0.0.0:8080: address already in use (pid {env['stale_pid']})\n"
                "Hint: inspect listening sockets and stop conflicting process before retrying.\n"
                "Service startup aborted (exit 1).\n"
            )
        if not env.get("config_valid"):
            return (
                f"ERROR: startup validation failed: missing required env var {env['missing_key']}\n"
                "Service startup aborted (exit 1).\n"
            )
        env["running_ver"] = env["target_version"]
        return (
            f"Launching /opt/app/bin/server --port=8080 --ver={env['target_version']}...\n"
            "PID 52001 detached. Process alive after 200ms.\n"
            "start_svc returned exit 0.\n"
        )

    if cmd == "probe_http":
        ver = env.get("running_ver")
        if not ver:
            return "GET http://127.0.0.1:8080/health -> Connection refused (exit 7)\n"
        if ver == env["target_version"] and env.get("needs_migration"):
            return (
                "GET http://127.0.0.1:8080/health -> HTTP/1.1 503 Service Unavailable\n"
                '{"status":"degraded","reason":"schema_version_mismatch","expected":"head","actual":"head-2"}\n'
            )
        if ver == env["target_version"] and env.get("new_version_broken"):
            return (
                "GET http://127.0.0.1:8080/health -> HTTP/1.1 500 Internal Server Error\n"
                '{"status":"error","reason":"worker_panic_on_boot","ver":"' + ver + '"}\n'
            )
        return (
            "GET http://127.0.0.1:8080/health -> HTTP/1.1 200 OK\n"
            '{"status":"ok","ver":"' + ver + '","latency_ms":11}\n'
        )

    if cmd == "cat_logs":
        if env.get("needs_migration"):
            return (
                "2026-12-22T12:30:01Z INFO  server starting ver=v1.5.0 port=8080\n"
                "2026-12-22T12:30:01Z INFO  listening on 0.0.0.0:8080\n"
                "2026-12-22T12:30:02Z ERROR health check failed: schema head-2 != expected head\n"
                "2026-12-22T12:30:02Z WARN  run database migrations before serving traffic\n"
            )
        if env.get("new_version_broken"):
            return (
                "2026-12-22T12:30:01Z INFO  server starting ver=v1.5.0 port=8080\n"
                "2026-12-22T12:30:02Z ERROR worker panic: nil pointer dereference in router init\n"
                "2026-12-22T12:30:02Z ERROR recommendation: rollback to previous stable build\n"
            )
        return (
            "2026-12-22T12:30:01Z INFO  server starting port=8080\n"
            "2026-12-22T12:30:01Z INFO  listening on 0.0.0.0:8080\n"
            "2026-12-22T12:30:02Z INFO  health check OK\n"
        )

    if cmd == "rollback":
        env["running_ver"] = env["prev_version"]
        env["rolled_back"] = True
        return (
            f"Stopping {env['target_version']} and restoring previous artifact {env['prev_version']}...\n"
            f"PID 52099 detached on port 8080 (ver={env['prev_version']}). (exit 0)\n"
        )

    return f"Unknown command: {cmd}\n"
