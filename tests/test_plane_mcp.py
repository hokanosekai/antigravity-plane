import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

import plane_mcp  # noqa: E402


class FakePlaneClient(plane_mcp.PlaneClient):
    """In-memory mock of PlaneClient.request for deterministic unit testing."""

    def __init__(self, config: dict, routes: dict):
        super().__init__(config)
        self.routes = routes
        self.calls: list[tuple[str, str, dict | None, dict | None]] = []

    def request(self, method, path, params=None, payload=None, timeout=None):
        self.calls.append((method.upper(), path, params, payload))
        key = (method.upper(), path)
        if key not in self.routes:
            raise plane_mcp.PlaneAPIError(404, f"Not found: {method} {path}")
        handler = self.routes[key]
        if callable(handler):
            return handler(params, payload)
        if isinstance(handler, Exception):
            raise handler
        return handler


class TestConfigAndHelpers(unittest.TestCase):
    def test_default_cloud_urls(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["XDG_CONFIG_HOME"] = tmp
                cfg = plane_mcp.load_config()
                self.assertEqual(cfg["base_url"], "https://api.plane.so")
                self.assertEqual(cfg["web_url"], "https://app.plane.so")
                self.assertEqual(cfg["workspaces"], [])
                self.assertEqual(cfg["default_workspace"], "")

    def test_data_dir_config_and_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "base_url": "https://plane.example.com/",
                        "workspaces": ["alpha", "beta"],
                        "timeout": 45,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"PLANE_API_KEY": "tok-123"}, clear=True):
                cfg = plane_mcp.load_config(data_dir=tmp)
                self.assertEqual(cfg["base_url"], "https://plane.example.com")
                self.assertEqual(cfg["web_url"], "https://plane.example.com")
                self.assertEqual(cfg["api_key"], "tok-123")
                self.assertEqual(cfg["workspaces"], ["alpha", "beta"])
                self.assertEqual(cfg["timeout"], 45)
                self.assertEqual(cfg["config_file"], str(cfg_file))

            # Env overrides file config
            with mock.patch.dict(
                os.environ,
                {
                    "PLANE_BASE_URL": "https://override.example.com",
                    "PLANE_WORKSPACE_SLUG": "solo",
                    "PLANE_API_KEY": "tok-env",
                },
                clear=True,
            ):
                cfg = plane_mcp.load_config(data_dir=tmp)
                self.assertEqual(cfg["base_url"], "https://override.example.com")
                self.assertEqual(cfg["workspaces"], ["solo"])
                self.assertEqual(cfg["default_workspace"], "solo")

    def test_html_helpers(self):
        self.assertEqual(plane_mcp.to_html("Hello\nworld\n\nSecond <tag>"), "<p>Hello<br/>world</p><p>Second &lt;tag&gt;</p>")
        self.assertEqual(plane_mcp.to_html("<p>Already HTML</p>"), "<p>Already HTML</p>")
        self.assertEqual(plane_mcp.strip_html("<p>Line 1</p><p>Line &amp; 2</p>"), "Line 1\nLine & 2")


class TestPlaneTools(unittest.TestCase):
    def setUp(self):
        self.proj_id = "11111111-1111-1111-1111-111111111111"
        self.state_todo = "22222222-2222-2222-2222-222222222222"
        self.state_started = "33333333-3333-3333-3333-333333333333"
        self.label_bug = "44444444-4444-4444-4444-444444444444"
        self.user_id = "55555555-5555-5555-5555-555555555555"
        self.issue_id = "66666666-6666-6666-6666-666666666666"

        self.config = {
            "base_url": "https://plane.example.com",
            "web_url": "https://plane.example.com",
            "api_key": "test-key",
            "workspaces": ["alpha", "beta"],
            "default_workspace": "",
            "timeout": 15,
            "config_file": None,
        }
        self.routes = {
            ("GET", "/api/v1/users/me/"): {
                "id": self.user_id,
                "display_name": "alice",
                "email": "alice@example.com",
            },
            ("GET", "/api/v1/workspaces/alpha/projects/"): {
                "results": [{"id": self.proj_id, "identifier": "APP", "name": "App Core"}]
            },
            ("GET", "/api/v1/workspaces/beta/projects/"): {"results": []},
            ("GET", f"/api/v1/workspaces/alpha/projects/{self.proj_id}/states/"): {
                "results": [
                    {"id": self.state_todo, "name": "Todo", "slug": "todo", "group": "unstarted", "default": True},
                    {"id": self.state_started, "name": "In Progress", "slug": "in-progress", "group": "started", "default": False},
                ]
            },
            ("GET", f"/api/v1/workspaces/alpha/projects/{self.proj_id}/labels/"): {
                "results": [{"id": self.label_bug, "name": "bug", "color": "#ef4444"}]
            },
            ("GET", "/api/v1/workspaces/alpha/members/"): [
                {"id": self.user_id, "display_name": "alice", "email": "alice@example.com", "role": 20}
            ],
            ("GET", f"/api/v1/workspaces/alpha/projects/{self.proj_id}/work-items/"): {
                "results": [
                    {
                        "id": self.issue_id,
                        "sequence_id": 42,
                        "name": "Fix login timeout",
                        "description_html": "<p>Token expires early</p>",
                        "priority": "high",
                        "state": self.state_started,
                        "labels": [self.label_bug],
                        "assignees": [self.user_id],
                    }
                ]
            },
            ("GET", f"/api/v1/workspaces/alpha/projects/{self.proj_id}/work-items/{self.issue_id}/"): {
                "id": self.issue_id,
                "sequence_id": 42,
                "name": "Fix login timeout",
                "description_html": "<p>Token expires early</p>",
                "priority": "high",
                "state": self.state_started,
                "labels": [self.label_bug],
                "assignees": [self.user_id],
            },
            ("GET", f"/api/v1/workspaces/alpha/projects/{self.proj_id}/work-items/{self.issue_id}/comments/"): {
                "results": []
            },
            ("GET", f"/api/v1/workspaces/alpha/projects/{self.proj_id}/work-items/{self.issue_id}/links/"): {
                "results": []
            },
        }

    def test_list_workspaces(self):
        client = FakePlaneClient(self.config, self.routes)
        res = plane_mcp.handle_tool(client, "list_workspaces", {})
        self.assertEqual(res["user"]["display_name"], "alice")
        self.assertEqual(len(res["workspaces"]), 2)
        self.assertEqual(res["workspaces"][0]["project_count"], 1)

    def test_resolve_workspace_ambiguous(self):
        client = FakePlaneClient(self.config, self.routes)
        with self.assertRaises(ValueError):
            client.resolve_workspace(None)

    def test_get_work_item_by_key_ce_fallback(self):
        # Direct /work-items/APP-42/ is absent in routes (404), triggering CE scan fallback
        client = FakePlaneClient(self.config, self.routes)
        res = plane_mcp.handle_tool(client, "get_work_item", {"workspace": "alpha", "work_item": "APP-42"})
        self.assertEqual(res["key"], "APP-42")
        self.assertEqual(res["state"], "In Progress")
        self.assertEqual(res["labels"], ["bug"])
        self.assertEqual(res["assignees"], ["alice"])
        self.assertEqual(res["description_text"], "Token expires early")
        self.assertEqual(res["url"], f"https://plane.example.com/alpha/projects/{self.proj_id}/issues/{self.issue_id}")

    def test_list_work_items_filters(self):
        client = FakePlaneClient(self.config, self.routes)
        res = plane_mcp.handle_tool(
            client,
            "list_work_items",
            {"workspace": "alpha", "project": "app", "state_group": "started", "label": "bug", "search": "timeout"},
        )
        self.assertEqual(res["returned"], 1)
        self.assertEqual(res["work_items"][0]["key"], "APP-42")

        empty = plane_mcp.handle_tool(
            client,
            "list_work_items",
            {"workspace": "alpha", "project": "APP", "priority": "low"},
        )
        self.assertEqual(empty["returned"], 0)

    def test_search_work_items_ce_fallback(self):
        client = FakePlaneClient(self.config, self.routes)
        res = plane_mcp.handle_tool(client, "search_work_items", {"query": "login"})
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["results"][0]["key"], "APP-42")

    def test_create_work_item_resolves_names(self):
        captured = {}

        def on_create(params, payload):
            captured.update(payload)
            return {
                "id": self.issue_id,
                "sequence_id": 43,
                "name": payload["name"],
                "description_html": payload["description_html"],
                "priority": payload["priority"],
                "state": payload["state"],
                "labels": payload["labels"],
                "assignees": payload["assignees"],
            }

        self.routes[("POST", f"/api/v1/workspaces/alpha/projects/{self.proj_id}/work-items/")] = on_create
        client = FakePlaneClient(self.config, self.routes)
        res = plane_mcp.handle_tool(
            client,
            "create_work_item",
            {
                "workspace": "alpha",
                "project": "APP",
                "name": "Ship v0.1.0",
                "description": "Prepare release",
                "priority": "medium",
                "state": "In Progress",
                "labels": ["bug"],
                "assignees": ["alice@example.com"],
            },
        )
        self.assertEqual(captured["state"], self.state_started)
        self.assertEqual(captured["labels"], [self.label_bug])
        self.assertEqual(captured["assignees"], [self.user_id])
        self.assertEqual(captured["description_html"], "<p>Prepare release</p>")
        self.assertEqual(res["key"], "APP-43")

    def test_plane_api_request_rejects_non_api_v1_path(self):
        client = FakePlaneClient(self.config, self.routes)
        with self.assertRaises(ValueError):
            plane_mcp.handle_tool(client, "plane_api_request", {"method": "GET", "path": "/admin/"})

    def test_stdio_protocol_loop(self):
        client = FakePlaneClient(self.config, self.routes)
        requests = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "unknown/method"}),
            ]
        ) + "\n"
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(requests)), mock.patch.object(sys, "stdout", out):
            plane_mcp.run_stdio_server(client)

        lines = [json.loads(line) for line in out.getvalue().strip().splitlines()]
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(lines[1]["result"], {})
        self.assertEqual(len(lines[2]["result"]["tools"]), 29)
        self.assertEqual(lines[3]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
