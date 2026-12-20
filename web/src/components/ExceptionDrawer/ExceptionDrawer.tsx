import { useCallback, useEffect, useId, useRef, useState, type ChangeEvent } from "react";
import { api, errorMessage } from "../../api/client";
import type { ExceptionDetail, TriageRequest } from "../../api/types";
import { formatValue } from "../../format";
import { hasAnyRole, useSession } from "../../session/SessionContext";
import { ActionButton } from "../ActionButton";
import { useAnnounce } from "../LiveRegion";
import { StatusBadge, severityTone } from "../StatusBadge";

// Modal dialog over the inbox. Focus is trapped inside, Escape closes, and focus goes back to the
// element that opened it. The dismiss reasons are the three labels DESIGN section 8 measures precision with.

const DISMISS_REASONS: readonly { value: string; text: string }[] = [
  { value: "WITHIN_TOLERANCE", text: "Within tolerance" },
  { value: "KNOWN_SUPPLIER_PRACTICE", text: "Known supplier practice" },
  { value: "DATA_ERROR", text: "Data error" },
];

const TRIAGE_ROLES = ["AP_CLERK", "AP_MANAGER", "BUYER"] as const;
const FOCUSABLE =
  'a[href], button, input:not([type="hidden"]), select, textarea, [tabindex]:not([tabindex="-1"])';
const CLOSED_STATUSES = new Set(["RESOLVED", "DISMISSED"]);

export interface ExceptionDrawerProps {
  exceptionId: string;
  onClose: () => void;
  onChanged?: (() => void) | undefined;
}

function defaultSnoozeDate(): string {
  const date = new Date();
  date.setUTCDate(date.getUTCDate() + 7);
  return date.toISOString().slice(0, 10);
}

function focusableIn(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
    (element) => !element.hasAttribute("disabled") && element.getAttribute("aria-hidden") !== "true",
  );
}

export function ExceptionDrawer({ exceptionId, onClose, onChanged }: ExceptionDrawerProps) {
  const { session } = useSession();
  const announce = useAnnounce();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const titleId = useId();
  const snoozeId = useId();
  const dismissReasonId = useId();
  const dismissNoteId = useId();
  const holdReasonId = useId();
  const overrideReasonId = useId();

  const [detail, setDetail] = useState<ExceptionDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [snoozeUntil, setSnoozeUntil] = useState(defaultSnoozeDate);
  const [dismissLabel, setDismissLabel] = useState("");
  const [dismissNote, setDismissNote] = useState("");
  const [holdReason, setHoldReason] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [triageMessage, setTriageMessage] = useState<string | null>(null);
  const [triageBusy, setTriageBusy] = useState(false);

  const reload = useCallback(async () => {
    try {
      setDetail(await api.exception(exceptionId));
      setLoadError(null);
    } catch (error: unknown) {
      setLoadError(errorMessage(error));
    }
  }, [exceptionId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  // Remember the opener, move focus into the dialog, and return focus to the opener on unmount.
  useEffect(() => {
    const opener = document.activeElement;
    dialogRef.current?.focus();
    return () => {
      if (opener instanceof HTMLElement && opener.isConnected) {
        opener.focus();
      }
    };
  }, []);

  // A click or programmatic focus outside the dialog is pulled back in.
  useEffect(() => {
    const pullBack = (event: FocusEvent) => {
      const dialog = dialogRef.current;
      if (dialog === null || !(event.target instanceof Node) || dialog.contains(event.target)) return;
      focusableIn(dialog)[0]?.focus();
    };
    document.addEventListener("focusin", pullBack);
    return () => {
      document.removeEventListener("focusin", pullBack);
    };
  }, []);

  // Escape closes and Tab cycles inside the dialog. The listener sits on the document, so it does
  // not depend on which element inside the dialog has focus.
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  });

  useEffect(() => {
    const handleKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const dialog = dialogRef.current;
      if (dialog === null) return;
      const items = focusableIn(dialog);
      const first = items[0];
      const last = items[items.length - 1];
      if (first === undefined || last === undefined) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const active = document.activeElement;
      if (event.shiftKey && (active === first || active === dialog)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("keydown", handleKey);
    };
  }, []);

  async function runTriage(body: TriageRequest) {
    setTriageBusy(true);
    setTriageMessage(null);
    try {
      const accepted = await api.triage(body);
      setTriageMessage(`Action ${accepted.state}`);
      announce("Triage saved.");
      await reload();
      onChanged?.();
    } catch (error: unknown) {
      setTriageMessage(`Action REFUSED: ${errorMessage(error)}`);
    } finally {
      setTriageBusy(false);
    }
  }

  if (detail === null) {
    return (
      <div className="drawer-backdrop">
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`Exception ${exceptionId}`}
          tabIndex={-1}
          ref={dialogRef}
          className="drawer" data-testid="exception-drawer"
        >
          <header className="drawer-header">
            <h2 id={titleId}>Exception details</h2>
            <button type="button" className="button button-quiet" onClick={onClose}>
              Close
            </button>
          </header>
          {loadError !== null ? (
            <p role="alert" className="error">
              Could not load the exception: {loadError}
            </p>
          ) : (
            <p>Loading the exception...</p>
          )}
        </div>
      </div>
    );
  }

  const exception = detail.exception;
  // The invoice the hold and release act on. The contract sends null when nothing is recommended.
  const target = detail.recommended.target_key ?? "";
  const hasTarget = detail.recommended.target_key !== null;
  const noTargetReason = "No invoice is linked to this exception, so there is nothing to hold or release.";
  const closed = CLOSED_STATUSES.has(exception.status);
  const canTriage = hasAnyRole(session, TRIAGE_ROLES);
  const triageDisabledReason = !canTriage
    ? "Your role cannot triage exceptions."
    : closed
      ? "This exception is closed."
      : undefined;
  const triageLocked = triageBusy || triageDisabledReason !== undefined;
  const holdReasonText = holdReason.trim();
  const overrideReasonText = overrideReason.trim();

  return (
    <div className="drawer-backdrop">
      <div
        role="dialog"
        aria-modal="true"
        // One name in both states (loading and loaded): aria-labelledby would override it with
        // the generic "Exception details" heading and the dialog would change its name on load.
        aria-label={`Exception ${exceptionId}`}
        tabIndex={-1}
        ref={dialogRef}
        className="drawer" data-testid="exception-drawer"
      >
        <header className="drawer-header">
          <h2 id={titleId}>Exception details</h2>
          <button type="button" className="button button-quiet" onClick={onClose}>
            Close
          </button>
        </header>

        <p className="summary">
          <StatusBadge label={`Severity ${exception.severity}`} tone={severityTone(exception.severity)} />{" "}
          <StatusBadge label={`Status ${exception.status}`} />{" "}
          Rule {detail.rule.id} v{detail.rule.version}. Value at risk {exception.value_at_risk_eur} EUR. Owner{" "}
          {exception.owner ?? "unassigned"}.
        </p>
        {loadError !== null && (
          <p role="alert" className="error">
            {loadError}
          </p>
        )}

        <section aria-labelledby={`${titleId}-rule`}>
          <h3 id={`${titleId}-rule`}>Rule that fired</h3>
          <p>{detail.rule.reason}</p>
          {detail.relies_on_synthetic && <p className="hint">This result relies on synthetic values.</p>}
        </section>

        <section aria-labelledby={`${titleId}-recommended`}>
          <h3 id={`${titleId}-recommended`}>Recommended action</h3>
          <p>
            {detail.recommended.action ?? "No action"} on {detail.recommended.target_type ?? "no object"}{" "}
            {detail.recommended.target_key ?? ""}
            {detail.recommended.erp_name !== null ? ` (ERPNext ${detail.recommended.erp_name})` : ""}
          </p>
        </section>

        <section aria-labelledby={`${titleId}-triage`} className="drawer-section">
          <h3 id={`${titleId}-triage`}>Triage</h3>
          {triageDisabledReason !== undefined && <p className="hint">{triageDisabledReason}</p>}
          <div className="button-row">
            <button
              type="button"
              className="button"
              disabled={triageLocked}
              onClick={() => void runTriage({ exception_id: exceptionId, op: "assign" })}
            >
              Assign to me
            </button>
          </div>
          <div className="field">
            <label htmlFor={snoozeId}>Snooze until</label>
            <input
              id={snoozeId}
              type="date"
              value={snoozeUntil}
              onChange={(event: ChangeEvent<HTMLInputElement>) => { setSnoozeUntil(event.target.value); }}
            />
          </div>
          <div className="button-row">
            <button
              type="button"
              className="button"
              disabled={triageLocked || snoozeUntil === ""}
              onClick={() =>
                void runTriage({ exception_id: exceptionId, op: "snooze", until: `${snoozeUntil}T00:00:00Z` })
              }
            >
              Snooze
            </button>
          </div>
          <div className="field">
            <label htmlFor={dismissReasonId}>Dismiss reason</label>
            <select
              id={dismissReasonId}
              value={dismissLabel}
              onChange={(event: ChangeEvent<HTMLSelectElement>) => { setDismissLabel(event.target.value); }}
              disabled={triageLocked}
              required
            >
              <option value="">Choose a reason</option>
              {DISMISS_REASONS.map((reason) => (
                <option key={reason.value} value={reason.value}>
                  {reason.text}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor={dismissNoteId}>Dismiss note</label>
            <input
              id={dismissNoteId}
              type="text"
              value={dismissNote}
              onChange={(event: ChangeEvent<HTMLInputElement>) => { setDismissNote(event.target.value); }}
              disabled={triageLocked}
            />
          </div>
          <div className="button-row">
            <button
              type="button"
              className="button"
              disabled={triageLocked || dismissLabel === ""}
              onClick={() =>
                void runTriage({
                  exception_id: exceptionId,
                  op: "dismiss",
                  label: dismissLabel,
                  note: dismissNote.trim() === "" ? undefined : dismissNote.trim(),
                })
              }
            >
              Dismiss
            </button>
          </div>
          {triageMessage !== null && (
            <p role="status" className="outcome" data-testid="triage-status">
              {triageMessage}
            </p>
          )}
        </section>

        <section aria-labelledby={`${titleId}-hold`} className="drawer-section">
          <h3 id={`${titleId}-hold`}>Invoice hold and release</h3>
          <div className="field">
            <label htmlFor={holdReasonId}>Hold reason</label>
            <input
              id={holdReasonId}
              type="text"
              value={holdReason}
              onChange={(event: ChangeEvent<HTMLInputElement>) => { setHoldReason(event.target.value); }}
              aria-describedby={`${holdReasonId}-hint`}
            />
            <p id={`${holdReasonId}-hint`} className="hint">
              Required to hold the invoice.
            </p>
          </div>
          <ActionButton
            actionType="HoldInvoice"
            targetKey={target}
            exceptionId={exceptionId}
            params={{ reason: holdReasonText === "" ? null : holdReasonText }}
            label="Hold invoice"
            confirmText="Holds the invoice in ERPNext with this reason. Release it to undo."
            disabled={!hasTarget || holdReasonText === ""}
            disabledReason={
              !hasTarget
                ? noTargetReason
                : holdReasonText === ""
                  ? "Enter a hold reason to enable this action."
                  : undefined
            }
            onDone={() => {
              void reload();
              onChanged?.();
            }}
          />
          <div className="field">
            <label htmlFor={overrideReasonId}>Override reason</label>
            <input
              id={overrideReasonId}
              type="text"
              value={overrideReason}
              onChange={(event: ChangeEvent<HTMLInputElement>) => { setOverrideReason(event.target.value); }}
              aria-describedby={`${overrideReasonId}-hint`}
            />
            <p id={`${overrideReasonId}-hint`} className="hint">
              Required to release the invoice while linked exceptions are open.
            </p>
          </div>
          <ActionButton
            actionType="ReleaseInvoice"
            targetKey={target}
            exceptionId={exceptionId}
            params={{
              override_reason: overrideReasonText === "" ? null : overrideReasonText,
              exceptions_resolved: false,
            }}
            label="Release invoice"
            confirmText="Releases the invoice in ERPNext so it can be paid."
            disabled={!hasTarget || overrideReasonText === ""}
            disabledReason={
              !hasTarget
                ? noTargetReason
                : overrideReasonText === ""
                  ? "Enter an override reason to enable this action."
                  : undefined
            }
            onDone={() => {
              void reload();
              onChanged?.();
            }}
          />
        </section>

        <section aria-labelledby={`${titleId}-timeline`} className="drawer-section">
          <h3 id={`${titleId}-timeline`}>Timeline</h3>
          {detail.timeline.length === 0 ? (
            <p>No events recorded.</p>
          ) : (
            <ol>
              {detail.timeline.map((entry, index) => (
                <li key={`${entry.at}-${String(index)}`}>
                  <time dateTime={entry.at}>{entry.at}</time>: {entry.label} ({entry.kind}, source {entry.source})
                </li>
              ))}
            </ol>
          )}
        </section>

        <section aria-labelledby={`${titleId}-features`} className="drawer-section">
          <h3 id={`${titleId}-features`}>Features</h3>
          <table className="data-table">
            <caption>Feature snapshot for this exception</caption>
            <thead>
              <tr>
                <th scope="col">Feature</th>
                <th scope="col">Value</th>
                <th scope="col">Provenance class</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(detail.features).map(([name, value]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  <td>{formatValue(value)}</td>
                  <td>{formatValue(detail.feature_classes[name] ?? "unclassified")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section aria-labelledby={`${titleId}-evidence`} className="drawer-section">
          <h3 id={`${titleId}-evidence`}>Evidence</h3>
          <dl>
            {Object.entries(detail.evidence).map(([name, value]) => (
              <div key={name} className="evidence-row">
                <dt>{name}</dt>
                <dd>{formatValue(value)}</dd>
              </div>
            ))}
          </dl>
        </section>

        <section aria-labelledby={`${titleId}-actions`} className="drawer-section">
          <h3 id={`${titleId}-actions`}>Actions on this exception</h3>
          {detail.actions.length === 0 ? (
            <p>No actions yet.</p>
          ) : (
            <ul>
              {detail.actions.map((action) => (
                <li key={action.id}>
                  {action.type}: {action.state}, requested by {action.requester} at {action.at}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section aria-labelledby={`${titleId}-assistant`} className="drawer-section">
          <h3 id={`${titleId}-assistant`}>Assistant</h3>
          <p>Assistant: Phase 7. Not available yet.</p>
        </section>
      </div>
    </div>
  );
}
