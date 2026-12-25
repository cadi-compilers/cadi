PYTHON ?= python3

.PHONY: check test smoke

check:
	$(PYTHON) tools/check_repository.py

test:
	$(PYTHON) -m pytest tests adapters/a100/tests -q

smoke:
	$(PYTHON) -m compiler_agent --help
	$(PYTHON) tools/smoke_project.py
