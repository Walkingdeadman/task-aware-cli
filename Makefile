.PHONY: test bench player snapshots

test:
	python3 -m unittest discover -s tests -v

bench:
	python3 examples/deploy_guard/benchmark.py

player:
	python3 -m examples.player

snapshots:
	python3 -m examples.snapshot_budget
