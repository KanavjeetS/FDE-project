# ct_hooks

Empty Frappe app for ERPNext v16 in the P2P Control Tower stack.

- **Phase 0 (now):** no doc events, no patches, no custom doctypes. It proves the image layers an app on ERPNext and that `bench` lists it.
- **Phase 2:** adds the write-back hooks from ADR-7. ERPNext is written only through `actions/`, and the hooks enforce the same permission check a second time (DECISIONS ADR-7, consequence on defence in depth).

Layout (standard Frappe app):

| Path | Purpose |
| --- | --- |
| `pyproject.toml` | Build metadata (flit). No runtime dependencies: Frappe and ERPNext come from the bench. |
| `ct_hooks/hooks.py` | App metadata and `required_apps = ["erpnext"]`. No hook entries yet. |
| `ct_hooks/modules.txt` | Module list shown in the desk. Empty for now. |
| `ct_hooks/patches.txt` | Migration patches. Empty for now. |

Installed through `erpnext/Containerfile`, not `apps.json` (see `erpnext/README.md`).
