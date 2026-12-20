import { useEffect, useId, useRef, useState } from "react";
import { ApiError, api } from "../api/client";
import type { ActionRequest } from "../api/types";
import { useAnnounce } from "./LiveRegion";

// Every write button shows the pre-check result (or the refusal reason) before anyone clicks.
// The pre-check is re-run when the parameters change (debounced) and after any action finishes.
// Fail-closed actions (raise PO, approve PO, supplier query) pass `unavailableReason`: they never
// call the server and stay disabled with the reason on screen.

const DEBOUNCE_MS = 300;
const POLL_INTERVAL_MS = 1000;
const POLL_LIMIT_MS = 60_000;
// Terminal states from API_CONTRACT.md. Any other state keeps the poll going.
const TERMINAL_STATES = new Set(["EXECUTED", "FAILED", "UNDONE"]);

type PrecheckView =
  | { phase: "checking" }
  | { phase: "passed" }
  | { phase: "refused"; reason: string }
  | { phase: "error"; reason: string };

interface Outcome {
  state: string;
  reason: string | undefined;
}

export interface ActionButtonProps {
  actionType: string;
  targetKey: string;
  exceptionId?: string | undefined;
  params: Record<string, unknown>;
  label: string;
  confirmText: string;
  disabled?: boolean | undefined;
  disabledReason?: string | undefined;
  unavailableReason?: string | undefined;
  onDone?: ((state: string) => void) | undefined;
}

function reasonOf(error: unknown): string {
  if (error instanceof ApiError) {
    return error.reasonCode ?? error.message;
  }
  return "the workbench API did not respond";
}

export function ActionButton(props: ActionButtonProps) {
  const {
    actionType,
    targetKey,
    exceptionId,
    params,
    label,
    confirmText,
    disabled = false,
    disabledReason,
    unavailableReason,
    onDone,
  } = props;

  const baseId = useId();
  const confirmId = `${baseId}-confirm`;
  const precheckId = `${baseId}-precheck`;
  const outcomeId = `${baseId}-outcome`;
  const disabledId = `${baseId}-disabled`;
  const announce = useAnnounce();

  // Parameters are compared by value. The effects read them back from this key.
  const paramsKey = JSON.stringify(params);

  const [precheck, setPrecheck] = useState<PrecheckView>({ phase: "checking" });
  const [runId, setRunId] = useState(0);
  const [ofActionId, setOfActionId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);

  const onDoneRef = useRef(onDone);
  useEffect(() => {
    onDoneRef.current = onDone;
  });

  // Pre-check: debounced, latest request wins.
  useEffect(() => {
    if (unavailableReason !== undefined) {
      return undefined;
    }
    let cancelled = false;
    const request: ActionRequest = {
      action_type: actionType,
      target_key: targetKey,
      exception_id: exceptionId,
      params: JSON.parse(paramsKey) as Record<string, unknown>,
    };
    const timer = setTimeout(() => {
      const run = async () => {
        try {
          const result = await api.precheck(request);
          if (cancelled) return;
          setPrecheck(
            result.ok
              ? { phase: "passed" }
              : { phase: "refused", reason: result.message || result.reason_code },
          );
        } catch (error: unknown) {
          if (cancelled) return;
          if (error instanceof ApiError && error.reasonCode !== undefined) {
            setPrecheck({ phase: "refused", reason: error.reasonCode });
          } else {
            setPrecheck({ phase: "error", reason: reasonOf(error) });
          }
        }
      };
      void run();
    }, DEBOUNCE_MS);
    setPrecheck({ phase: "checking" });
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [actionType, targetKey, exceptionId, paramsKey, runId, unavailableReason]);

  // Poll the action state once a second, up to 60 seconds, until it reaches a terminal state.
  useEffect(() => {
    if (ofActionId === null) {
      return undefined;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const startedAt = Date.now();

    const finish = (state: string, reason: string | undefined) => {
      setOutcome({ state, reason });
      setSubmitting(false);
      setOfActionId(null);
      setRunId((value) => value + 1);
      announce(`Action ${state}`);
      onDoneRef.current?.(state);
    };

    const poll = async () => {
      try {
        const current = await api.actionState(ofActionId);
        if (cancelled) return;
        if (TERMINAL_STATES.has(current.state)) {
          finish(current.state, current.reason ?? undefined);
          return;
        }
        if (Date.now() - startedAt >= POLL_LIMIT_MS) {
          finish(`PENDING (${current.state})`, "still running after 60 seconds; check the inbox later");
          return;
        }
      } catch {
        if (cancelled) return;
        if (Date.now() - startedAt >= POLL_LIMIT_MS) {
          finish("PENDING", "state could not be read; check the inbox later");
          return;
        }
      }
      timer = setTimeout(() => void poll(), POLL_INTERVAL_MS);
    };
    void poll();

    return () => {
      cancelled = true;
      if (timer !== undefined) clearTimeout(timer);
    };
    // The poll is keyed on the action id only; the callbacks it uses are stable refs or setters.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ofActionId]);

  const preCheckText = (() => {
    if (unavailableReason !== undefined) {
      return `Pre-check refused: ${unavailableReason}`;
    }
    switch (precheck.phase) {
      case "checking":
        return "Checking pre-check...";
      case "passed":
        return "Pre-check passed";
      case "refused":
        return `Pre-check refused: ${precheck.reason}`;
      case "error":
        return `Pre-check unavailable: ${precheck.reason}`;
    }
  })();

  const canSubmit =
    unavailableReason === undefined &&
    precheck.phase === "passed" &&
    !disabled &&
    !submitting;

  async function submit(): Promise<void> {
    if (!canSubmit) return;
    setSubmitting(true);
    setOutcome(null);
    const request: ActionRequest = {
      action_type: actionType,
      target_key: targetKey,
      exception_id: exceptionId,
      params: JSON.parse(paramsKey) as Record<string, unknown>,
    };
    try {
      const accepted = await api.submitAction(request);
      setOfActionId(accepted.of_action_id);
    } catch (error: unknown) {
      setSubmitting(false);
      const reason = reasonOf(error);
      setOutcome({ state: "REFUSED", reason });
      announce(`Action REFUSED: ${reason}`);
    }
  }

  const describedBy = [confirmId, precheckId, disabledReason !== undefined ? disabledId : null]
    .filter((id): id is string => id !== null)
    .join(" ");

  return (
    <div className="action-button">
      <button
        type="button"
        onClick={() => void submit()}
        disabled={!canSubmit}
        aria-describedby={describedBy}
        className="button"
        data-testid={`action-${actionType}`}
      >
        {label}
      </button>
      <p id={confirmId} className="hint">
        {confirmText}
      </p>
      <p
        id={precheckId}
        className={`precheck precheck-${precheck.phase}`}
        role="status"
        data-testid={`precheck-${actionType}`}
      >
        {preCheckText}
      </p>
      {disabledReason !== undefined && (
        <p id={disabledId} className="hint">
          {disabledReason}
        </p>
      )}
      {outcome !== null && (
        <p id={outcomeId} className="outcome" role="status" data-testid={`outcome-${actionType}`}>
          {outcome.reason !== undefined
            ? `Action ${outcome.state}: ${outcome.reason}`
            : `Action ${outcome.state}`}
        </p>
      )}
    </div>
  );
}
