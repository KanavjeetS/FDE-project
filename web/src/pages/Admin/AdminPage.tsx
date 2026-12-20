import { useCallback, useEffect, useId, useState, type ChangeEvent } from "react";
import { ApiError, api, errorMessage } from "../../api/client";
import type { AdminClockView, AdminRuleVersion, AuditRow } from "../../api/types";
import { DataTable } from "../../components/DataTable";
import { useAnnounce } from "../../components/LiveRegion";
import { StatusBadge } from "../../components/StatusBadge";
import { formatValue } from "../../format";
import { useEventStream } from "../../hooks/useEventStream";
import { useSession } from "../../session/SessionContext";

// Admin reads need AP_MANAGER (the server answers 403 FORBIDDEN otherwise). Clock changes need a
// clock admin: the session says whether this person is one, and the action service decides again.

const MAX_ADVANCE_DAYS = 3650;

function explain(error: unknown): string {
  if (error instanceof ApiError && error.status === 403) {
    return "This needs the AP_MANAGER role.";
  }
  return errorMessage(error);
}

export function AdminPage() {
  const announce = useAnnounce();
  const { session } = useSession();
  const daysId = useId();
  const clockAdmin = session?.clock_admin === true;

  const [clock, setClock] = useState<AdminClockView | null>(null);
  const [clockError, setClockError] = useState<string | null>(null);
  const [rules, setRules] = useState<AdminRuleVersion[] | null>(null);
  const [rulesError, setRulesError] = useState<string | null>(null);
  const [audit, setAudit] = useState<AuditRow[]>([]);
  const [auditChainOk, setAuditChainOk] = useState<boolean | null>(null);
  const [auditFirstBad, setAuditFirstBad] = useState<number | null>(null);
  const [auditCursor, setAuditCursor] = useState<string | null>(null);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [days, setDays] = useState("1");
  const [clockMessage, setClockMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadClock = useCallback(async () => {
    try {
      setClock(await api.adminClock());
      setClockError(null);
    } catch (error: unknown) {
      setClockError(explain(error));
    }
  }, []);

  const loadRules = useCallback(async () => {
    try {
      setRules(await api.adminRules());
      setRulesError(null);
    } catch (error: unknown) {
      setRulesError(explain(error));
    }
  }, []);

  const loadAudit = useCallback(async (cursor?: string) => {
    try {
      const page = await api.adminAudit(cursor);
      const rows = Array.isArray(page.rows) ? page.rows : [];
      setAudit((previous) => (cursor === undefined ? rows : [...previous, ...rows]));
      setAuditChainOk(page.chain_ok);
      setAuditFirstBad(page.first_bad);
      setAuditCursor(page.next_cursor);
      setAuditError(null);
    } catch (error: unknown) {
      setAuditError(explain(error));
    }
  }, []);

  useEffect(() => {
    void loadClock();
    void loadRules();
    void loadAudit();
  }, [loadClock, loadRules, loadAudit]);

  useEventStream((event) => {
    if (event.type === "tick") {
      void loadClock();
      void loadRules();
      announce("Clock updated on the admin page.");
    }
  });

  async function changeClock(op: "freeze" | "advance") {
    const value = Number(days);
    if (op === "advance" && (!Number.isInteger(value) || value < 1 || value > MAX_ADVANCE_DAYS)) {
      setClockMessage(`Enter a whole number of days from 1 to ${String(MAX_ADVANCE_DAYS)}.`);
      return;
    }
    setBusy(true);
    setClockMessage(null);
    try {
      const result =
        op === "freeze" ? await api.clock({ op }) : await api.clock({ op, value });
      setClockMessage(
        op === "freeze"
          ? `Clock frozen (${result.state}).`
          : `Clock advanced by ${String(value)} day(s) (${result.state}). Run make logic to refresh the inbox.`,
      );
      await loadClock();
    } catch (error: unknown) {
      setClockMessage(`Clock change refused: ${explain(error)}`);
    } finally {
      setBusy(false);
    }
  }

  const frozen = clock?.clock.mode === "FROZEN";

  return (
    <section aria-labelledby="admin-heading">
      <h1 id="admin-heading">Admin</h1>

      <section aria-labelledby="clock-heading">
        <h2 id="clock-heading">Replay clock</h2>
        {clockError !== null && (
          <p role="alert" className="error">
            Could not load the clock: {clockError}
          </p>
        )}
        {clock !== null && (
          <p>
            Clock at {clock.clock.as_of}, <StatusBadge label={frozen ? "Frozen" : `Mode ${clock.clock.mode}`} />. Last
            changed {clock.clock.updated_at}.
          </p>
        )}
        {!clockAdmin && <p className="hint">Only clock admins can change the clock. You can read it here.</p>}
        <div className="button-row">
          <button
            type="button"
            className="button"
            data-testid="admin-freeze-clock"
            disabled={busy || !clockAdmin}
            onClick={() => {
              void changeClock("freeze");
            }}
          >
            Freeze clock
          </button>
        </div>
        <div className="field">
          <label htmlFor={daysId}>Days to advance</label>
          <input
            id={daysId}
            type="number"
            min={1}
            max={MAX_ADVANCE_DAYS}
            data-testid="admin-advance-days"
            value={days}
            disabled={!clockAdmin}
            onChange={(event: ChangeEvent<HTMLInputElement>) => {
              setDays(event.target.value);
            }}
          />
        </div>
        <div className="button-row">
          <button
            type="button"
            className="button"
            data-testid="admin-advance-clock"
            disabled={busy || !clockAdmin}
            onClick={() => {
              void changeClock("advance");
            }}
          >
            Advance clock
          </button>
        </div>
        {clockMessage !== null && (
          <p role="status" className="outcome" data-testid="clock-status">
            {clockMessage}
          </p>
        )}
        {clock !== null && (
          <DataTable
            caption="Last logic runs"
            rows={(Array.isArray(clock.runs) ? clock.runs : []).map((run) => ({
              ...run,
              counts: formatValue(run.counts),
            }))}
            emptyText="No logic runs yet."
          />
        )}
      </section>

      <section aria-labelledby="rules-heading">
        <h2 id="rules-heading">Rule versions</h2>
        {rulesError !== null && (
          <p role="alert" className="error">
            Could not load rule versions: {rulesError}
          </p>
        )}
        {rules !== null && (
          <DataTable
            caption="Rule versions from the last logic runs"
            rows={rules.map((rule) => ({ ...rule }))}
            emptyText="No rule versions yet."
          />
        )}
      </section>

      <section aria-labelledby="audit-heading">
        <h2 id="audit-heading">Audit log</h2>
        {auditError !== null && (
          <p role="alert" className="error">
            {auditError}
          </p>
        )}
        {auditChainOk !== null && (
          <p>
            Chain status for the whole audit log:{" "}
            {auditChainOk ? (
              <StatusBadge label="Chain verified" tone="success" testId="chain-status" />
            ) : (
              <StatusBadge
                label={`Chain check failed${auditFirstBad !== null ? ` at row ${String(auditFirstBad)}` : ""}`}
                tone="danger"
                testId="chain-status"
              />
            )}
          </p>
        )}
        {audit.length > 0 && (
          <table className="data-table" data-testid="audit-table">
            <caption>Audit records, newest first</caption>
            <thead>
              <tr>
                <th scope="col">Created</th>
                <th scope="col">Action</th>
                <th scope="col">Hash</th>
                <th scope="col">Payload</th>
              </tr>
            </thead>
            <tbody>
              {audit.map((row) => (
                <tr key={row.id}>
                  <td>{row.created_at}</td>
                  <td>{row.action_key}</td>
                  <td>
                    <code>{row.hash.slice(0, 12)}</code>
                  </td>
                  <td>
                    <code>{JSON.stringify(row.payload)}</code>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {auditCursor !== null && (
          <button
            type="button"
            className="button"
            onClick={() => {
              void loadAudit(auditCursor);
            }}
          >
            Load older records
          </button>
        )}
      </section>
    </section>
  );
}
