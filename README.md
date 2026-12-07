# antigravity-plane

Zero-dependency, multi-workspace **Plane Community Edition & Plane Cloud** MCP server and native **Antigravity** plugin.

Built directly against Plane's `/api/v1/` REST API using only the Python 3.10+ standard library — instant startup, no external dependencies, no Cloud-only 404 crashes on self-hosted Community Edition, and seamless support for multiple workspaces in a single server.

## Features

- **Native Antigravity plugin**: ships `plugin.json`, portable `mcp_config.json` (`${PLUGIN_ROOT}` / `${PLUGIN_DATA}`), `plane-workflow` skill, always-on `AGENTS.md` rules, and a vector SVG icon.
- **Standalone MCP server**: also works with Claude Code, Claude Desktop, Cursor, or any MCP-compatible stdio client (`uvx` or `python3`).
- **Multi-workspace**: work across as many Plane workspaces as you want (`personal`, `work`, etc.) without spawning duplicate MCP servers.
- **Plane CE friendly**: targets verified `/api/v1/` routes with automatic fallbacks for work-item key lookups (`APP-42`) and workspace search when newer Cloud-only endpoints return `404`.
- **Ergonomic resolution**: pass human-readable project identifiers (`APP`), issue keys (`APP-42`), state names (`"In Progress"`), label names (`"bug"`), and member names/emails instead of raw UUIDs.
- **Zero runtime dependencies**: pure Python 3.10+ stdlib.

---

## Quick Start

### 1. Generate a Plane API Token

In your Plane instance, go to **Workspace Settings → API Tokens** (or your account settings) and create a Personal Access Token.

### 2. Install as an Antigravity Plugin

Clone (or symlink) this repository into Antigravity's global plugins directory:

```bash
git clone https://github.com/hokanosekai/antigravity-plane.git ~/.gemini/config/plugins/plane
```

Then configure your instance using **either** environment variables **or** a persistent per-plugin `config.json` (kept outside the repo so `git pull` never touches your settings):

**Option A — Environment variables (recommended for `PLANE_API_KEY`):**

```bash
export PLANE_BASE_URL="https://plane.example.com"   # omit for Plane Cloud (https://api.plane.so)
export PLANE_API_KEY="plane_api_..."
export PLANE_WORKSPACES="personal,work"             # or PLANE_WORKSPACE_SLUG="personal"
```

**Option B — Persistent config file (`~/.gemini/antigravity/plugin_data/plane/config.json`):**

```bash
mkdir -p ~/.gemini/antigravity/plugin_data/plane
cp ~/.gemini/config/plugins/plane/config.example.json ~/.gemini/antigravity/plugin_data/plane/config.json
```

```json
{
  "base_url": "https://plane.example.com",
  "workspaces": ["personal", "work"],
  "default_workspace": ""
}
```

> Keep `PLANE_API_KEY` in your shell environment rather than in `config.json` whenever possible. If you do store `"api_key"` in `config.json`, restrict permissions with `chmod 600`.

Verify connectivity anytime with:

```bash
python3 ~/.gemini/config/plugins/plane/server/plane_mcp.py --data-dir ~/.gemini/antigravity/plugin_data/plane --check
```

---

### 3. Use as a Standalone MCP Server (Claude Code / Claude Desktop / Cursor)

Via `uvx` directly from Git:

```json
{
  "mcpServers": {
    "plane": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/hokanosekai/antigravity-plane.git", "antigravity-plane-mcp"],
      "env": {
        "PLANE_BASE_URL": "https://plane.example.com",
        "PLANE_API_KEY": "plane_api_...",
        "PLANE_WORKSPACES": "personal,work"
      }
    }
  }
}
```

Or directly with `python3` from a local clone:

```json
{
  "mcpServers": {
    "plane": {
      "command": "python3",
      "args": ["/path/to/antigravity-plane/server/plane_mcp.py"],
      "env": {
        "PLANE_BASE_URL": "https://plane.example.com",
        "PLANE_API_KEY": "plane_api_...",
        "PLANE_WORKSPACES": "personal,work"
      }
    }
  }
}
```

---

## Configuration Reference

Settings are resolved in order (highest priority first):

1. **Environment variables**
2. **`--config <path>`** or **`$PLANE_CONFIG`**
3. **`<--data-dir>/config.json`** (Antigravity passes `--data-dir=${PLUGIN_DATA}` automatically)
4. **`$XDG_CONFIG_HOME/antigravity-plane/config.json`** (defaults to `~/.config/antigravity-plane/config.json`)

| Env Variable | `config.json` key | Default | Description |
| :--- | :--- | :--- | :--- |
| `PLANE_BASE_URL` *(or `PLANE_API_HOST_URL`)* | `base_url` | `https://api.plane.so` | Root URL of your Plane instance (no trailing `/`, no `/api/v1`). |
| `PLANE_WEB_URL` | `web_url` | `https://app.plane.so` (Cloud) or `base_url` | Base URL used for clickable links returned by tools. |
| `PLANE_API_KEY` | `api_key` | *(required)* | Plane Personal Access Token (`X-Api-Key`). |
| `PLANE_WORKSPACES` *(or `PLANE_WORKSPACE_SLUG`)* | `workspaces` | `[]` | Comma-separated (env) or JSON array (file) of workspace slugs. |
| `PLANE_DEFAULT_WORKSPACE` | `default_workspace` | Auto-set if 1 workspace | Default workspace when omitted in tool calls. |
| `PLANE_TIMEOUT` | `timeout` | `30` | HTTP request timeout in seconds (minimum 5). |

---

## Available Tools (29)

| Category | Tools |
| :--- | :--- |
| **Workspaces & Projects** | `list_workspaces`, `list_projects`, `get_project`, `create_project`, `list_members` |
| **States & Labels** | `list_states`, `list_labels`, `create_label` |
| **Work Items** | `list_work_items`, `search_work_items`, `get_work_item`, `create_work_item`, `update_work_item`, `delete_work_item` |
| **Collaboration** | `list_comments`, `add_comment`, `add_link`, `list_activities` |
| **Cycles (Sprints)** | `list_cycles`, `create_cycle`, `list_cycle_work_items`, `add_work_items_to_cycle` |
| **Modules (Epics)** | `list_modules`, `create_module`, `list_module_work_items`, `add_work_items_to_module` |
| **Intake (Triage)** | `list_intake_issues`, `create_intake_issue` |
| **Escape Hatch** | `plane_api_request` (any `/api/v1/` GET/POST/PATCH/PUT/DELETE endpoint) |

---

## Development & Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
