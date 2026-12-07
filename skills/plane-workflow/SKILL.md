---
name: plane-workflow
description: >-
  Use this skill when the user asks to inspect, search, triage, create, update,
  comment on, or organize projects, issues/work items, cycles, modules, or
  intake items in their Plane instance (self-hosted Community Edition or Plane Cloud).
---

# Plane Workflow

Use the `plane-mcp` MCP tools to interact with the user's configured Plane instance
(self-hosted Plane Community Edition or Plane Cloud).

## Workspace Discovery & Scoping

1. Call `list_workspaces` first when you don't yet know the configured instance URL,
   workspaces, or project identifiers.
2. If multiple workspaces are configured and the user doesn't specify one:
   - For **read-only** lookups (searching or summarizing), you may inspect all configured workspaces (`list_workspaces`, `search_work_items` without `workspace`).
   - For **write/mutation** actions (creating, updating, commenting, deleting), confirm which workspace and project to target unless it is unambiguous from the project identifier or conversation context.

## Ergonomic Shortcuts Supported by `plane-mcp`

- **Projects**: Pass a project's short identifier (e.g. `APP`), exact name, or UUID — no need to look up UUIDs manually.
- **Work items**: Pass a human-readable key like `APP-42` (auto-resolves project and UUID) or a UUID + `project`.
- **States, labels, assignees**: Pass human-readable names (e.g. `"In Progress"`, `"bug"`, display name, or email) or UUIDs; the server resolves them automatically.
- **Descriptions & comments**: Pass plain text (auto-wrapped into clean HTML paragraphs) or HTML directly.

## Common Workflows

### 1. Discover Workspaces & Projects
1. Call `list_workspaces` to see configured workspaces, project identifiers, and counts.
2. Call `get_project(workspace, project)` to retrieve workflow states, labels, and members in a single call before creating or triaging items.

### 2. Review or Triage Work Items
1. Call `list_work_items(workspace, project, state_group="started")` (or filter by `state`, `priority`, `assignee`, `label`, `search`).
2. Inspect full details, comments, and links with `get_work_item(workspace, work_item="APP-42")`.
3. Update fields with `update_work_item` and add notes with `add_comment`.

### 3. Create Well-Structured Work Items
1. Check valid states and labels with `get_project` if unsure.
2. Call `create_work_item` with a concise title, clear description (context + acceptance criteria), `priority`, `state`, and relevant `labels`.
3. Return the created work item key (e.g. `APP-43`) and clickable `url` from the response.

### 4. Cycles, Modules & Intake
- **Cycles (sprints)**: `list_cycles`, `create_cycle`, `list_cycle_work_items`, `add_work_items_to_cycle`.
- **Modules (epics/feature groups)**: `list_modules`, `create_module`, `list_module_work_items`, `add_work_items_to_module`.
- **Intake (triage queue)**: `list_intake_issues`, `create_intake_issue`.

## Plane Community Edition Notes

- On Plane Community Edition, public `/api/v1/` endpoints for `pages` and `work-item-types` are unavailable (HTTP 404). Stick to the supported work-item, project, state, label, cycle, module, comment, link, activity, and intake tools.
- For any additional `/api/v1/` endpoint not covered by a dedicated tool, use `plane_api_request`.
