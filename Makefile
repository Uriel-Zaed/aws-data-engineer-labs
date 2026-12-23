.DEFAULT_GOAL := help
.PHONY: help setup test lint check demo plan up run down leftovers

PY := .venv/bin/python
# The pyenv version from .python-version if there is one, otherwise python3
PYTHON ?= $(shell pyenv which python 2>/dev/null || command -v python3)

help: ## Show the available commands
	@grep -E '^[a-z]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-11s %s\n", $$1, $$2}'

setup: ## Create .venv and install the dependencies
	$(PYTHON) -m venv .venv
	$(PY) -m pip install -q -e '.[dev]'

test: ## Run the unit tests (no AWS)
	$(PY) -m pytest -q

lint: ## Check Python and Terraform formatting
	.venv/bin/ruff check .
	.venv/bin/ruff format --check .
	terraform fmt -check -recursive projects

check: lint test ## Run lint and tests, then validate all Terraform (no AWS)
	./scripts/validate.sh

demo: ## Deploy, run and ALWAYS destroy one project: make demo P=04
	./scripts/lab.sh demo "$(P)"

plan: ## Preview what a project would create, without deploying: make plan P=04
	./scripts/lab.sh plan "$(P)"

up: ## Deploy one project and leave it running: make up P=04
	./scripts/lab.sh up "$(P)"

run: ## Run a project's demo against what is deployed: make run P=04
	./scripts/lab.sh run "$(P)"

down: ## Destroy one project: make down P=04
	./scripts/lab.sh down "$(P)"

leftovers: ## List AWS resources still tagged to this repo
	./scripts/leftovers.sh
