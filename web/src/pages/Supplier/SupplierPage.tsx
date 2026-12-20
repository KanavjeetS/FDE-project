import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, errorMessage } from "../../api/client";
import type { LegalEntityNode, LegalEntityView, SupplierDetail } from "../../api/types";
import { ActionButton } from "../../components/ActionButton";
import { DataTable } from "../../components/DataTable";
import { StatusBadge, bandTone } from "../../components/StatusBadge";
import { formatValue } from "../../format";

// Risk is a score, a band as text, a factor table and a trend table. Nothing is drawn as a chart.

const SUPPLIER_QUERY_UNAVAILABLE =
  "Supplier queries are fail-closed in Phase 5 (ADR-20 follow-up). The workbench cannot send one yet.";

const MAX_TREE_DEPTH = 20;

function TeachingBadge() {
  return <StatusBadge label="Teaching link" tone="warning" testId="teaching-link-badge" />;
}

function EntityLine({ node }: { node: LegalEntityNode }) {
  return (
    <span>
      {node.legal_name} (LEI {node.lei}, depth {String(node.depth)}){" "}
      {node.parent_link_teaching === true && <TeachingBadge />}
    </span>
  );
}

// Children arrive as a flat, path-ordered list with parent_id. Nest them under their parent.
function EntityBranch({
  parentId,
  children,
  depth,
}: {
  parentId: string;
  children: readonly LegalEntityNode[];
  depth: number;
}) {
  const direct = children.filter((child) => child.parent_id === parentId);
  if (direct.length === 0 || depth > MAX_TREE_DEPTH) return null;
  return (
    <ul>
      {direct.map((child) => (
        <li key={child.id}>
          <EntityLine node={child} />
          <EntityBranch parentId={child.id} children={children} depth={depth + 1} />
        </li>
      ))}
    </ul>
  );
}

function LegalEntitySection({ legal }: { legal: LegalEntityView }) {
  if (legal.card === null) {
    return <p>No legal entity linked.</p>;
  }
  const card = legal.card;
  return (
    <>
      <p>
        {card.legal_name} (LEI {card.lei})
        {card.status !== null ? `, status ${card.status}` : ""}
        {card.jurisdiction !== null ? `, jurisdiction ${card.jurisdiction}` : ""}.{" "}
        {legal.teaching_link && <TeachingBadge />}
      </p>
      {legal.ancestors.length > 0 && (
        <>
          <h3>Ownership chain, root first</h3>
          <ol>
            {legal.ancestors.map((node) => (
              <li key={node.id}>
                <EntityLine node={node} />
              </li>
            ))}
          </ol>
        </>
      )}
      <h3>Subsidiaries</h3>
      {legal.children.length === 0 ? (
        <p>No subsidiaries recorded.</p>
      ) : (
        <EntityBranch parentId={card.id} children={legal.children} depth={0} />
      )}
    </>
  );
}

export function SupplierPage() {
  const { supplierId } = useParams();
  const [data, setData] = useState<SupplierDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    if (supplierId === undefined) return undefined;
    let cancelled = false;
    const load = async () => {
      try {
        const detail = await api.supplier(supplierId);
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
  }, [supplierId]);

  if (loadError !== null) {
    return (
      <section>
        <h1>Supplier not available</h1>
        <p role="alert" className="error">
          {loadError}
        </p>
      </section>
    );
  }
  if (data === null) {
    return (
      <section>
        <h1>Supplier</h1>
        <p>Loading the supplier...</p>
      </section>
    );
  }

  const risk = data.risk;

  return (
    <section aria-labelledby="supplier-heading">
      <h1 id="supplier-heading">Supplier {data.supplier.name}</h1>
      <p>
        {data.supplier.blocked_for_invoices ? "Blocked for invoices. " : ""}
        {risk === null ? (
          <StatusBadge label="No risk score yet" />
        ) : (
          <>
            Risk score {risk.score} out of 100, <StatusBadge label={`Band ${risk.band}`} tone={bandTone(risk.band)} />{" "}
            as of {risk.as_of}.
          </>
        )}
      </p>

      <section aria-labelledby="risk-factors-heading">
        <h2 id="risk-factors-heading">Risk factors</h2>
        {risk === null || Object.keys(risk.contributions).length === 0 ? (
          <p>No factor contributions recorded.</p>
        ) : (
          <table className="data-table" data-testid="risk-factors-table">
            <caption>Risk factor contributions</caption>
            <thead>
              <tr>
                <th scope="col">Factor</th>
                <th scope="col">Contribution</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(risk.contributions).map(([factor, contribution]) => (
                <tr key={factor}>
                  <th scope="row">{factor}</th>
                  <td>{formatValue(contribution)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section aria-labelledby="risk-trend-heading">
        <h2 id="risk-trend-heading">Risk trend</h2>
        {data.trend.length === 0 ? (
          <p>No trend points yet.</p>
        ) : (
          <table className="data-table">
            <caption>Risk score by clock date</caption>
            <thead>
              <tr>
                <th scope="col">As of</th>
                <th scope="col">Score</th>
                <th scope="col">Band</th>
              </tr>
            </thead>
            <tbody>
              {data.trend.map((point) => (
                <tr key={point.as_of}>
                  <td>{point.as_of}</td>
                  <td>{point.score}</td>
                  <td>
                    <StatusBadge label={point.band} tone={bandTone(point.band)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section aria-labelledby="legal-entity-heading">
        <h2 id="legal-entity-heading">Legal entity</h2>
        <LegalEntitySection legal={data.legal_entity} />
      </section>

      <section aria-labelledby="open-pos-heading">
        <h2 id="open-pos-heading">Open purchase orders</h2>
        <DataTable caption="Open purchase orders" rows={data.open_pos} emptyText="No open purchase orders." />
      </section>

      <section aria-labelledby="open-invoices-heading">
        <h2 id="open-invoices-heading">Open invoices</h2>
        <DataTable caption="Open invoices" rows={data.open_invoices} emptyText="No open invoices." />
      </section>

      <section aria-labelledby="exceptions-heading">
        <h2 id="exceptions-heading">Exception history</h2>
        <DataTable caption="Exceptions for this supplier" rows={data.exceptions} emptyText="No exceptions for this supplier." />
      </section>

      <section aria-labelledby="emails-heading">
        <h2 id="emails-heading">Correspondence</h2>
        <DataTable caption="Correspondence with this supplier" rows={data.emails} emptyText="No correspondence." />
      </section>

      <section aria-labelledby="supplier-actions-heading">
        <h2 id="supplier-actions-heading">Actions</h2>
        <ActionButton
          actionType="OpenSupplierQuery"
          targetKey={data.supplier.id}
          params={{}}
          label="Open supplier query"
          confirmText="Opens a supplier query. A sent email cannot be unsent."
          unavailableReason={SUPPLIER_QUERY_UNAVAILABLE}
        />
      </section>
    </section>
  );
}
