"""Purchase Invoice controller override: the hold and release methods run the guard first (task S).

frappe builds the Purchase Invoice controller from hooks.override_doctype_class. block_invoice,
unblock_invoice and change_release_date write the hold fields with db_set, so no validate hook
runs for them. Each override checks the guard for its operation before ERPNext's method. The check
is the same one the document layer runs: the service user needs the header person with the role,
every other caller is untouched, and a call with no request fails closed.

The whitelist decorator is repeated on each override with the same HTTP method as ERPNext, so frappe
still exposes the method and still refuses GET.
"""

from __future__ import annotations

import frappe
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import PurchaseInvoice

from ct_hooks.guard import require_session_ops


class CTPurchaseInvoice(PurchaseInvoice):
    @frappe.whitelist(methods=["POST"])
    def block_invoice(self, hold_comment=None, release_date=None):
        require_session_ops(("invoice.block",))
        return super().block_invoice(hold_comment=hold_comment, release_date=release_date)

    @frappe.whitelist(methods=["POST"])
    def unblock_invoice(self):
        require_session_ops(("invoice.unblock",))
        return super().unblock_invoice()

    @frappe.whitelist(methods=["POST"])
    def change_release_date(self, release_date=None):
        require_session_ops(("invoice.block",))
        return super().change_release_date(release_date=release_date)
