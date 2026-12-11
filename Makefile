# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
#
# On your machine: the tests of the Python code (make test) and the linter. Everything that starts
# real processes (the fake claude as servers and sessions, PIDs, signals, process tracking,
# systemd, the standalone executable, the installer) runs in the podman harness: make test-system.

SHELL := bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help
.DELETE_ON_ERROR:

PY ?= python3
VENV := .venv
ARCH := $(shell uname -m | sed -e 's/^x86_64$$/amd64/' -e 's/^aarch64$$/arm64/')
STANDALONE ?= dist/rouseabout-linux-$(ARCH)
VERSION := $(shell cat .version)
CONTAINER ?= podman
# Distributions and suites of the podman harness (scripts/test_system.py).
DISTROS ?= ubuntu-26.04 debian-13
SUITES ?= pytest standalone installer
SYSTEM := $(foreach d,$(DISTROS),--distro $(d)) --container "$(CONTAINER)" --binary $(STANDALONE)

.PHONY: help venv lint test check standalone smoke-package package test-system test-system-pytest \
	test-standalone test-installer system-images-clean clean

help: ## list the targets
	@grep -hE '^[a-zA-Z][a-zA-Z0-9_-]*:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-20s %s\n", $$1, $$2}'

# A stamp per environment: bin/python itself is a link to the system's Python.
$(VENV)/.installed: requirements/dev.txt
	$(PY) -m venv $(VENV)
	$(VENV)/bin/pip install --quiet --disable-pip-version-check --require-hashes --only-binary :all: \
		-r requirements/dev.txt
	$(VENV)/bin/pip install --quiet --disable-pip-version-check --no-build-isolation --no-deps -e .
	touch $@

venv: $(VENV)/.installed ## the development environment (exact versions, by hash)

lint: venv ## ruff
	$(VENV)/bin/ruff check src tests scripts install.py

test: venv ## the tests of the Python code (the ones that start processes run in test-system)
	PYTHONSAFEPATH=1 $(VENV)/bin/pytest -q -p no:cacheprovider

check: lint test test-system ## everything CI checks but the release metadata

# In a container on an older glibc than every supported system (as CI's builds): one built against
# this machine's glibc may need a newer one than Debian 13 or Ubuntu 24.04 have.
standalone: ## build the standalone executable of this machine's architecture, in a container
	$(PY) -I scripts/test_system.py --build dist --container "$(CONTAINER)"

package: venv ## build the wheel and the sdist into dist/
	$(VENV)/bin/python -m hatchling build -d dist

smoke-package: package ## check the wheel and the sdist, and run rouseabout mcp from the wheel
	$(PY) -I scripts/smoke_package.py dist --build-python $(abspath $(VENV)/bin/python)

# The harness needs the executable for its standalone and installer suites: built when missing
# (CI hands it over from its build job).
$(STANDALONE):
	$(MAKE) standalone

test-system: | $(STANDALONE) ## the podman harness: every suite on every distribution (DISTROS, SUITES)
	$(PY) -I scripts/test_system.py $(SYSTEM) $(foreach s,$(SUITES),--suite $(s))

test-system-pytest: ## the podman harness: the whole test suite with coverage (no executable needed)
	$(PY) -I scripts/test_system.py $(foreach d,$(DISTROS),--distro $(d)) --container "$(CONTAINER)" --suite pytest

test-standalone: | $(STANDALONE) ## the podman harness: the standalone executable and its user service
	$(PY) -I scripts/test_system.py $(SYSTEM) --suite standalone

test-installer: | $(STANDALONE) ## the podman harness: install.py end to end
	$(PY) -I scripts/test_system.py $(SYSTEM) --suite installer

system-images-clean: ## remove the harness's images (only these: the image store may be shared)
	-$(CONTAINER) rmi $(foreach d,$(DISTROS),localhost/rouseabout-system-test:$(d)) \
		localhost/rouseabout-build:py3.14-bookworm

clean: ## remove builds and caches of this checkout
	rm -rf build dist .cache
