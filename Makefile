# Everyday commands. `make check` is the gate CI runs.
.DEFAULT_GOAL := help
.PHONY: help lint format format-check typecheck test vcan-test compose-check check

help: ## List the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /: /'

lint: ## Lint
	uv run ruff check .

format: ## Rewrite files in the standard format
	uv run ruff format .

format-check: ## Fail if a file needs formatting
	uv run ruff format --check .

typecheck: ## Type-check the package
	uv run mypy gateway/src mock_coach

test: ## Run the tests this machine supports
	uv run pytest

vcan-test: ## Run the vcan0 tests (Linux; uses sudo if vcan0 is missing or down)
	ip link show vcan0 >/dev/null 2>&1 || { sudo modprobe vcan && sudo ip link add dev vcan0 type vcan; }
	ip link show up dev vcan0 | grep -q vcan0 || sudo ip link set vcan0 up
	CAMP_TENDER_REQUIRE_VCAN=1 uv run pytest -m vcan

compose-check: ## Validate the Compose configurations and refuse privileged services
	@set -e; for profile in "" "--profile can"; do \
		config="$$(docker compose $$profile config)"; \
		if printf '%s\n' "$$config" | grep -E '^ *privileged: *"?true'; then \
			echo "a service is privileged ($${profile:-default})" >&2; exit 1; \
		fi; \
		echo "ok: $${profile:-default}"; \
	done
	@docker compose -f mock_coach/docker-compose.yml config --quiet && echo "ok: mock coach"
	@docker compose -f mock_coach/docker-compose.https.yml config --quiet && echo "ok: mock HTTPS"

check: lint format-check typecheck test ## Everything a pull request needs
