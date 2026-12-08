.PHONY: test lint format install-antigravity-plugin

PLUGIN_DIR ?= $(HOME)/.gemini/config/plugins/plane

test:
	python3 -m unittest discover -s tests -v

lint:
	uv run --extra dev ruff check server tests

format:
	uv run --extra dev ruff format server tests

install-antigravity-plugin:
	mkdir -p "$(PLUGIN_DIR)"
	rm -rf "$(PLUGIN_DIR)/assets" "$(PLUGIN_DIR)/rules" "$(PLUGIN_DIR)/skills"
	cp -r plugin.json README.md assets rules skills "$(PLUGIN_DIR)/"
	@if [ ! -f "$(PLUGIN_DIR)/mcp_config.json" ]; then \
		cp mcp_config.json "$(PLUGIN_DIR)/mcp_config.json"; \
		echo "Copied mcp_config.json to $(PLUGIN_DIR)/mcp_config.json -- customize command and env as needed."; \
	fi
