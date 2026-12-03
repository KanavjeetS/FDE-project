app_name = "ct_hooks"
app_title = "CT Hooks"
app_publisher = "P2P Control Tower contributors"
app_description = "Empty hook app for ERPNext (Phase 0). Write-back hooks arrive in Phase 2."
app_email = "noreply@example.invalid"
app_license = "AGPL-3.0"

# ERPNext must be installed first, so the hooks can attach to its doctypes later.
required_apps = ["erpnext"]

# No doc_events, scheduler events or fixtures yet. Phase 2 adds them (ADR-7).
