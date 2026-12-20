import { useCallback, useEffect, useId, useState, type ChangeEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, errorMessage } from "../../api/client";
import type { ExceptionRow, InboxGroup, InboxPage as InboxData } from "../../api/types";
import { useAnnounce } from "../../components/LiveRegion";
import { ExceptionDrawer } from "../../components/ExceptionDrawer/ExceptionDrawer";
import { StatusBadge, bandTone, severityTone } from "../../components/StatusBadge";
import { useEventStream } from "../../hooks/useEventStream";

const RULE_OPTIONS = ["R1", "R2", "R3", "R4", "R5", "R6", "DQ1"] as const;
const SEVERITY_OPTIONS = ["HIGH", "MEDIUM", "LOW"] as const;
const PAGE_SIZE = 50;

export function InboxPage() {
  const [params, setParams] = useSearchParams();
  const cursor = params.get("cursor") ?? undefined;
  const rule = params.get("rule") ?? undefined;
  const severity = params.get("severity") ?? undefined;

  const ruleId = useId();
  const severityId = useId();
  const announce = useAnnounce();

  const [data, setData] = useState<InboxData | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string[]>([]);
  const [rowsByPo, setRowsByPo] = useState<Record<string, ExceptionRow[]>>({});
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const nextCursor = data?.next_cursor ?? null;

  const loadPage = useCallback(async () => {
    try {
      const page = await api.inbox({ limit: PAGE_SIZE, cursor, rule, severity });
      setData(page);
      setLoadError(null);
    } catch (error: unknown) {
      setLoadError(errorMessage(error));
    }
  }, [cursor, rule, severity]);

  const loadRows = useCallback(async (poId: string) => {
    try {
      const rows = await api.inboxExceptions(poId);
      setRowsByPo((previous) => ({ ...previous, [poId]: rows }));
    } catch (error: unknown) {
      setLoadError(errorMessage(error));
    }
  }, []);

  useEffect(() => {
    void loadPage();
  }, [loadPage]);

  // Expanded groups re-read their exceptions whenever the page or the expansion changes.
  useEffect(() => {
    for (const poId of expanded) {
      void loadRows(poId);
    }
  }, [expanded, data, loadRows]);

  useEventStream((event) => {
    announce(event.type === "tick" ? "Clock updated. Inbox refreshed." : "Inbox updated.");
    void loadPage();
  });

  function setFilter(key: "rule" | "severity", value: string) {
    const next = new URLSearchParams(params);
    next.delete("cursor");
    if (value === "") {
      next.delete(key);
    } else {
      next.set(key, value);
    }
    setParams(next);
  }

  function toggleGroup(poId: string) {
    setExpanded((current) =>
      current.includes(poId) ? current.filter((id) => id !== poId) : [...current, poId],
    );
  }

  function goToNextPage(nextCursor: string) {
    const next = new URLSearchParams(params);
    next.set("cursor", nextCursor);
    setParams(next);
  }

  function goToFirstPage() {
    const next = new URLSearchParams(params);
    next.delete("cursor");
    setParams(next);
  }

  return (
    <section aria-labelledby="inbox-heading">
      <h1 id="inbox-heading">Exception inbox</h1>

      <div className="filters">
        <div className="field">
          <label htmlFor={ruleId}>Rule</label>
          <select id={ruleId} value={rule ?? ""} onChange={(event: ChangeEvent<HTMLSelectElement>) => { setFilter("rule", event.target.value); }}>
            <option value="">All rules</option>
            {RULE_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor={severityId}>Severity</label>
          <select
            id={severityId}
            value={severity ?? ""}
            onChange={(event: ChangeEvent<HTMLSelectElement>) => { setFilter("severity", event.target.value); }}
          >
            <option value="">All severities</option>
            {SEVERITY_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </div>
      </div>

      {loadError !== null && (
        <p role="alert" className="error">
          Could not load the inbox: {loadError}
        </p>
      )}

      {data === null && loadError === null && <p>Loading the inbox...</p>}

      {data !== null && (
        <>
          <p className="meta">
            As of {data.as_of}. {String(data.total_groups)} PO groups open, {String(data.groups.length)} on this page.
          </p>
          <table className="data-table" data-testid="inbox-table">
            <caption>Exception inbox</caption>
            <thead>
              <tr>
                <th scope="col">PO</th>
                <th scope="col">Supplier</th>
                <th scope="col">Open</th>
                <th scope="col">Severity</th>
                <th scope="col">Value at risk (EUR)</th>
                <th scope="col">Age (days)</th>
                <th scope="col">Rules</th>
                <th scope="col">Owners</th>
              </tr>
            </thead>
            <tbody>
              {data.groups.map((group) => (
                <GroupRows
                  key={group.po_id}
                  group={group}
                  isOpen={expanded.includes(group.po_id)}
                  rows={rowsByPo[group.po_id] ?? []}
                  onToggle={toggleGroup}
                  onOpenException={setSelectedId}
                />
              ))}
            </tbody>
          </table>

          <nav aria-label="Inbox pages" className="pager">
            {cursor !== undefined && (
              <button type="button" className="button button-quiet" onClick={goToFirstPage}>
                First page
              </button>
            )}
            {nextCursor !== null && (
              <button type="button" className="button" data-testid="inbox-next-page" onClick={() => { goToNextPage(nextCursor); }}>
                Next page
              </button>
            )}
          </nav>
        </>
      )}

      {selectedId !== null && (
        <ExceptionDrawer
          exceptionId={selectedId}
          onClose={() => { setSelectedId(null); }}
          onChanged={() => void loadPage()}
        />
      )}
    </section>
  );
}

interface GroupRowsProps {
  group: InboxGroup;
  isOpen: boolean;
  rows: ExceptionRow[];
  onToggle: (poId: string) => void;
  onOpenException: (id: string) => void;
}

function GroupRows({ group, isOpen, rows, onToggle, onOpenException }: GroupRowsProps) {
  const poId = group.po_id;
  return (
    <>
      <tr data-testid="inbox-group-row">
        <th scope="row">
          <button type="button" className="link-button" aria-expanded={isOpen} onClick={() => { onToggle(poId); }}>
            Open PO {poId}
          </button>
          <div>
            <Link to={`/purchase-orders/${encodeURIComponent(poId)}`}>PO page for {poId}</Link>
          </div>
        </th>
        <td>
          {group.supplier === null ? (
            <span>No supplier on this PO</span>
          ) : (
            <>
              <Link to={`/suppliers/${encodeURIComponent(group.supplier.id)}`}>{group.supplier.name}</Link>{" "}
              {group.supplier.risk_band !== null ? (
                <StatusBadge label={`Risk ${group.supplier.risk_band}`} tone={bandTone(group.supplier.risk_band)} />
              ) : (
                <StatusBadge label="Risk not scored" />
              )}
            </>
          )}
        </td>
        <td>{String(group.n_open)}</td>
        <td>
          <StatusBadge label={group.max_severity} tone={severityTone(group.max_severity)} />
        </td>
        <td>{group.value_at_risk_eur}</td>
        <td>{String(group.age_days)}</td>
        <td>{group.rules.join(", ")}</td>
        <td>{group.owners.length > 0 ? group.owners.join(", ") : "Unassigned"}</td>
      </tr>
      {isOpen &&
        rows.map((row) => (
          <tr key={row.id} data-testid="exception-row">
            <th scope="row">
              <button type="button" className="link-button" onClick={() => { onOpenException(row.id); }}>
                Open exception {row.id}
              </button>
            </th>
            <td>Rule {row.rule_id}</td>
            <td>{row.status}</td>
            <td>
              <StatusBadge label={row.severity} tone={severityTone(row.severity)} />
            </td>
            <td>{row.value_at_risk_eur}</td>
            <td>Priority {row.priority}</td>
            <td>{row.recommended_action ?? "None"}</td>
            <td>{row.owner ?? "Unassigned"}</td>
          </tr>
        ))}
    </>
  );
}
