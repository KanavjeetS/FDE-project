app_name = "ct_hooks"
app_title = "CT Hooks"
app_publisher = "P2P Control Tower contributors"
app_description = "Empty hook app for ERPNext (Phase 0). Write-back hooks arrive in Phase 2."
app_email = "noreply@example.invalid"
app_license = "AGPL-3.0"

# ERPNext must be installed first, so the hooks can attach to its doctypes later.
required_apps = ["erpnext"]

# The write guard (ADR-7, DESIGN section 7 step 4): refuses a guarded write by the service user
# that does not name an enabled person with the needed role in the X-CT-On-Behalf-Of header. Other
# callers pass. It is an auth hook, not a before_request hook: frappe runs before_request before
# validate_auth, so a request authenticated by API key is still a Guest there, and the guard would
# never see the service user. validate_auth runs the auth hooks after the key is checked.
auth_hooks = ["ct_hooks.guard.before_request"]

# The document layer (task S): whatever route reaches a document, a save, submit, cancel or delete
# that changes a guarded field needs the matching role. Purchase Invoice hold and release methods
# write with db_set, which runs no validate hook, so overrides.py guards them in the controller.
override_doctype_class = {"Purchase Invoice": "ct_hooks.overrides.CTPurchaseInvoice"}

doc_events = {
    "Purchase Order": {
        "before_insert": "ct_hooks.guard.before_insert",
        "validate": "ct_hooks.guard.validate",
        "before_update_after_submit": "ct_hooks.guard.validate",
        "before_submit": "ct_hooks.guard.before_submit",
        "before_cancel": "ct_hooks.guard.before_cancel",
        "on_trash": "ct_hooks.guard.on_trash",
    },
    "Purchase Invoice": {
        "validate": "ct_hooks.guard.validate",
        "before_update_after_submit": "ct_hooks.guard.validate",
        "before_submit": "ct_hooks.guard.before_submit",
        "before_cancel": "ct_hooks.guard.before_cancel",
    },
    "ToDo": {
        "validate": "ct_hooks.guard.validate",
        "before_update_after_submit": "ct_hooks.guard.validate",
        "on_trash": "ct_hooks.guard.on_trash",
    },
    "Communication": {
        "before_insert": "ct_hooks.guard.before_insert",
        "validate": "ct_hooks.guard.validate",
        "before_update_after_submit": "ct_hooks.guard.validate",
    },
}

# No scheduler events or fixtures yet.
