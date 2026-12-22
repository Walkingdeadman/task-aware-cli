.PHONY: test bench

test:
	python3 -m unittest discover -s tests -v

bench:
	python3 examples/deploy_guard/benchmark.py
