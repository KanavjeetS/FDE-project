# API

Status: not built yet. This file describes the HTTP surfaces of the control tower as they arrive.

| Surface | Owner | Built in |
| --- | --- | --- |
| open-foundry GraphQL and REST (`http://localhost:4000`) | `platform/open-foundry` (our fork) | Phase 2 (pack `p2p`) |
| ERPNext REST (`http://localhost:8080/api`) | frappe_docker image plus `ct_hooks` | Phase 0 (ping, login); Phase 5 (write-back via `actions/`) |
| Workbench (React) | `web/` | Phase 6 |
| Assistant (read-only tools) | `assistant/` | Phase 7 |
| Knowledge-layer MCP server | `knowledge/` | Phase 8 |

Callers never write to ERPNext directly. Only `actions/` writes (ADR-7).
