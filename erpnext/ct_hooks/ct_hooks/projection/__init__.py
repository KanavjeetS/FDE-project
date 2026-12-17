"""Projection of the P2P scenario into ERPNext v16 (Phase 3, task 3.18 bootstrap; 3.19 projection).

`input` is pure Python (no frappe import) and runs on the host. `bootstrap`, `custom_fields` and
`masters` need frappe and run inside the backend container through `bench execute`.
"""
