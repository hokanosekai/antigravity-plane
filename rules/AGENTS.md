# Plane Integration Rules

- Prefer the `plane-mcp` MCP tools over shell `curl` calls when interacting with Plane.
- When multiple workspaces are configured and the target workspace or project is ambiguous, ask the user to clarify before creating, modifying, or moving work items.
- Always ask for explicit user confirmation before calling `delete_work_item` or issuing a `DELETE` request via `plane_api_request`.
- Include clickable markdown links (using the `url` returned by the tools, e.g. `[APP-42](https://...)`) when referencing Plane work items or projects.
- Never print, echo, log, or write `PLANE_API_KEY` or any API token into files or chat output.
