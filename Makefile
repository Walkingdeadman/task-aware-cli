.PHONY: test bench player snapshots

test:
	python3 -m unittest discover -s tests -v

bench:
	python3 examples/deploy_guard/benchmark.py

player:
	python3 -m examples.player

snapshots:
	python3 -m examples.snapshot_budget

.PHONY: quick check
quick:
	python3 -m examples.minimal.compare
	python3 -m examples.minimal.routing

check: test quick bench player snapshots
	python3 -m experiments.five_arms
	python3 -I -B experiments/handoff/verify.py
	python3 -I -B experiments/agreement/verify.py
	python3 -m examples.minimal.judge
	python3 -m examples.minimal.reviewed_choice
	python3 -m examples.compact_report
	python3 -m examples.transfer_suite
	python3 -m examples.deploy_guard.interactions
	python3 -m task_aware.evaluate examples/minimal/read.json -- python3 -m examples.minimal.inspect_job
	python3 -m task_aware.evaluate examples/minimal/recovery.json -- python3 -m examples.minimal.export_job

.PHONY: ports
ports:
	python3 -m examples.ports.check

.PHONY: mcp-check
mcp-check:
	python3 -m examples.minimal.mcp_check
