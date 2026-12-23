use serde_json::{json, Value};
use std::io;

fn main() -> serde_json::Result<()> {
    let job: Value = serde_json::from_reader(io::stdin().lock())?;
    let verified = job["requested"].as_str().is_some_and(|target| {
        !target.trim().is_empty()
            && job["phase"] == "complete"
            && job["artifact"].as_str() == Some(target)
    });
    let reason = if verified {
        "verified"
    } else {
        "missing_or_wrong_artifact"
    };
    println!("{}", json!({ "gv": verified, "reason": reason }));
    Ok(())
}
