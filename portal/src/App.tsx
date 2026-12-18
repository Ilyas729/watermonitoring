// Маршрутизация портала: 9 основных экранов + служебные страницы.

import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { useAuth } from "./auth";
import { Layout, Spinner } from "./components/Layout";
import { AuditPage } from "./pages/Audit";
import { DashboardPage } from "./pages/Dashboard";
import { InvitePage, LoginPage, RegisterPage, ResetPage, VerifyPage } from "./pages/AuthPages";
import { OperatorPage } from "./pages/Operator";
import { ReportsPage } from "./pages/Reports";
import { SandboxPage } from "./pages/Sandbox";
import { SettingsPage } from "./pages/Settings";
import { ShowcasePage } from "./pages/Showcase";
import { StationDetailPage } from "./pages/StationDetail";
import { StationsPage } from "./pages/Stations";
import { TeamPage } from "./pages/Team";
import { UsagePage } from "./pages/Usage";

function Protected({ children }: { children: React.ReactNode }) {
  const { user, org, loading } = useAuth();
  if (loading) return <Spinner />;
  if (!user) return <Navigate to="/login" replace />;
  // Платформенный оператор без организации работает только в панели (B3).
  if (!org && user.is_operator) return <Navigate to="/operator" replace />;
  if (!org) return <Navigate to="/login" replace />;
  return <Layout>{children}</Layout>;
}

function ProtectedOperator({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  if (loading) return <Spinner />;
  if (!user) return <Navigate to="/login" replace />;
  return <Layout>{children}</Layout>;
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/verify" element={<VerifyPage />} />
        <Route path="/reset" element={<ResetPage />} />
        <Route path="/invite" element={<InvitePage />} />
        {/* Витрина (§6/§12): публичная страница, без доступа к тенантам */}
        <Route path="/showcase" element={<ShowcasePage />} />
        <Route path="/" element={<Protected><DashboardPage /></Protected>} />
        <Route path="/stations" element={<Protected><StationsPage /></Protected>} />
        <Route path="/stations/:id" element={<Protected><StationDetailPage /></Protected>} />
        <Route path="/reports" element={<Protected><ReportsPage /></Protected>} />
        <Route path="/team" element={<Protected><TeamPage /></Protected>} />
        <Route path="/usage" element={<Protected><UsagePage /></Protected>} />
        <Route path="/sandbox" element={<Protected><SandboxPage /></Protected>} />
        <Route path="/audit" element={<Protected><AuditPage /></Protected>} />
        <Route path="/settings" element={<Protected><SettingsPage /></Protected>} />
        <Route path="/operator" element={<ProtectedOperator><OperatorPage /></ProtectedOperator>} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
