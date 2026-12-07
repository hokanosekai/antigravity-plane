#!/usr/bin/env python3
"""
Universal Multi-Workspace Plane Community Edition & Cloud MCP Server (stdio, JSON-RPC 2.0).

Zero external runtime dependencies (Python 3.10+ standard library only).
Works both as an Antigravity plugin MCP server and as a standalone MCP server
for Claude Code, Claude Desktop, Cursor, or any MCP-compatible client.

Configuration resolution (highest precedence first):
  1. Environment variables:
       PLANE_BASE_URL          Plane API root URL (alias: PLANE_API_HOST_URL; default: https://api.plane.so)
       PLANE_WEB_URL           Optional web UI root URL (default: https://app.plane.so for Cloud, else PLANE_BASE_URL)
       PLANE_API_KEY           Plane Personal Access Token (X-Api-Key)
       PLANE_WORKSPACES        Comma-separated workspace slugs (e.g. "personal,work")
       PLANE_WORKSPACE_SLUG    Single workspace slug (alias for compatibility with official Plane docs)
       PLANE_DEFAULT_WORKSPACE Optional default workspace slug when omitted in tool calls
       PLANE_TIMEOUT           HTTP request timeout in seconds (default: 30)
       PLANE_CONFIG            Optional path to a JSON configuration file
  2. Config JSON file (first existing file):
       - --config <path> or $PLANE_CONFIG
       - <data-dir>/config.json (when --data-dir is passed, e.g. ${PLUGIN_DATA})
       - $XDG_CONFIG_HOME/antigravity-plane/config.json (or ~/.config/antigravity-plane/config.json)
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SERVER_NAME = "antigravity-plane-mcp"
SERVER_VERSION = "0.1.0"
DEFAULT_CLOUD_API_URL = "https://api.plane.so"
DEFAULT_CLOUD_WEB_URL = "https://app.plane.so"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
ISSUE_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)-(\d+)$")


def log(msg: str) -> None:
    sys.stderr.write(f"[{SERVER_NAME}] {msg}\n")
    sys.stderr.flush()


class PlaneAPIError(Exception):
    def __init__(self, status: int, message: str, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


def _parse_workspaces(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(w).strip() for w in value if str(w).strip()]
    if isinstance(value, str):
        return [w.strip() for w in value.split(",") if w.strip()]
    return []


def _candidate_config_paths(config_path: str | None = None, data_dir: str | None = None) -> list[Path]:
    paths: list[Path] = []
    explicit = config_path or os.environ.get("PLANE_CONFIG", "").strip()
    if explicit:
        paths.append(Path(explicit).expanduser())
    if data_dir:
        paths.append(Path(data_dir).expanduser() / "config.json")
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    xdg_base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    paths.append(xdg_base / "antigravity-plane" / "config.json")
    return paths


def load_config(config_path: str | None = None, data_dir: str | None = None) -> dict[str, Any]:
    file_cfg: dict[str, Any] = {}
    loaded_from: str | None = None
    for candidate in _candidate_config_paths(config_path=config_path, data_dir=data_dir):
        if candidate.is_file():
            try:
                raw = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    file_cfg = raw
                    loaded_from = str(candidate)
                    break
            except Exception as e:
                log(f"Warning: failed to parse config file {candidate}: {e}")

    env_base = (
        os.environ.get("PLANE_BASE_URL", "").strip()
        or os.environ.get("PLANE_API_HOST_URL", "").strip()
    )
    base_url = (env_base or str(file_cfg.get("base_url") or "") or DEFAULT_CLOUD_API_URL).rstrip("/")

    env_web = os.environ.get("PLANE_WEB_URL", "").strip()
    file_web = str(file_cfg.get("web_url") or "").strip()
    if env_web:
        web_url = env_web.rstrip("/")
    elif file_web:
        web_url = file_web.rstrip("/")
    elif base_url == DEFAULT_CLOUD_API_URL:
        web_url = DEFAULT_CLOUD_WEB_URL
    else:
        web_url = base_url

    api_key = os.environ.get("PLANE_API_KEY", "").strip() or str(file_cfg.get("api_key") or "").strip()

    env_ws = os.environ.get("PLANE_WORKSPACES", "").strip()
    env_single_ws = os.environ.get("PLANE_WORKSPACE_SLUG", "").strip()
    if env_ws:
        workspaces = _parse_workspaces(env_ws)
    elif env_single_ws:
        workspaces = [env_single_ws]
    else:
        workspaces = _parse_workspaces(file_cfg.get("workspaces"))
        if not workspaces and file_cfg.get("workspace_slug"):
            workspaces = _parse_workspaces(file_cfg.get("workspace_slug"))

    default_workspace = (
        os.environ.get("PLANE_DEFAULT_WORKSPACE", "").strip()
        or str(file_cfg.get("default_workspace") or "").strip()
    )
    if not default_workspace and len(workspaces) == 1:
        default_workspace = workspaces[0]

    timeout_raw = os.environ.get("PLANE_TIMEOUT", "").strip() or file_cfg.get("timeout", 30)
    try:
        timeout = max(5, int(timeout_raw))
    except (TypeError, ValueError):
        timeout = 30

    return {
        "base_url": base_url,
        "web_url": web_url,
        "api_key": api_key,
        "workspaces": workspaces,
        "default_workspace": default_workspace,
        "timeout": timeout,
        "config_file": loaded_from,
    }


class PlaneClient:
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        cfg = config if config is not None else load_config()
        self.base_url: str = cfg["base_url"]
        self.web_url: str = cfg["web_url"]
        self.api_key: str = cfg["api_key"]
        self.workspaces: list[str] = list(cfg["workspaces"])
        self.default_workspace: str = cfg["default_workspace"]
        self.timeout: int = int(cfg.get("timeout", 30))
        self.config_file: str | None = cfg.get("config_file")

        # Per-process caches for fast ergonomic name -> UUID resolution
        self._projects_cache: dict[str, list[dict[str, Any]]] = {}
        self._states_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._labels_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._members_cache: dict[str, list[dict[str, Any]]] = {}

    def _require_key(self) -> str:
        if not self.api_key:
            raise PlaneAPIError(
                401,
                "PLANE_API_KEY is not configured. Export PLANE_API_KEY in your environment "
                "or set 'api_key' in your antigravity-plane config.json.",
            )
        return self.api_key

    def resolve_workspace(self, workspace: str | None) -> str:
        ws = (workspace or "").strip()
        if ws:
            return ws
        if self.default_workspace:
            return self.default_workspace
        if len(self.workspaces) == 1:
            return self.workspaces[0]
        if self.workspaces:
            raise ValueError(
                f"Missing required 'workspace' parameter. Configured workspaces: {', '.join(self.workspaces)}"
            )
        raise ValueError(
            "Missing required 'workspace' parameter and no workspaces are configured. "
            "Pass 'workspace' explicitly or configure PLANE_WORKSPACES / config.json."
        )

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> Any:
        key = self._require_key()
        if not path.startswith("/"):
            path = "/" + path
        url = f"{self.base_url}{path}"
        if params:
            clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean_params:
                url += "?" + urllib.parse.urlencode(clean_params, doseq=True)

        headers = {
            "X-Api-Key": key,
            "Accept": "application/json",
            "User-Agent": f"{SERVER_NAME}/{SERVER_VERSION}",
        }
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                if not raw:
                    return {"ok": True, "status": resp.status}
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    return {"raw": raw}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            parsed: Any = err_body
            try:
                parsed = json.loads(err_body)
            except Exception:
                pass
            raise PlaneAPIError(
                e.code, f"Plane API {method.upper()} {path} failed ({e.code}): {err_body[:400]}", parsed
            )
        except urllib.error.URLError as e:
            raise PlaneAPIError(0, f"Could not reach {self.base_url}: {e.reason}")

    def _extract_results(self, data: Any) -> list[dict[str, Any]]:
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            return data["results"]
        if isinstance(data, list):
            return data
        return []

    def get_projects(self, workspace: str, refresh: bool = False) -> list[dict[str, Any]]:
        if refresh or workspace not in self._projects_cache:
            data = self.request("GET", f"/api/v1/workspaces/{workspace}/projects/", params={"per_page": 100})
            self._projects_cache[workspace] = self._extract_results(data)
        return self._projects_cache[workspace]

    def resolve_project(self, workspace: str, project: str) -> dict[str, Any]:
        p = (project or "").strip()
        if not p:
            raise ValueError("Missing required 'project' parameter (UUID, identifier like 'APP', or name).")
        for refresh in (False, True):
            projects = self.get_projects(workspace, refresh=refresh)
            for item in projects:
                if item.get("id") == p:
                    return item
            p_low = p.lower()
            for item in projects:
                if (item.get("identifier") or "").lower() == p_low:
                    return item
            for item in projects:
                if (item.get("name") or "").lower() == p_low:
                    return item
        available = [f"{pr.get('identifier')} ({pr.get('name')})" for pr in self._projects_cache.get(workspace, [])]
        raise ValueError(f"Project '{project}' not found in workspace '{workspace}'. Available: {', '.join(available)}")

    def get_states(self, workspace: str, project_id: str, refresh: bool = False) -> list[dict[str, Any]]:
        key = (workspace, project_id)
        if refresh or key not in self._states_cache:
            data = self.request(
                "GET",
                f"/api/v1/workspaces/{workspace}/projects/{project_id}/states/",
                params={"per_page": 100},
            )
            self._states_cache[key] = self._extract_results(data)
        return self._states_cache[key]

    def get_labels(self, workspace: str, project_id: str, refresh: bool = False) -> list[dict[str, Any]]:
        key = (workspace, project_id)
        if refresh or key not in self._labels_cache:
            data = self.request(
                "GET",
                f"/api/v1/workspaces/{workspace}/projects/{project_id}/labels/",
                params={"per_page": 100},
            )
            self._labels_cache[key] = self._extract_results(data)
        return self._labels_cache[key]

    def get_workspace_members(self, workspace: str, refresh: bool = False) -> list[dict[str, Any]]:
        if refresh or workspace not in self._members_cache:
            data = self.request("GET", f"/api/v1/workspaces/{workspace}/members/")
            self._members_cache[workspace] = self._extract_results(data)
        return self._members_cache[workspace]

    def resolve_state_id(self, workspace: str, project_id: str, state: str) -> str:
        s = state.strip()
        if UUID_RE.match(s):
            return s
        s_low = s.lower()
        for refresh in (False, True):
            for st in self.get_states(workspace, project_id, refresh=refresh):
                if (st.get("name") or "").lower() == s_low or (st.get("slug") or "").lower() == s_low:
                    return st["id"]
        names = [st.get("name") for st in self._states_cache.get((workspace, project_id), [])]
        raise ValueError(f"State '{state}' not found. Available states: {', '.join(str(n) for n in names)}")

    def resolve_label_ids(self, workspace: str, project_id: str, labels: list[str]) -> list[str]:
        out: list[str] = []
        cached = self.get_labels(workspace, project_id)
        for lbl in labels:
            s = lbl.strip()
            if UUID_RE.match(s):
                out.append(s)
                continue
            s_low = s.lower()
            found = next((x["id"] for x in cached if (x.get("name") or "").lower() == s_low), None)
            if not found:
                cached = self.get_labels(workspace, project_id, refresh=True)
                found = next((x["id"] for x in cached if (x.get("name") or "").lower() == s_low), None)
            if not found:
                names = [x.get("name") for x in cached]
                raise ValueError(f"Label '{lbl}' not found. Available labels: {', '.join(str(n) for n in names)}")
            out.append(found)
        return out

    def resolve_member_ids(self, workspace: str, members: list[str]) -> list[str]:
        out: list[str] = []
        cached = self.get_workspace_members(workspace)
        for m in members:
            s = m.strip()
            if UUID_RE.match(s):
                out.append(s)
                continue
            s_low = s.lower()
            found = None
            for refresh in (False, True):
                if refresh:
                    cached = self.get_workspace_members(workspace, refresh=True)
                for u in cached:
                    candidates = [
                        u.get("email") or "",
                        u.get("display_name") or "",
                        f"{u.get('first_name') or ''} {u.get('last_name') or ''}".strip(),
                    ]
                    if any(c.lower() == s_low for c in candidates if c):
                        found = u["id"]
                        break
                if found:
                    break
            if not found:
                avail = [f"{u.get('display_name')} <{u.get('email')}>" for u in cached]
                raise ValueError(f"Member '{m}' not found in workspace '{workspace}'. Available: {', '.join(avail)}")
            out.append(found)
        return out

    def resolve_work_item(
        self, workspace: str, work_item: str, project: str | None = None
    ) -> tuple[dict[str, Any], str]:
        """Return (project_dict, work_item_id). Accepts UUID (with project) or 'IDENT-123'."""
        ref = (work_item or "").strip()
        if not ref:
            raise ValueError("Missing required 'work_item' (UUID or key like 'APP-42').")

        if UUID_RE.match(ref):
            if not project:
                raise ValueError("When 'work_item' is a UUID, 'project' is also required.")
            proj = self.resolve_project(workspace, project)
            return proj, ref

        m = ISSUE_KEY_RE.match(ref)
        if m:
            ident, seq_str = m.group(1), m.group(2)
            seq = int(seq_str)
            proj = self.resolve_project(workspace, project or ident)
            # Try direct identifier endpoint first (supported on newer Plane versions)
            try:
                direct = self.request("GET", f"/api/v1/workspaces/{workspace}/work-items/{ident.upper()}-{seq}/")
                if isinstance(direct, dict) and direct.get("id"):
                    return proj, direct["id"]
            except PlaneAPIError:
                pass
            # Fallback: scan project work items by sequence_id (works on all Plane CE versions)
            cursor: str | None = None
            for _ in range(20):
                params: dict[str, Any] = {"per_page": 100}
                if cursor:
                    params["cursor"] = cursor
                page = self.request(
                    "GET",
                    f"/api/v1/workspaces/{workspace}/projects/{proj['id']}/work-items/",
                    params=params,
                )
                for item in self._extract_results(page):
                    if item.get("sequence_id") == seq:
                        return proj, item["id"]
                if isinstance(page, dict) and page.get("next_page_results") and page.get("next_cursor"):
                    cursor = page["next_cursor"]
                else:
                    break
            raise ValueError(f"Work item '{ref}' not found in workspace '{workspace}'.")

        raise ValueError(f"Invalid work_item '{work_item}'. Pass a UUID (with project) or a key like 'APP-42'.")

    def format_work_item(
        self,
        workspace: str,
        proj: dict[str, Any],
        item: dict[str, Any],
        states_map: dict[str, dict[str, Any]] | None = None,
        labels_map: dict[str, str] | None = None,
        members_map: dict[str, str] | None = None,
        include_description: bool = True,
    ) -> dict[str, Any]:
        ident = proj.get("identifier", "")
        seq = item.get("sequence_id")
        key = f"{ident}-{seq}" if ident and seq is not None else item.get("id")
        state_id = item.get("state")
        if isinstance(state_id, dict):
            state_name = state_id.get("name")
            state_group = state_id.get("group")
            state_id = state_id.get("id")
        else:
            st = (states_map or {}).get(state_id or "", {})
            state_name = st.get("name")
            state_group = st.get("group")

        raw_labels = item.get("labels") or []
        label_names = []
        for lb in raw_labels:
            if isinstance(lb, dict):
                label_names.append(lb.get("name") or lb.get("id"))
            else:
                label_names.append((labels_map or {}).get(lb, lb))

        raw_assignees = item.get("assignees") or []
        assignee_names = []
        for a in raw_assignees:
            if isinstance(a, dict):
                assignee_names.append(a.get("display_name") or a.get("email") or a.get("id"))
            else:
                assignee_names.append((members_map or {}).get(a, a))

        out: dict[str, Any] = {
            "key": key,
            "id": item.get("id"),
            "workspace": workspace,
            "project": ident,
            "project_id": proj.get("id"),
            "name": item.get("name"),
            "state": state_name or state_id,
            "state_group": state_group,
            "priority": item.get("priority"),
            "assignees": assignee_names,
            "labels": label_names,
            "start_date": item.get("start_date"),
            "target_date": item.get("target_date"),
            "parent": item.get("parent"),
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
            "url": f"{self.web_url}/{workspace}/projects/{proj.get('id')}/issues/{item.get('id')}",
        }
        if include_description:
            desc_html = item.get("description_html") or ""
            out["description_html"] = desc_html
            if desc_html:
                out["description_text"] = strip_html(desc_html)
        return out


def strip_html(raw_html: str) -> str:
    text = re.sub(r"<\s*br\s*/?>", "\n", raw_html, flags=re.I)
    text = re.sub(r"</\s*(p|div|li|h[1-6]|tr)\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def to_html(text: str) -> str:
    if not text:
        return ""
    if re.search(r"<(p|div|ul|ol|li|h[1-6]|pre|code|br|blockquote|table)\b", text, re.I):
        return text
    paragraphs = [p.strip() for p in text.strip().split("\n\n") if p.strip()]
    return "".join(f"<p>{html.escape(p).replace(chr(10), '<br/>')}</p>" for p in paragraphs)


def ws_prop(client: PlaneClient) -> dict[str, Any]:
    if client.workspaces:
        desc = f"Workspace slug (configured: {', '.join(client.workspaces)})."
    else:
        desc = "Workspace slug from your Plane URL (e.g. 'my-team')."
    if client.default_workspace:
        desc += f" Defaults to '{client.default_workspace}'."
    return {"type": "string", "description": desc}


def build_tools(client: PlaneClient) -> list[dict[str, Any]]:
    ws = ws_prop(client)
    proj = {
        "type": "string",
        "description": "Project UUID, short identifier (e.g. 'APP'), or exact project name.",
    }
    req_ws = [] if client.default_workspace else ["workspace"]
    return [
        {
            "name": "list_workspaces",
            "description": "List configured Plane workspaces, verify API connectivity, and inspect the authenticated user.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "list_projects",
            "description": "List all projects in a Plane workspace.",
            "inputSchema": {
                "type": "object",
                "properties": {"workspace": ws},
                "required": req_ws,
            },
        },
        {
            "name": "get_project",
            "description": "Get details for a project, including its states, labels, and members.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "include_metadata": {
                        "type": "boolean",
                        "description": "Include states, labels, and members (default: true).",
                    },
                },
                "required": req_ws + ["project"],
            },
        },
        {
            "name": "create_project",
            "description": "Create a new project in a Plane workspace.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "name": {"type": "string", "description": "Project display name."},
                    "identifier": {"type": "string", "description": "Short uppercase project key (e.g. 'APP', max 12 chars)."},
                    "description": {"type": "string", "description": "Optional project description."},
                    "network": {
                        "type": "integer",
                        "description": "Visibility: 0 = secret/private, 2 = public within workspace (default: 2).",
                    },
                },
                "required": req_ws + ["name", "identifier"],
            },
        },
        {
            "name": "list_members",
            "description": "List members of a workspace (or of a specific project if 'project' is provided).",
            "inputSchema": {
                "type": "object",
                "properties": {"workspace": ws, "project": proj},
                "required": req_ws,
            },
        },
        {
            "name": "list_states",
            "description": "List workflow states (backlog, unstarted, started, completed, cancelled) for a project.",
            "inputSchema": {
                "type": "object",
                "properties": {"workspace": ws, "project": proj},
                "required": req_ws + ["project"],
            },
        },
        {
            "name": "list_labels",
            "description": "List labels for a project.",
            "inputSchema": {
                "type": "object",
                "properties": {"workspace": ws, "project": proj},
                "required": req_ws + ["project"],
            },
        },
        {
            "name": "create_label",
            "description": "Create a new label in a project.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "name": {"type": "string", "description": "Label name."},
                    "color": {"type": "string", "description": "Hex color (e.g. '#3b82f6')."},
                    "description": {"type": "string", "description": "Optional description."},
                },
                "required": req_ws + ["project", "name"],
            },
        },
        {
            "name": "list_work_items",
            "description": "List work items (issues) in a project with optional filters by state, state_group, priority, assignee, label, or text search.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "state": {"type": "string", "description": "Filter by state name or UUID."},
                    "state_group": {
                        "type": "string",
                        "enum": ["backlog", "unstarted", "started", "completed", "cancelled"],
                        "description": "Filter by state group.",
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["urgent", "high", "medium", "low", "none"],
                        "description": "Filter by priority.",
                    },
                    "assignee": {"type": "string", "description": "Filter by assignee display name, email, or UUID."},
                    "label": {"type": "string", "description": "Filter by label name or UUID."},
                    "search": {"type": "string", "description": "Case-insensitive substring match against title or description."},
                    "include_description": {"type": "boolean", "description": "Include descriptions in output (default: false)."},
                    "limit": {"type": "integer", "description": "Maximum items to return (default: 50, max: 200)."},
                },
                "required": req_ws + ["project"],
            },
        },
        {
            "name": "search_work_items",
            "description": "Search work items across a workspace (or all configured workspaces if 'workspace' is omitted).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search text to match in work item title or description."},
                    "workspace": ws,
                    "limit": {"type": "integer", "description": "Max matches per workspace (default: 30)."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "get_work_item",
            "description": "Get full details of a work item by key (e.g. 'APP-42') or UUID, optionally including comments and links.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "work_item": {"type": "string", "description": "Work item key like 'APP-42' or UUID."},
                    "project": proj,
                    "include_comments": {"type": "boolean", "description": "Include comments (default: true)."},
                    "include_links": {"type": "boolean", "description": "Include links (default: true)."},
                },
                "required": req_ws + ["work_item"],
            },
        },
        {
            "name": "create_work_item",
            "description": "Create a new work item (issue) in a project. Accepts human-readable state, label, and assignee names or UUIDs.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "name": {"type": "string", "description": "Work item title."},
                    "description": {"type": "string", "description": "Plain text or HTML description."},
                    "priority": {
                        "type": "string",
                        "enum": ["urgent", "high", "medium", "low", "none"],
                        "description": "Priority level (default: 'none').",
                    },
                    "state": {"type": "string", "description": "State name (e.g. 'Todo', 'In Progress') or UUID."},
                    "assignees": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of assignee display names, emails, or UUIDs.",
                    },
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of label names or UUIDs.",
                    },
                    "start_date": {"type": "string", "description": "Start date (YYYY-MM-DD)."},
                    "target_date": {"type": "string", "description": "Target/due date (YYYY-MM-DD)."},
                    "parent": {"type": "string", "description": "Optional parent work item UUID or key like 'APP-10'."},
                },
                "required": req_ws + ["project", "name"],
            },
        },
        {
            "name": "update_work_item",
            "description": "Update fields on an existing work item by key (e.g. 'APP-42') or UUID.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "work_item": {"type": "string", "description": "Work item key like 'APP-42' or UUID."},
                    "project": proj,
                    "name": {"type": "string", "description": "New title."},
                    "description": {"type": "string", "description": "New plain text or HTML description."},
                    "priority": {
                        "type": "string",
                        "enum": ["urgent", "high", "medium", "low", "none"],
                    },
                    "state": {"type": "string", "description": "New state name or UUID."},
                    "assignees": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Full list of assignees (names, emails, or UUIDs).",
                    },
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Full list of labels (names or UUIDs).",
                    },
                    "start_date": {"type": ["string", "null"], "description": "YYYY-MM-DD or null to clear."},
                    "target_date": {"type": ["string", "null"], "description": "YYYY-MM-DD or null to clear."},
                    "parent": {"type": ["string", "null"], "description": "Parent work item key/UUID or null to clear."},
                },
                "required": req_ws + ["work_item"],
            },
        },
        {
            "name": "delete_work_item",
            "description": "Delete a work item permanently by key (e.g. 'APP-42') or UUID.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "work_item": {"type": "string", "description": "Work item key like 'APP-42' or UUID."},
                    "project": proj,
                },
                "required": req_ws + ["work_item"],
            },
        },
        {
            "name": "list_comments",
            "description": "List comments on a work item.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "work_item": {"type": "string", "description": "Work item key like 'APP-42' or UUID."},
                    "project": proj,
                },
                "required": req_ws + ["work_item"],
            },
        },
        {
            "name": "add_comment",
            "description": "Add a comment to a work item.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "work_item": {"type": "string", "description": "Work item key like 'APP-42' or UUID."},
                    "project": proj,
                    "comment": {"type": "string", "description": "Comment text (plain text or HTML)."},
                    "access": {
                        "type": "string",
                        "enum": ["INTERNAL", "EXTERNAL"],
                        "description": "Comment visibility (default: INTERNAL).",
                    },
                },
                "required": req_ws + ["work_item", "comment"],
            },
        },
        {
            "name": "add_link",
            "description": "Attach a URL link to a work item.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "work_item": {"type": "string", "description": "Work item key like 'APP-42' or UUID."},
                    "project": proj,
                    "url": {"type": "string", "description": "URL to attach."},
                    "title": {"type": "string", "description": "Optional link title."},
                },
                "required": req_ws + ["work_item", "url"],
            },
        },
        {
            "name": "list_activities",
            "description": "List activity/audit log entries for a work item.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "work_item": {"type": "string", "description": "Work item key like 'APP-42' or UUID."},
                    "project": proj,
                },
                "required": req_ws + ["work_item"],
            },
        },
        {
            "name": "list_cycles",
            "description": "List cycles (sprints) in a project.",
            "inputSchema": {
                "type": "object",
                "properties": {"workspace": ws, "project": proj},
                "required": req_ws + ["project"],
            },
        },
        {
            "name": "create_cycle",
            "description": "Create a new cycle (sprint) in a project.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "name": {"type": "string", "description": "Cycle name."},
                    "description": {"type": "string"},
                    "start_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "owned_by": {"type": "string", "description": "Owner display name, email, or UUID (defaults to current user)."},
                },
                "required": req_ws + ["project", "name"],
            },
        },
        {
            "name": "list_cycle_work_items",
            "description": "List work items assigned to a cycle.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "cycle_id": {"type": "string", "description": "Cycle UUID."},
                },
                "required": req_ws + ["project", "cycle_id"],
            },
        },
        {
            "name": "add_work_items_to_cycle",
            "description": "Add one or more work items (by key or UUID) to a cycle.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "cycle_id": {"type": "string", "description": "Cycle UUID."},
                    "work_items": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Work item keys (e.g. 'APP-42') or UUIDs.",
                    },
                },
                "required": req_ws + ["project", "cycle_id", "work_items"],
            },
        },
        {
            "name": "list_modules",
            "description": "List modules (epics/feature groups) in a project.",
            "inputSchema": {
                "type": "object",
                "properties": {"workspace": ws, "project": proj},
                "required": req_ws + ["project"],
            },
        },
        {
            "name": "create_module",
            "description": "Create a new module in a project.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["backlog", "planned", "in-progress", "paused", "completed", "cancelled"],
                    },
                    "start_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "target_date": {"type": "string", "description": "YYYY-MM-DD"},
                },
                "required": req_ws + ["project", "name"],
            },
        },
        {
            "name": "list_module_work_items",
            "description": "List work items in a module.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "module_id": {"type": "string", "description": "Module UUID."},
                },
                "required": req_ws + ["project", "module_id"],
            },
        },
        {
            "name": "add_work_items_to_module",
            "description": "Add one or more work items (by key or UUID) to a module.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "module_id": {"type": "string", "description": "Module UUID."},
                    "work_items": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Work item keys (e.g. 'APP-42') or UUIDs.",
                    },
                },
                "required": req_ws + ["project", "module_id", "work_items"],
            },
        },
        {
            "name": "list_intake_issues",
            "description": "List intake (triage) issues in a project.",
            "inputSchema": {
                "type": "object",
                "properties": {"workspace": ws, "project": proj},
                "required": req_ws + ["project"],
            },
        },
        {
            "name": "create_intake_issue",
            "description": "Submit a new issue to a project's intake (triage) queue.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": ws,
                    "project": proj,
                    "name": {"type": "string", "description": "Issue title."},
                    "description": {"type": "string", "description": "Plain text or HTML description."},
                    "priority": {
                        "type": "string",
                        "enum": ["urgent", "high", "medium", "low", "none"],
                    },
                },
                "required": req_ws + ["project", "name"],
            },
        },
        {
            "name": "plane_api_request",
            "description": "Execute a raw authenticated request against any /api/v1/ endpoint on the configured Plane instance.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "method": {"type": "string", "enum": ["GET", "POST", "PATCH", "PUT", "DELETE"]},
                    "path": {"type": "string", "description": "Path starting with /api/v1/"},
                    "params": {"type": "object", "description": "Optional query parameters."},
                    "body": {"type": "object", "description": "Optional JSON request body."},
                },
                "required": ["method", "path"],
            },
        },
    ]


def handle_tool(client: PlaneClient, name: str, args: dict[str, Any]) -> Any:
    if name == "list_workspaces":
        me = client.request("GET", "/api/v1/users/me/")
        ws_summary = []
        for ws in client.workspaces:
            try:
                projs = client.get_projects(ws, refresh=True)
                ws_summary.append(
                    {
                        "slug": ws,
                        "url": f"{client.web_url}/{ws}",
                        "project_count": len(projs),
                        "projects": [
                            {"identifier": p.get("identifier"), "name": p.get("name"), "id": p.get("id")}
                            for p in projs
                        ],
                    }
                )
            except Exception as e:
                ws_summary.append({"slug": ws, "error": str(e)})
        out: dict[str, Any] = {
            "base_url": client.base_url,
            "web_url": client.web_url,
            "config_file": client.config_file,
            "user": {
                "id": me.get("id"),
                "display_name": me.get("display_name"),
                "email": me.get("email"),
            },
            "workspaces": ws_summary,
        }
        if not client.workspaces:
            out["note"] = (
                "No workspaces are preconfigured. Set PLANE_WORKSPACES (or PLANE_WORKSPACE_SLUG) "
                "or add 'workspaces' to config.json, or pass 'workspace' explicitly to any tool."
            )
        return out

    if name == "list_projects":
        ws = client.resolve_workspace(args.get("workspace"))
        projs = client.get_projects(ws, refresh=True)
        return {
            "workspace": ws,
            "count": len(projs),
            "projects": [
                {
                    "id": p.get("id"),
                    "identifier": p.get("identifier"),
                    "name": p.get("name"),
                    "description": p.get("description"),
                    "total_members": p.get("total_members"),
                    "total_cycles": p.get("total_cycles"),
                    "total_modules": p.get("total_modules"),
                    "url": f"{client.web_url}/{ws}/projects/{p.get('id')}/issues",
                }
                for p in projs
            ],
        }

    if name == "get_project":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        out: dict[str, Any] = {
            "workspace": ws,
            "id": proj.get("id"),
            "identifier": proj.get("identifier"),
            "name": proj.get("name"),
            "description": proj.get("description"),
            "network": proj.get("network"),
            "total_members": proj.get("total_members"),
            "total_cycles": proj.get("total_cycles"),
            "total_modules": proj.get("total_modules"),
            "url": f"{client.web_url}/{ws}/projects/{proj.get('id')}/issues",
        }
        if args.get("include_metadata", True):
            states = client.get_states(ws, proj["id"], refresh=True)
            labels = client.get_labels(ws, proj["id"], refresh=True)
            members = client._extract_results(
                client.request("GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/members/")
            )
            out["states"] = [
                {"id": s.get("id"), "name": s.get("name"), "group": s.get("group"), "default": s.get("default")}
                for s in states
            ]
            out["labels"] = [{"id": l.get("id"), "name": l.get("name"), "color": l.get("color")} for l in labels]
            out["members"] = [
                {"id": m.get("id"), "display_name": m.get("display_name"), "email": m.get("email")}
                for m in members
            ]
        return out

    if name == "create_project":
        ws = client.resolve_workspace(args.get("workspace"))
        body: dict[str, Any] = {
            "name": args["name"],
            "identifier": args["identifier"].upper(),
            "network": args.get("network", 2),
        }
        if args.get("description"):
            body["description"] = args["description"]
        res = client.request("POST", f"/api/v1/workspaces/{ws}/projects/", payload=body)
        client._projects_cache.pop(ws, None)
        return res

    if name == "list_members":
        ws = client.resolve_workspace(args.get("workspace"))
        if args.get("project"):
            proj = client.resolve_project(ws, args["project"])
            data = client.request("GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/members/")
            members = client._extract_results(data)
        else:
            members = client.get_workspace_members(ws, refresh=True)
        return [
            {
                "id": m.get("id"),
                "display_name": m.get("display_name"),
                "first_name": m.get("first_name"),
                "last_name": m.get("last_name"),
                "email": m.get("email"),
                "role": m.get("role"),
            }
            for m in members
        ]

    if name == "list_states":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        states = client.get_states(ws, proj["id"], refresh=True)
        return [
            {
                "id": s.get("id"),
                "name": s.get("name"),
                "group": s.get("group"),
                "color": s.get("color"),
                "sequence": s.get("sequence"),
                "default": s.get("default"),
            }
            for s in states
        ]

    if name == "list_labels":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        labels = client.get_labels(ws, proj["id"], refresh=True)
        return [
            {"id": l.get("id"), "name": l.get("name"), "color": l.get("color"), "description": l.get("description")}
            for l in labels
        ]

    if name == "create_label":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        body: dict[str, Any] = {"name": args["name"]}
        if args.get("color"):
            body["color"] = args["color"]
        if args.get("description"):
            body["description"] = args["description"]
        res = client.request("POST", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/labels/", payload=body)
        client._labels_cache.pop((ws, proj["id"]), None)
        return res

    if name == "list_work_items":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        limit = max(1, min(int(args.get("limit", 50)), 200))
        include_desc = bool(args.get("include_description", False))

        states = client.get_states(ws, proj["id"])
        states_map = {s["id"]: s for s in states}
        labels = client.get_labels(ws, proj["id"])
        labels_map = {l["id"]: l.get("name", l["id"]) for l in labels}
        members = client.get_workspace_members(ws)
        members_map = {m["id"]: m.get("display_name") or m.get("email") or m["id"] for m in members}

        state_filter = client.resolve_state_id(ws, proj["id"], args["state"]) if args.get("state") else None
        label_filter = client.resolve_label_ids(ws, proj["id"], [args["label"]])[0] if args.get("label") else None
        assignee_filter = client.resolve_member_ids(ws, [args["assignee"]])[0] if args.get("assignee") else None
        state_group_filter = (args.get("state_group") or "").lower() or None
        priority_filter = (args.get("priority") or "").lower() or None
        search_q = (args.get("search") or "").lower().strip()

        matched: list[dict[str, Any]] = []
        cursor: str | None = None
        total_scanned = 0
        for _ in range(15):
            params: dict[str, Any] = {"per_page": 100}
            if cursor:
                params["cursor"] = cursor
            page = client.request(
                "GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/", params=params
            )
            batch = client._extract_results(page)
            total_scanned += len(batch)
            for item in batch:
                st_id = item["state"]["id"] if isinstance(item.get("state"), dict) else item.get("state")
                if state_filter and st_id != state_filter:
                    continue
                if state_group_filter:
                    st_grp = (states_map.get(st_id or "", {}).get("group") or "").lower()
                    if st_grp != state_group_filter:
                        continue
                if priority_filter and (item.get("priority") or "none").lower() != priority_filter:
                    continue
                if label_filter:
                    item_labels = [
                        (lb["id"] if isinstance(lb, dict) else lb) for lb in (item.get("labels") or [])
                    ]
                    if label_filter not in item_labels:
                        continue
                if assignee_filter:
                    item_assignees = [
                        (a["id"] if isinstance(a, dict) else a) for a in (item.get("assignees") or [])
                    ]
                    if assignee_filter not in item_assignees:
                        continue
                if search_q:
                    haystack = (
                        (item.get("name") or "") + "\n" + strip_html(item.get("description_html") or "")
                    ).lower()
                    if search_q not in haystack:
                        continue
                matched.append(
                    client.format_work_item(
                        ws, proj, item, states_map, labels_map, members_map, include_description=include_desc
                    )
                )
                if len(matched) >= limit:
                    break
            if len(matched) >= limit:
                break
            if isinstance(page, dict) and page.get("next_page_results") and page.get("next_cursor"):
                cursor = page["next_cursor"]
            else:
                break

        return {
            "workspace": ws,
            "project": proj.get("identifier"),
            "returned": len(matched),
            "scanned": total_scanned,
            "work_items": matched,
        }

    if name == "search_work_items":
        query = (args.get("query") or "").strip()
        if not query:
            raise ValueError("Missing required 'query'.")
        limit = max(1, min(int(args.get("limit", 30)), 100))
        target_workspaces = [args["workspace"].strip()] if args.get("workspace") else list(client.workspaces)
        if not target_workspaces:
            raise ValueError(
                "No workspaces configured. Pass 'workspace' explicitly or configure PLANE_WORKSPACES / config.json."
            )
        q_low = query.lower()
        results: list[dict[str, Any]] = []
        for ws in target_workspaces:
            ws_hits = 0
            server_ok = False
            try:
                sdata = client.request(
                    "GET", f"/api/v1/workspaces/{ws}/work-items/search/", params={"search": query}
                )
                items = client._extract_results(sdata)
                if isinstance(sdata, dict) and "issues" in sdata and isinstance(sdata["issues"], list):
                    items = sdata["issues"]
                projs_by_id = {p["id"]: p for p in client.get_projects(ws)}
                for it in items[:limit]:
                    pid = it.get("project") or it.get("project_id")
                    proj = projs_by_id.get(pid, {"id": pid, "identifier": it.get("project__identifier", "")})
                    results.append(
                        {
                            "workspace": ws,
                            "key": f"{proj.get('identifier', '')}-{it.get('sequence_id')}"
                            if it.get("sequence_id") is not None
                            else it.get("id"),
                            "id": it.get("id"),
                            "project": proj.get("identifier"),
                            "name": it.get("name"),
                            "priority": it.get("priority"),
                            "url": f"{client.web_url}/{ws}/projects/{pid}/issues/{it.get('id')}",
                        }
                    )
                    ws_hits += 1
                server_ok = True
            except PlaneAPIError:
                server_ok = False

            if not server_ok:
                for proj in client.get_projects(ws):
                    if ws_hits >= limit:
                        break
                    states_map = {s["id"]: s for s in client.get_states(ws, proj["id"])}
                    labels_map = {l["id"]: l.get("name", l["id"]) for l in client.get_labels(ws, proj["id"])}
                    members_map = {
                        m["id"]: m.get("display_name") or m.get("email") or m["id"]
                        for m in client.get_workspace_members(ws)
                    }
                    page = client.request(
                        "GET",
                        f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/",
                        params={"per_page": 100},
                    )
                    for item in client._extract_results(page):
                        hay = ((item.get("name") or "") + "\n" + strip_html(item.get("description_html") or "")).lower()
                        if q_low in hay:
                            results.append(
                                client.format_work_item(
                                    ws, proj, item, states_map, labels_map, members_map, include_description=False
                                )
                            )
                            ws_hits += 1
                            if ws_hits >= limit:
                                break
        return {"query": query, "count": len(results), "results": results}

    if name == "get_work_item":
        ws = client.resolve_workspace(args.get("workspace"))
        proj, wid = client.resolve_work_item(ws, args["work_item"], args.get("project"))
        item = client.request("GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/")
        states_map = {s["id"]: s for s in client.get_states(ws, proj["id"])}
        labels_map = {l["id"]: l.get("name", l["id"]) for l in client.get_labels(ws, proj["id"])}
        members_map = {
            m["id"]: m.get("display_name") or m.get("email") or m["id"]
            for m in client.get_workspace_members(ws)
        }
        out = client.format_work_item(ws, proj, item, states_map, labels_map, members_map, include_description=True)
        if args.get("include_comments", True):
            cdata = client.request(
                "GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/comments/"
            )
            out["comments"] = [
                {
                    "id": c.get("id"),
                    "actor": members_map.get(c.get("actor", ""), c.get("actor")),
                    "created_at": c.get("created_at"),
                    "comment_text": strip_html(c.get("comment_html") or ""),
                    "access": c.get("access"),
                }
                for c in client._extract_results(cdata)
            ]
        if args.get("include_links", True):
            ldata = client.request(
                "GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/links/"
            )
            out["links"] = [
                {"id": lk.get("id"), "title": lk.get("title"), "url": lk.get("url")}
                for lk in client._extract_results(ldata)
            ]
        return out

    if name == "create_work_item":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        body: dict[str, Any] = {"name": args["name"]}
        if args.get("description") is not None:
            body["description_html"] = to_html(args["description"])
        if args.get("priority"):
            body["priority"] = args["priority"]
        if args.get("state"):
            body["state"] = client.resolve_state_id(ws, proj["id"], args["state"])
        if args.get("assignees"):
            body["assignees"] = client.resolve_member_ids(ws, args["assignees"])
        if args.get("labels"):
            body["labels"] = client.resolve_label_ids(ws, proj["id"], args["labels"])
        if args.get("start_date"):
            body["start_date"] = args["start_date"]
        if args.get("target_date"):
            body["target_date"] = args["target_date"]
        if args.get("parent"):
            _, parent_id = client.resolve_work_item(ws, args["parent"], proj["id"])
            body["parent"] = parent_id
        created = client.request(
            "POST", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/", payload=body
        )
        states_map = {s["id"]: s for s in client.get_states(ws, proj["id"])}
        labels_map = {l["id"]: l.get("name", l["id"]) for l in client.get_labels(ws, proj["id"])}
        members_map = {
            m["id"]: m.get("display_name") or m.get("email") or m["id"]
            for m in client.get_workspace_members(ws)
        }
        return client.format_work_item(ws, proj, created, states_map, labels_map, members_map)

    if name == "update_work_item":
        ws = client.resolve_workspace(args.get("workspace"))
        proj, wid = client.resolve_work_item(ws, args["work_item"], args.get("project"))
        body: dict[str, Any] = {}
        if "name" in args and args["name"] is not None:
            body["name"] = args["name"]
        if "description" in args and args["description"] is not None:
            body["description_html"] = to_html(args["description"])
        if "priority" in args and args["priority"] is not None:
            body["priority"] = args["priority"]
        if "state" in args and args["state"] is not None:
            body["state"] = client.resolve_state_id(ws, proj["id"], args["state"])
        if "assignees" in args and args["assignees"] is not None:
            body["assignees"] = client.resolve_member_ids(ws, args["assignees"])
        if "labels" in args and args["labels"] is not None:
            body["labels"] = client.resolve_label_ids(ws, proj["id"], args["labels"])
        if "start_date" in args:
            body["start_date"] = args["start_date"]
        if "target_date" in args:
            body["target_date"] = args["target_date"]
        if "parent" in args:
            if args["parent"] is None:
                body["parent"] = None
            else:
                _, parent_id = client.resolve_work_item(ws, args["parent"], proj["id"])
                body["parent"] = parent_id
        if not body:
            raise ValueError("No fields provided to update.")
        updated = client.request(
            "PATCH", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/", payload=body
        )
        states_map = {s["id"]: s for s in client.get_states(ws, proj["id"])}
        labels_map = {l["id"]: l.get("name", l["id"]) for l in client.get_labels(ws, proj["id"])}
        members_map = {
            m["id"]: m.get("display_name") or m.get("email") or m["id"]
            for m in client.get_workspace_members(ws)
        }
        return client.format_work_item(ws, proj, updated, states_map, labels_map, members_map)

    if name == "delete_work_item":
        ws = client.resolve_workspace(args.get("workspace"))
        proj, wid = client.resolve_work_item(ws, args["work_item"], args.get("project"))
        client.request("DELETE", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/")
        return {"deleted": True, "workspace": ws, "project": proj.get("identifier"), "id": wid}

    if name == "list_comments":
        ws = client.resolve_workspace(args.get("workspace"))
        proj, wid = client.resolve_work_item(ws, args["work_item"], args.get("project"))
        members_map = {
            m["id"]: m.get("display_name") or m.get("email") or m["id"]
            for m in client.get_workspace_members(ws)
        }
        cdata = client.request(
            "GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/comments/"
        )
        return [
            {
                "id": c.get("id"),
                "actor": members_map.get(c.get("actor", ""), c.get("actor")),
                "created_at": c.get("created_at"),
                "comment_text": strip_html(c.get("comment_html") or ""),
                "access": c.get("access"),
            }
            for c in client._extract_results(cdata)
        ]

    if name == "add_comment":
        ws = client.resolve_workspace(args.get("workspace"))
        proj, wid = client.resolve_work_item(ws, args["work_item"], args.get("project"))
        body = {
            "comment_html": to_html(args["comment"]),
            "access": args.get("access", "INTERNAL"),
        }
        return client.request(
            "POST", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/comments/", payload=body
        )

    if name == "add_link":
        ws = client.resolve_workspace(args.get("workspace"))
        proj, wid = client.resolve_work_item(ws, args["work_item"], args.get("project"))
        body: dict[str, Any] = {"url": args["url"]}
        if args.get("title"):
            body["title"] = args["title"]
        return client.request(
            "POST", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/links/", payload=body
        )

    if name == "list_activities":
        ws = client.resolve_workspace(args.get("workspace"))
        proj, wid = client.resolve_work_item(ws, args["work_item"], args.get("project"))
        adata = client.request(
            "GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/work-items/{wid}/activities/"
        )
        return [
            {
                "id": a.get("id"),
                "created_at": a.get("created_at"),
                "verb": a.get("verb"),
                "field": a.get("field"),
                "old_value": a.get("old_value"),
                "new_value": a.get("new_value"),
                "comment": a.get("comment"),
            }
            for a in client._extract_results(adata)
        ]

    if name == "list_cycles":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        data = client.request("GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/cycles/")
        return client._extract_results(data)

    if name == "create_cycle":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        body: dict[str, Any] = {"name": args["name"], "project_id": proj["id"]}
        if args.get("description"):
            body["description"] = args["description"]
        if args.get("start_date"):
            body["start_date"] = args["start_date"]
        if args.get("end_date"):
            body["end_date"] = args["end_date"]
        if args.get("owned_by"):
            body["owned_by"] = client.resolve_member_ids(ws, [args["owned_by"]])[0]
        else:
            me = client.request("GET", "/api/v1/users/me/")
            if me.get("id"):
                body["owned_by"] = me["id"]
        return client.request("POST", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/cycles/", payload=body)

    if name == "list_cycle_work_items":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        cid = args["cycle_id"]
        data = client.request(
            "GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/cycles/{cid}/cycle-issues/"
        )
        states_map = {s["id"]: s for s in client.get_states(ws, proj["id"])}
        labels_map = {l["id"]: l.get("name", l["id"]) for l in client.get_labels(ws, proj["id"])}
        members_map = {
            m["id"]: m.get("display_name") or m.get("email") or m["id"]
            for m in client.get_workspace_members(ws)
        }
        return [
            client.format_work_item(ws, proj, it, states_map, labels_map, members_map, include_description=False)
            for it in client._extract_results(data)
        ]

    if name == "add_work_items_to_cycle":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        cid = args["cycle_id"]
        ids = [client.resolve_work_item(ws, ref, proj["id"])[1] for ref in args["work_items"]]
        return client.request(
            "POST",
            f"/api/v1/workspaces/{ws}/projects/{proj['id']}/cycles/{cid}/cycle-issues/",
            payload={"issues": ids},
        )

    if name == "list_modules":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        data = client.request("GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/modules/")
        return client._extract_results(data)

    if name == "create_module":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        body: dict[str, Any] = {"name": args["name"]}
        for fld in ("description", "status", "start_date", "target_date"):
            if args.get(fld):
                body[fld] = args[fld]
        return client.request("POST", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/modules/", payload=body)

    if name == "list_module_work_items":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        mid = args["module_id"]
        data = client.request(
            "GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/modules/{mid}/module-issues/"
        )
        states_map = {s["id"]: s for s in client.get_states(ws, proj["id"])}
        labels_map = {l["id"]: l.get("name", l["id"]) for l in client.get_labels(ws, proj["id"])}
        members_map = {
            m["id"]: m.get("display_name") or m.get("email") or m["id"]
            for m in client.get_workspace_members(ws)
        }
        return [
            client.format_work_item(ws, proj, it, states_map, labels_map, members_map, include_description=False)
            for it in client._extract_results(data)
        ]

    if name == "add_work_items_to_module":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        mid = args["module_id"]
        ids = [client.resolve_work_item(ws, ref, proj["id"])[1] for ref in args["work_items"]]
        return client.request(
            "POST",
            f"/api/v1/workspaces/{ws}/projects/{proj['id']}/modules/{mid}/module-issues/",
            payload={"issues": ids},
        )

    if name == "list_intake_issues":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        data = client.request("GET", f"/api/v1/workspaces/{ws}/projects/{proj['id']}/intake-issues/")
        return client._extract_results(data)

    if name == "create_intake_issue":
        ws = client.resolve_workspace(args.get("workspace"))
        proj = client.resolve_project(ws, args["project"])
        issue_obj: dict[str, Any] = {"name": args["name"]}
        if args.get("description"):
            issue_obj["description_html"] = to_html(args["description"])
        if args.get("priority"):
            issue_obj["priority"] = args["priority"]
        return client.request(
            "POST",
            f"/api/v1/workspaces/{ws}/projects/{proj['id']}/intake-issues/",
            payload={"issue": issue_obj},
        )

    if name == "plane_api_request":
        path = args["path"]
        if not path.startswith("/api/v1/"):
            raise ValueError("Path must start with '/api/v1/'.")
        return client.request(
            args["method"],
            path,
            params=args.get("params"),
            payload=args.get("body"),
        )

    raise ValueError(f"Unknown tool: {name}")


def send_json(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def run_stdio_server(client: PlaneClient) -> None:
    tools = build_tools(client)

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            send_json({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {e}"}})
            continue

        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        # Notifications have no id and expect no response
        if req_id is None:
            continue

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            proto = client_proto if client_proto in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            send_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": proto,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    },
                }
            )
            continue

        if method == "ping":
            send_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
            continue

        if method == "tools/list":
            send_json({"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}})
            continue

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            try:
                result = handle_tool(client, tool_name, tool_args)
                send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(result, indent=2, ensure_ascii=False)}],
                            "isError": False,
                        },
                    }
                )
            except Exception as e:
                send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": f"Error: {e}"}],
                            "isError": True,
                        },
                    }
                )
            continue

        send_json(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="antigravity-plane-mcp",
        description="Zero-dependency multi-workspace Plane CE & Cloud MCP server (stdio).",
    )
    parser.add_argument("--config", help="Path to JSON config file (overrides default search paths).")
    parser.add_argument("--data-dir", help="Plugin data directory containing an optional config.json.")
    parser.add_argument("--check", action="store_true", help="Verify Plane connectivity and print workspace summary.")
    parser.add_argument("--version", action="version", version=f"{SERVER_NAME} {SERVER_VERSION}")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    cfg = load_config(config_path=args.config, data_dir=args.data_dir)
    client = PlaneClient(cfg)

    if args.check:
        try:
            summary = handle_tool(client, "list_workspaces", {})
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            return
        except Exception as e:
            sys.stderr.write(f"Connection check failed: {e}\n")
            sys.exit(1)

    run_stdio_server(client)


if __name__ == "__main__":
    main()
