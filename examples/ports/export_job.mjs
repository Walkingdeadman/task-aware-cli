// One offline job per case directory. This exercise assumes a single writer.
import { existsSync, readFileSync, writeFileSync, renameSync, appendFileSync } from "node:fs";
import { join } from "node:path";
import { randomUUID } from "node:crypto";

const request = JSON.parse(readFileSync(0, "utf8"));
const path = (name) => join(process.env.TASK_CASE_DIR, name);
const snapshot = path("job.json");
let job = existsSync(snapshot) ? JSON.parse(readFileSync(snapshot, "utf8")) :
  { id: "export", st: "ready", ok: false, acts: ["send"], ed: false, gv: false };

function save(state) {
  writeFileSync(path("next"), JSON.stringify(state), { flush: true });
  renameSync(path("next"), snapshot);
  job = state;
  return job;
}

function run() {
  if (request.op === "resume") return job;
  if (request.op === "verify") {
    if (job.fail) return job;
    if (!existsSync(path("export.txt")) || readFileSync(path("export.txt"), "utf8") !== "report") {
      return save({ ...job, acts: [], ok: false, gv: false, err: "MISSING_ARTIFACT" });
    }
    return save({ id: job.id, st: "verified", acts: [], ed: job.ed, gv: true, ok: true });
  }
  if (request.op !== "submit") process.exit(2);
  if (job.ok || job.fail) return { ...job, ed: false, err: "TASK_ALREADY_TERMINAL" };
  if (job.pending) return { ...job, err: "PENDING_OUTCOME_UNKNOWN" };
  if (job.st !== "ready") return { ...job, ed: false, err: "INVALID_ACTION_FOR_STATE" };
  if (request.params?.target !== "report") {
    return save({ ...job, st: "blocked", fail: true, acts: [], err: "WRONG_TARGET" });
  }
  if ("dry_run" in request.params && request.params.dry_run !== false) {
    return { ...job, dry: true, err: "DRY_RUN_UNSUPPORTED" };
  }
  save({ ...job, pending: "send", pin: randomUUID(), acts: [] });
  appendFileSync(path("accepted.log"), "report\n");
  writeFileSync(path("export.txt"), "report");
  if (request.drop_ack === true) process.exit(7);
  return save({ id: job.id, st: "submitted", acts: [], ed: true, ok: false, gv: false });
}
console.log(JSON.stringify(run()));
