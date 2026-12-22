"""Offline tests for simulated release, build, rollback, and fleet checks (D01-D08)."""

from __future__ import annotations

import tempfile
import unittest
from fractions import Fraction

from examples.release_checks import (
    ArtifactInfo,
    BuildExpectation,
    BuildRuntimeSnapshot,
    HealthProbe,
    InstanceStatus,
    PipelineStepSpec,
    PlatformResult,
    ProcessRecord,
    RollbackProbe,
    TargetExpectation,
    VirtualClock,
    assess_rollback,
    build_matrix_engine,
    build_pipeline_engine,
    check_build_artifact,
    check_fleet_coverage,
    check_target_health,
    safe_terminate_process,
    wait_for_build,
)
from task_aware import TaskStore


class ReleaseCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(tmp.name)

    # ── D01: Target env/instance/tenant verification ─────────────────────

    def test_d01_health_200_wrong_env_instance_or_tenant_fails(self) -> None:
        expected = TargetExpectation(tenant="acme", env="prod", instance="web-01", version="2.4.0")
        ok = check_target_health(expected, HealthProbe(200, "acme", "prod", "web-01", "2.4.0"))
        self.assertTrue(ok["ok"])

        for field_name, probe in (
            ("env", HealthProbe(200, "acme", "staging", "web-01", "2.4.0")),
            ("instance", HealthProbe(200, "acme", "prod", "web-02", "2.4.0")),
            ("tenant", HealthProbe(200, "other", "prod", "web-01", "2.4.0")),
            ("version", HealthProbe(200, "acme", "prod", "web-01", "2.3.9")),
        ):
            with self.subTest(mismatch=field_name):
                res = check_target_health(expected, probe)
                self.assertFalse(res["ok"])
                self.assertEqual(res["error_code"], "TARGET_IDENTITY_MISMATCH")
                self.assertIn(field_name, res["mismatches"])

    # ── D02: Exit 0 with stale artifact rejected ─────────────────────────

    def test_d02_stale_artifact_rejected_despite_exit_zero(self) -> None:
        expected = BuildExpectation(commit_sha="commit-new", build_id="b-200", min_built_at=100.0, expected_digest="dig-new")
        stale = ArtifactInfo(path="dist/app.bin", commit_sha="commit-old", build_id="b-199", digest="dig-old", built_at=50.0)
        res = check_build_artifact(0, expected, stale)
        self.assertFalse(res["ok"])
        self.assertIn("STALE_ARTIFACT_COMMIT", res["reasons"])
        self.assertIn("STALE_ARTIFACT_BUILD_ID", res["reasons"])
        self.assertIn("STALE_ARTIFACT_TIMESTAMP", res["reasons"])
        self.assertIn("ARTIFACT_DIGEST_MISMATCH", res["reasons"])

        missing = check_build_artifact(0, expected, None)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error_code"], "ARTIFACT_MISSING")

        fresh = ArtifactInfo(path="dist/app.bin", commit_sha="commit-new", build_id="b-200", digest="dig-new", built_at=105.0)
        self.assertTrue(check_build_artifact(0, expected, fresh)["ok"])

    # ── D03: Rolling release fleet coverage ignores lucky LB samples ─────

    def test_d03_fleet_coverage_rejects_partial_update_even_with_lucky_lb(self) -> None:
        instances = [
            InstanceStatus("i-1", "2.4.0", "prod", True),
            InstanceStatus("i-2", "2.4.0", "prod", True),
            InstanceStatus("i-3", "2.3.9", "prod", True),
        ]
        # LB samples hit only new instances, yet fleet coverage is 2/3 < 1.0.
        res = check_fleet_coverage(
            instances,
            target_version="2.4.0",
            expected_env="prod",
            min_coverage_ratio=1.0,
            expected_count=3,
            lb_samples=["2.4.0"] * 10,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "COVERAGE_BELOW_THRESHOLD")
        self.assertEqual(res["updated_count"], 2)
        self.assertEqual(res["total_count"], 3)
        self.assertEqual(res["outdated_instances"], ["i-3"])
        self.assertEqual(res["lb_hit_ratio"], 1.0)

        # Declared 2/3 threshold passes explicitly.
        canary = check_fleet_coverage(
            instances,
            target_version="2.4.0",
            expected_env="prod",
            min_coverage_ratio=Fraction(2, 3),
            expected_count=3,
        )
        self.assertTrue(canary["ok"])

        # Missing fleet instance fails count check.
        missing = check_fleet_coverage(instances[:2], "2.4.0", "prod", min_coverage_ratio=Fraction(2, 3), expected_count=3)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error_code"], "FLEET_COUNT_MISMATCH")

    # ── D04: Rollback separates liveness, data readability, recovery ─────

    def test_d04_rollback_incompatible_schema_flags_manual_action(self) -> None:
        probe = RollbackProbe(
            exit_code=0,
            process_alive=True,
            health_status=200,
            schema_version=5,
            compatible_schema_versions=(3, 4),
            data_readable=False,
            business_smoke_ok=False,
        )
        res = assess_rollback(probe)
        self.assertFalse(res["ok"])
        self.assertTrue(res["service_liveness"])
        self.assertFalse(res["schema_compatible"])
        self.assertFalse(res["data_readable"])
        self.assertFalse(res["business_recovery"])
        self.assertTrue(res["manual_action_required"])
        self.assertEqual(res["error_code"], "SCHEMA_INCOMPATIBLE")

        healthy = RollbackProbe(0, True, 200, 4, (3, 4), True, True)
        ok = assess_rollback(healthy)
        self.assertTrue(ok["ok"])
        self.assertFalse(ok["manual_action_required"])

    # ── D05: PID reuse guarded by start time and identity check ──────────

    def test_d05_pid_reuse_blocks_termination(self) -> None:
        expected = ProcessRecord(pid=4200, start_time=100.5, command="svc --port 8080", uid=1000, exe_hash="exe-a")
        killed: list[int] = []

        # Reused PID with different start time / command.
        table_reused = {
            4200: ProcessRecord(pid=4200, start_time=250.0, command="db-worker", uid=1000, exe_hash="exe-b"),
        }
        res_reused = safe_terminate_process(expected, table_reused, killed.append)
        self.assertFalse(res_reused["ok"])
        self.assertFalse(res_reused["terminated"])
        self.assertEqual(res_reused["error_code"], "PID_REUSED_IDENTITY_MISMATCH")
        self.assertEqual(killed, [])

        # Already exited PID.
        res_gone = safe_terminate_process(expected, {}, killed.append)
        self.assertFalse(res_gone["ok"])
        self.assertEqual(res_gone["error_code"], "PROCESS_EXITED")
        self.assertEqual(killed, [])

        # Matching identity terminates exactly once.
        table_match = {4200: expected}
        res_ok = safe_terminate_process(expected, table_match, killed.append)
        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["terminated"])
        self.assertEqual(killed, [4200])

    # ── D06: Upstream edit invalidates downstream, reruns impacted only ──

    def test_d06_upstream_edit_invalidates_only_impacted_steps(self) -> None:
        sources = {"compile": "src-a-1", "package": "pkg-cfg-1", "docs": "docs-1"}
        runs: list[str] = []

        def run_step(name: str, eff_input: str) -> str:
            runs.append(name)
            return f"out-{name}-{eff_input}"

        steps = (
            PipelineStepSpec("compile"),
            PipelineStepSpec("package", deps=("compile",)),
            PipelineStepSpec("docs"),
        )
        engine = build_pipeline_engine(self.store, steps, lambda n: sources[n], run_step)
        engine.create("release-pipeline", task_id="d06")
        engine.act("d06", "run_impacted")
        self.assertEqual(runs, ["compile", "package", "docs"])

        # Edit upstream source mid-way before final verification.
        runs.clear()
        sources["compile"] = "src-a-2"
        rechecked = engine.act("d06", "recheck")
        self.assertEqual(rechecked["err"], "STALE_PIPELINE_STEPS")
        self.assertEqual(rechecked["facts"]["stale_steps"], ["compile", "package"])

        # Only compile and package rerun; unaffected docs stays untouched.
        engine.act("d06", "run_impacted")
        self.assertEqual(runs, ["compile", "package"])
        self.assertTrue(engine.verify("d06")["gv"])

    # ── D07: Orphan child exit / stale building status bounded by deadline

    def test_d07_orphan_status_and_deadline_terminate_wait(self) -> None:
        expected = BuildExpectation(commit_sha="commit-new", build_id="b-7", min_built_at=10.0)

        # Parent exited, no children left, status file stuck at "building".
        clock1 = VirtualClock(10.0)
        res_orphan = wait_for_build(
            lambda: BuildRuntimeSnapshot(status_file_state="building", parent_alive=False, active_children=(), artifact=None),
            expected,
            clock1,
            timeout_seconds=120.0,
            poll_interval=5.0,
        )
        self.assertTrue(res_orphan["wait_terminated"])
        self.assertFalse(res_orphan["ok"])
        self.assertEqual(res_orphan["error_code"], "ORPHAN_BUILD_EXITED")
        self.assertEqual(res_orphan["polls"], 1)

        # Parent exited, fresh artifact exists, status file still says "building".
        fresh_art = ArtifactInfo("dist/app", "commit-new", "b-7", "dig-7", 12.0)
        clock2 = VirtualClock(10.0)
        res_art = wait_for_build(
            lambda: BuildRuntimeSnapshot(status_file_state="building", parent_alive=False, active_children=(), artifact=fresh_art),
            expected,
            clock2,
            timeout_seconds=120.0,
            poll_interval=5.0,
        )
        self.assertTrue(res_art["wait_terminated"])
        self.assertFalse(res_art["ok"])
        self.assertEqual(res_art["error_code"], "ORPHAN_BUILD_STATUS")
        self.assertTrue(res_art["artifact_valid"])

        # Orphan child keeps running -> deadline terminates polling cleanly.
        clock3 = VirtualClock(0.0)
        res_deadline = wait_for_build(
            lambda: BuildRuntimeSnapshot(status_file_state="building", parent_alive=False, active_children=(9912,), artifact=None),
            expected,
            clock3,
            timeout_seconds=20.0,
            poll_interval=5.0,
        )
        self.assertTrue(res_deadline["wait_terminated"])
        self.assertFalse(res_deadline["ok"])
        self.assertEqual(res_deadline["error_code"], "BUILD_DEADLINE_EXCEEDED")
        self.assertEqual(res_deadline["elapsed"], 20.0)
        self.assertEqual(res_deadline["active_children"], [9912])
        self.assertEqual(res_deadline["polls"], 5)

    # ── D08: Two-platform build persists partial success & retries failed ─

    def test_d08_partial_platform_completion_and_targeted_retry(self) -> None:
        expected = BuildExpectation(commit_sha="commit-new", build_id="b-88", min_built_at=50.0)
        builds: dict[str, int] = {"linux-amd64": 0, "darwin-arm64": 0}
        publishes: dict[str, int] = {"linux-amd64": 0, "darwin-arm64": 0}
        fail_arm = [True]

        def builder(plat: str) -> PlatformResult:
            builds[plat] += 1
            if plat == "darwin-arm64" and fail_arm[0]:
                return PlatformResult(plat, exit_code=1, artifact=None)
            return PlatformResult(
                plat,
                exit_code=0,
                artifact=ArtifactInfo(f"dist/{plat}", "commit-new", "b-88", f"dig-{plat}", 55.0),
            )

        def publisher(plat: str, _artifact: ArtifactInfo) -> None:
            publishes[plat] += 1

        engine = build_matrix_engine(self.store, ("linux-amd64", "darwin-arm64"), expected, builder, publisher)
        engine.create("multi-platform", task_id="d08")

        first = engine.act("d08", "run_pending")
        self.assertEqual(first["st"], "partial")
        self.assertEqual(first["err"], "PARTIAL_PLATFORM_FAILURE")
        self.assertEqual(first["facts"]["failed_platforms"], ["darwin-arm64"])
        self.assertFalse(engine.verify("d08")["gv"])
        self.assertEqual(builds, {"linux-amd64": 1, "darwin-arm64": 1})
        self.assertEqual(publishes, {"linux-amd64": 1, "darwin-arm64": 0})

        # Cold restart: retry builds and publishes only the failed platform.
        fail_arm[0] = False
        restarted = build_matrix_engine(TaskStore(self.store.root), ("linux-amd64", "darwin-arm64"), expected, builder, publisher)
        second = restarted.act("d08", "run_pending")
        self.assertEqual(second["st"], "built")
        self.assertEqual(second["facts"]["last_attempted"], ["darwin-arm64"])
        self.assertEqual(builds, {"linux-amd64": 1, "darwin-arm64": 2})
        self.assertEqual(publishes, {"linux-amd64": 1, "darwin-arm64": 1})

        verified = restarted.verify("d08")
        self.assertTrue(verified["gv"])
        self.assertTrue(verified["ok"])


if __name__ == "__main__":
    unittest.main()
