app_name = "ct_hooks"
app_title = "CT Hooks"
app_publisher = "P2P Control Tower contributors"
app_description = "Empty hook app for ERPNext (Phase 0). Write-back hooks arrive in Phase 2."
app_email = "noreply@example.invalid"
app_license = "AGPL-3.0"

# ERPNext must be installed first, so the hooks can attach to its doctypes later.
required_apps = ["erpnext"]

# The write guard (ADR-7, DESIGN section 7 step 4): refuses a guarded write by the service user
# that does not name an enabled person with the needed role in ct_on_behalf_of. Other callers pass.
# It is an auth hook, not a before_request hook: frappe runs before_request before validate_auth, so
# a request authenticated by API key is still a Guest there, and the guard would never see the
# service user. validate_auth runs the auth hooks after the key is checked.
auth_hooks = ["ct_hooks.guard.before_request"]

doc_events = {
    "Purchase Order": {"before_insert": "ct_hooks.guard.before_insert"},
    "Communication": {"before_insert": "ct_hooks.guard.before_insert"},
}

# No scheduler events or fixtures yet.
