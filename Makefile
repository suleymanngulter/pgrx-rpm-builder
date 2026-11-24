IMAGE ?= pgrx-rpm-builder:latest
CONTAINER_ENGINE ?= $(shell command -v podman >/dev/null 2>&1 && echo podman || echo docker)
PROJECT_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
# Prefer a writable mock cache. Host /var/cache/mock is often root-owned and
# unusable from rootless Podman (PermissionError on bootstrap cache dirs).
ifeq ($(shell test -w /var/cache/mock && echo yes),yes)
MOCK_CACHE ?= /var/cache/mock
else
MOCK_CACHE ?= $(PROJECT_ROOT)/.cache/mock
endif

CONFIG ?= configs/postgresql_anonymizer.yaml
OUTDIR ?= out
WORKDIR ?= work
DRY_RUN ?=

ifeq ($(DRY_RUN),1)
DRY_RUN_FLAG := --dry-run
else
DRY_RUN_FLAG :=
endif

.PHONY: build-image doctor prepare test pipeline

build-image:
	$(CONTAINER_ENGINE) build -t $(IMAGE) -f docker/Containerfile $(PROJECT_ROOT)

doctor:
	mkdir -p $(MOCK_CACHE)
	$(CONTAINER_ENGINE) run --rm --privileged \
		-v $(PROJECT_ROOT):/workspace:Z \
		-v $(MOCK_CACHE):/var/cache/mock \
		-w /workspace \
		$(IMAGE) \
		pgrx-builder doctor

prepare:
	mkdir -p $(MOCK_CACHE) $(PROJECT_ROOT)/$(OUTDIR)
	$(CONTAINER_ENGINE) run --rm --privileged \
		-v $(PROJECT_ROOT):/workspace:Z \
		-v $(MOCK_CACHE):/var/cache/mock \
		-w /workspace \
		$(IMAGE) \
		pgrx-builder prepare --config $(CONFIG) --outdir $(OUTDIR)

test:
	@if python3 -c "import pytest" >/dev/null 2>&1; then \
		python3 -m pytest -q; \
	else \
		$(CONTAINER_ENGINE) run --rm \
			-v $(PROJECT_ROOT):/workspace:Z \
			-w /workspace \
			$(IMAGE) \
			python3 -m pytest -q; \
	fi

pipeline:
	mkdir -p $(MOCK_CACHE) $(PROJECT_ROOT)/$(WORKDIR)
	$(CONTAINER_ENGINE) run --rm --privileged \
		-e PYTHONUNBUFFERED=1 \
		-v $(PROJECT_ROOT):/workspace:Z \
		-v $(MOCK_CACHE):/var/cache/mock \
		-w /workspace \
		$(IMAGE) \
		pgrx-builder pipeline --config $(CONFIG) --workdir $(WORKDIR) $(DRY_RUN_FLAG)
