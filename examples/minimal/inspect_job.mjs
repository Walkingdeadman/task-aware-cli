import { readFileSync } from "node:fs";

const job = JSON.parse(readFileSync(0, "utf8"));
const gv = job.phase === "complete" && job.artifact === job.requested;
console.log(JSON.stringify({ gv, reason: gv ? "verified" : "missing_or_wrong_artifact" }));
