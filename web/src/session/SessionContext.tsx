import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError, api } from "../api/client";
import type { Session } from "../api/types";

// The session lives on the server (signed HttpOnly cookie). This context only mirrors it so the UI
// can shape itself. Roles here decide what the UI offers; the action service and ERPNext decide.

export type SessionStatus = "loading" | "anonymous" | "signed-in";

interface SessionContextValue {
  status: SessionStatus;
  session: Session | null;
  error: string | null;
  signIn: (userCode: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const SessionContext = createContext<SessionContextValue | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<SessionStatus>("loading");
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const current = await api.session();
        if (cancelled) return;
        setSession(current);
        setStatus("signed-in");
      } catch (caught: unknown) {
        if (cancelled) return;
        setSession(null);
        setStatus("anonymous");
        if (!(caught instanceof ApiError) || caught.status !== 401) {
          setError(caught instanceof Error ? caught.message : "Could not load the session");
        }
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, []);

  const signIn = useCallback(async (userCode: string) => {
    setError(null);
    const created = await api.createSession(userCode);
    setSession(created);
    setStatus("signed-in");
  }, []);

  const signOut = useCallback(async () => {
    try {
      await api.deleteSession();
    } finally {
      setSession(null);
      setStatus("anonymous");
    }
  }, []);

  const value = useMemo<SessionContextValue>(
    () => ({ status, session, error, signIn, signOut }),
    [status, session, error, signIn, signOut],
  );

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (value === null) {
    throw new Error("useSession must be used inside SessionProvider");
  }
  return value;
}

export function hasAnyRole(session: Session | null, roles: readonly string[]): boolean {
  if (session === null) return false;
  return roles.some((role) => session.roles.includes(role));
}
