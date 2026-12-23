// Read-only v1 adapter. Keep target identity exact after checking for blanks.
package main

import (
	"encoding/json"
	"os"
	"strings"
)

func main() {
	var job map[string]any
	if err := json.NewDecoder(os.Stdin).Decode(&job); err != nil {
		os.Exit(2)
	}
	target, ok := job["requested"].(string)
	verified := ok && strings.TrimSpace(target) != "" && job["phase"] == "complete" && job["artifact"] == target
	reason := "missing_or_wrong_artifact"
	if verified {
		reason = "verified"
	}
	if err := json.NewEncoder(os.Stdout).Encode(map[string]any{"gv": verified, "reason": reason}); err != nil {
		os.Exit(1)
	}
}
