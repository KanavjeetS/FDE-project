import { Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { Layout } from "./components/Layout";
import { AdminPage } from "./pages/Admin/AdminPage";
import { InboxPage } from "./pages/Inbox/InboxPage";
import { LoginPage } from "./pages/Login/LoginPage";
import { PurchaseOrderPage } from "./pages/PurchaseOrder/PurchaseOrderPage";
import { SupplierPage } from "./pages/Supplier/SupplierPage";
import { SessionProvider, useSession } from "./session/SessionContext";

// Every page except sign-in needs a session. An anonymous visitor goes to /login and comes back.

function RequireSession() {
  const { status } = useSession();
  const location = useLocation();

  if (status === "loading") {
    return <p className="loading">Loading the workbench...</p>;
  }
  if (status === "anonymous") {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return (
    <Layout>
      <Outlet />
    </Layout>
  );
}

function NotFound() {
  return (
    <section>
      <h1>Page not found</h1>
      <p>
        <a href="/inbox">Go to the exception inbox</a>
      </p>
    </section>
  );
}

export function App() {
  return (
    <SessionProvider>
      <Routes>
        <Route path="/" element={<Navigate to="/inbox" replace />} />
        <Route path="/login" element={<LoginPage />} />
        <Route element={<RequireSession />}>
          <Route path="/inbox" element={<InboxPage />} />
          <Route path="/suppliers/:supplierId" element={<SupplierPage />} />
          <Route path="/purchase-orders/:poId" element={<PurchaseOrderPage />} />
          <Route path="/admin" element={<AdminPage />} />
        </Route>
        <Route path="*" element={<NotFound />} />
      </Routes>
    </SessionProvider>
  );
}
