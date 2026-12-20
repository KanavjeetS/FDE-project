import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, errorMessage } from "../../api/client";
import type { PurchaseOrderDetail } from "../../api/types";
import { ActionButton } from "../../components/ActionButton";
import { DataTable } from "../../components/DataTable";
import { StatusBadge, type Tone } from "../../components/StatusBadge";
import { formatValue } from "../../format";

// The match grid and the process path are tables and lists, not charts. A deviation is written out
// in words with its own label, so colour is never the only cue.

const APPROVE_UNAVAILABLE =
  "Approving a PO is fail-closed in Phase 5 (ADR-20). Approve it in ERPNext for now.";
const RAISE_UNAVAILABLE =
  "Raising a PO is fail-closed in Phase 5 (ADR-20). Raise it in ERPNext for now.";

// Statuses from API_CONTRACT.md: MATCHED, NO_INVOICE, NO_GOODS_RECEIPT, INVOICE_VALUE_DIFFERS, GR_VALUE_DIFFERS.
function matchTone(status: string): Tone {
  switch (status) {
    case "MATCHED":
      return "success";
    case "INVOICE_VALUE_DIFFERS":
    case "GR_VALUE_DIFFERS":
      return "danger";
    default:
      return "warning";
  }
}

function matchLabel(status: string): string {
  switch (status) {
    case "MATCHED":
      return "Matched";
    case "NO_INVOICE":
      return "No invoice yet";
    case "NO_GOODS_RECEIPT":
      return "No goods receipt yet";
    case "INVOICE_VALUE_DIFFERS":
      return "Invoice value differs";
    case "GR_VALUE_DIFFERS":
      return "Receipt value differs";
    default:
      return status;
  }
}

export function PurchaseOrderPage() {
  const { poId } = useParams();
  const [data, setData] = useState<PurchaseOrderDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    if (poId === undefined) return undefined;
    let cancelled = false;
    const load = async () => {
      try {
        const detail = await api.purchaseOrder(poId);
        if (!cancelled) {
          setData(detail);
          setLoadError(null);
        }
      } catch (error: unknown) {
        if (!cancelled) setLoadError(errorMessage(error));
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [poId]);

  if (loadError !== null) {
    return (
      <section>
        <h1>Purchase order not available</h1>
        <p role="alert" className="error">
          {loadError}
        </p>
      </section>
    );
  }
  if (data === null) {
    return (
      <section>
        <h1>Purchase order</h1>
        <p>Loading the purchase order...</p>
      </section>
    );
  }

  const { po, process } = data;

  return (
    <section aria-labelledby="po-heading">
      <h1 id="po-heading">Purchase order {po.id}</h1>
      <p>
        Status {po.status}. Flow {process.flow_type ?? "not known"}. Total {po.grand_total_eur} EUR.
        {po.company !== null ? ` Company ${po.company}.` : ""}
        {po.supplier_id !== null ? ` Supplier ${po.supplier_id}.` : ""}
      </p>

      <section aria-labelledby="match-heading">
        <h2 id="match-heading">Three-way match</h2>
        {data.match.length === 0 ? (
          <p>No match rows for this purchase order.</p>
        ) : (
          <table className="data-table" data-testid="match-grid">
            <caption>Three-way match: purchase order, goods receipt and invoice per item</caption>
            <thead>
              <tr>
                <th scope="col">Item</th>
                <th scope="col">Material</th>
                <th scope="col">PO qty</th>
                <th scope="col">PO value (EUR)</th>
                <th scope="col">Receipt qty</th>
                <th scope="col">Receipt value (EUR)</th>
                <th scope="col">Invoice qty</th>
                <th scope="col">Invoice value (EUR)</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {data.match.map((row) => (
                <tr key={row.item_id}>
                  <th scope="row">{row.item_id}</th>
                  <td>{row.material}</td>
                  <td>{row.po_qty ?? "not set"}</td>
                  <td>{row.po_value ?? "not set"}</td>
                  <td>{row.gr_qty ?? "not set"}</td>
                  <td>{row.gr_value ?? "not set"}</td>
                  <td>{row.inv_qty ?? "not in ontology"}</td>
                  <td>{row.inv_value ?? "not set"}</td>
                  <td>
                    <StatusBadge label={matchLabel(row.status)} tone={matchTone(row.status)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section aria-labelledby="items-heading">
        <h2 id="items-heading">Items</h2>
        <DataTable caption="Purchase order items" rows={data.items} emptyText="No items." />
      </section>

      <section aria-labelledby="process-heading">
        <h2 id="process-heading">Process path</h2>
        <h3>Events in order</h3>
        {process.events.length === 0 ? (
          <p>No process events recorded.</p>
        ) : (
          <ol>
            {process.events.map((event, index) => (
              <li key={`${event.at}-${String(index)}`}>
                <time dateTime={event.at}>{event.at}</time>: {event.activity} on item {event.item_id}
                {event.in_reference ? "" : " (not in the reference flow)"}
              </li>
            ))}
          </ol>
        )}

        <h3>Reference flow</h3>
        {process.reference.length === 0 ? (
          <p>No reference flow for this flow type.</p>
        ) : (
          <ol>
            {process.reference.map((activity, index) => (
              <li key={`${activity}-${String(index)}`}>{activity}</li>
            ))}
          </ol>
        )}

        <h3>Deviations from the reference flow</h3>
        {process.deviations.length === 0 ? (
          <p>No deviations.</p>
        ) : (
          <ul>
            {process.deviations.map((deviation, index) => (
              <li key={`${deviation.check_id}-${String(index)}`}>
                <StatusBadge label="Deviation" tone="warning" /> Item {deviation.item_id}, check{" "}
                {deviation.check_id}: {formatValue(deviation.evidence)}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="erp-heading">
        <h2 id="erp-heading">ERPNext documents</h2>
        {data.erp_links.length === 0 ? (
          <p>No ERPNext documents linked.</p>
        ) : (
          <ul>
            {data.erp_links.map((link) => (
              <li key={`${link.type}-${link.name}`}>
                {link.url !== null ? (
                  <a href={link.url} rel="noreferrer">
                    Open {link.type} {link.name} in ERPNext
                  </a>
                ) : (
                  <span>
                    {link.type} {link.name} (ERPNext link not configured)
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="po-actions-heading">
        <h2 id="po-actions-heading">Actions</h2>
        <ActionButton
          actionType="ApprovePurchaseOrder"
          targetKey={po.id}
          params={{ comment: null }}
          label="Approve PO"
          confirmText="Approves the purchase order in ERPNext."
          unavailableReason={APPROVE_UNAVAILABLE}
        />
        <ActionButton
          actionType="RaisePurchaseOrder"
          targetKey={po.id}
          params={{ material_key: null, quantity: null, unit_price_eur: null, approver_id: null, requisition_key: null }}
          label="Raise follow-up PO"
          confirmText="Creates a draft follow-up purchase order in ERPNext."
          unavailableReason={RAISE_UNAVAILABLE}
        />
      </section>
    </section>
  );
}
