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
BUILD_VENV := .venv-build
STANDALONE_VENV := .venv-standalone
ARCH := $(shell uname -m | sed -e 's/^x86_64$$/amd64/' -e 's/^aarch64$$/arm64/')
STANDALONE ?= dist/rouseabout-linux-$(ARCH)
VERSION := $(shell cat .version)
CONTAINER ?= podman
# Distributions and suites of the podman harness (scripts/test_system.py).
DISTROS ?= ubuntu-26.04 debian-13
SUITES ?= pytest standalone installer
SYSTEM := $(foreach d,$(DISTROS),--distro $(d)) --container "$(CONTAINER)" --binary $(STANDALONE)

.PHONY: help venv lint test check actionlint standalone standalone-native package smoke-package test-system \
	test-system-pytest test-standalone test-installer system-images-clean clean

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
	$(VENV)/bin/ruff check $(if $(GITHUB_ACTIONS),--output-format=github) src tests scripts install.py

actionlint: ## lint the workflows (actionlint, pinned: scripts/ci_tools.py)
	"$$($(PY) -I scripts/ci_tools.py fetch actionlint)" -color

test: venv ## the tests of the Python code (the ones that start processes run in test-system)
	PYTHONSAFEPATH=1 $(VENV)/bin/pytest -q -p no:cacheprovider

check: lint test test-system ## everything CI checks but the release metadata

# In a container on an older glibc than every supported system (as CI's builds): one built against
# this machine's glibc may need a newer one than Debian 13 or Ubuntu 24.04 have.
standalone: ## build the standalone executable of this machine's architecture, in a container
	$(PY) -I scripts/test_system.py --build dist --container "$(CONTAINER)"

$(STANDALONE_VENV)/.installed: requirements/standalone.txt
	$(PY) -m venv $(STANDALONE_VENV)
	$(STANDALONE_VENV)/bin/pip install --quiet --disable-pip-version-check --require-hashes --only-binary :all: \
		-r requirements/standalone.txt
	touch $@

# CI's build, on its oldest runner image (Ubuntu 24.04, glibc 2.39): PY must be Python 3.14.
standalone-native: $(STANDALONE_VENV)/.installed ## build the standalone executable here, against this glibc
	$(STANDALONE_VENV)/bin/python -I scripts/build_standalone.py

$(BUILD_VENV)/.installed: requirements/build.txt
	$(PY) -m venv $(BUILD_VENV)
	$(BUILD_VENV)/bin/pip install --quiet --disable-pip-version-check --require-hashes --only-binary :all: \
		-r requirements/build.txt
	touch $@

# With the build backend alone (requirements/build.txt), into a folder of their own.
package: $(BUILD_VENV)/.installed ## build the wheel and the sdist that PyPI gets, into dist/python
	rm -rf dist/python
	$(BUILD_VENV)/bin/python -m hatchling build -d dist/python

smoke-package: package ## check the wheel and the sdist, rebuild the wheel from the sdist, run rouseabout mcp
	$(PY) -I scripts/smoke_package.py dist/python --build-python $(abspath $(BUILD_VENV)/bin/python)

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
