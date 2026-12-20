import { useEffect, useRef, type ReactNode } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { useSession } from "../session/SessionContext";
import { LiveRegionProvider } from "./LiveRegion";

// Landmarks: header (banner), nav, main. The skip link is the first focusable element.
// Focus moves to main when the route changes, so keyboard and screen reader users start at the page.

export function Layout({ children }: { children: ReactNode }) {
  const { session, signOut } = useSession();
  const location = useLocation();
  const navigate = useNavigate();
  const mainRef = useRef<HTMLElement | null>(null);
  const previousPath = useRef(location.pathname);

  useEffect(() => {
    if (previousPath.current !== location.pathname) {
      previousPath.current = location.pathname;
      mainRef.current?.focus();
    }
  }, [location.pathname]);

  async function handleSignOut() {
    await signOut();
    void navigate("/login", { replace: true });
  }

  return (
    <LiveRegionProvider>
      <div className="app-shell">
        <a className="skip-link" href="#main">
          Skip to main content
        </a>
        <header className="app-header">
          <p className="brand">P2P Control Tower</p>
          <nav aria-label="Primary">
            <ul className="nav-list">
              <li>
                <NavLink to="/inbox">Inbox</NavLink>
              </li>
              <li>
                <NavLink to="/admin">Admin</NavLink>
              </li>
            </ul>
          </nav>
          <div className="user-area">
            {session !== null && (
              <span className="user-code">
                Signed in as <strong>{session.user_code}</strong>
              </span>
            )}
            <button type="button" className="button button-quiet" onClick={() => void handleSignOut()}>
              Sign out
            </button>
          </div>
        </header>
        <main id="main" tabIndex={-1} ref={mainRef} className="app-main">
          {children}
        </main>
      </div>
    </LiveRegionProvider>
  );
}
