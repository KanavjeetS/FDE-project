import { useEffect, useId, useState, type SyntheticEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "../../api/client";
import type { UserOption } from "../../api/types";
import { useSession } from "../../session/SessionContext";

// Development sign-in (W6): pick a person from the enabled users. Keycloak is deferred.

export function LoginPage() {
  const { signIn } = useSession();
  const navigate = useNavigate();
  const location = useLocation();
  const selectId = useId();
  const loadErrorId = useId();
  const submitErrorId = useId();

  const [users, setUsers] = useState<UserOption[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [choice, setChoice] = useState("");
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const list = await api.users();
        if (!cancelled) setUsers(list);
      } catch (error: unknown) {
        if (!cancelled) {
          setLoadError(error instanceof Error ? error.message : "Could not load the list of people");
        }
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleSubmit(event: SyntheticEvent<HTMLFormElement>) {
    event.preventDefault();
    if (choice === "") return;
    setBusy(true);
    setSubmitError(null);
    try {
      await signIn(choice);
      const from = (location.state as { from?: string } | null)?.from ?? "/inbox";
      void navigate(from, { replace: true });
    } catch (error: unknown) {
      setSubmitError(error instanceof Error ? error.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  }

  const describedBy = loadError !== null ? loadErrorId : undefined;

  return (
    <section className="login" aria-labelledby="login-heading">
      <h1 id="login-heading">P2P Control Tower</h1>
      <h2>Sign in</h2>
      <p>Development sign-in for the local stack. Choose the person you are acting as.</p>
      {loadError !== null && (
        <p role="alert" id={loadErrorId} className="error">
          {loadError}
        </p>
      )}
      <form onSubmit={(event) => void handleSubmit(event)} className="stack">
        <div className="field">
          <label htmlFor={selectId}>Person</label>
          <select
            id={selectId}
            data-testid="login-person"
            value={choice}
            onChange={(event) => { setChoice(event.target.value); }}
            disabled={users === null || busy}
            aria-describedby={describedBy}
            required
          >
            <option value="">Choose a person</option>
            {(users ?? []).map((user) => (
              <option key={user.user_code} value={user.user_code}>
                {user.user_code} ({user.roles.join(", ")})
              </option>
            ))}
          </select>
        </div>
        <div>
          <button type="submit" className="button" data-testid="login-submit" disabled={choice === "" || busy}>
            Sign in
          </button>
        </div>
        {submitError !== null && (
          <p role="alert" id={submitErrorId} className="error">
            {submitError}
          </p>
        )}
      </form>
    </section>
  );
}
