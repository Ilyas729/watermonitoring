// Контекст аутентификации: текущий пользователь, организация, мультиорг-переключение.

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { authApi, setTokens } from "./api";
import type { OrgInfo, UserMe } from "./types";

interface AuthState {
  user: UserMe | null;
  org: OrgInfo | null;
  memberships: OrgInfo[];
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  switchOrg: (orgId: string) => Promise<void>;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserMe | null>(null);
  const [org, setOrg] = useState<OrgInfo | null>(null);
  const [loading, setLoading] = useState(true);

  const refreshUser = useCallback(async () => {
    try {
      const me = await authApi.me();
      setUser(me);
      const stored = localStorage.getItem("gm.org");
      const current = me.memberships.find((m) => m.org_id === stored) ?? me.memberships[0] ?? null;
      setOrg(current);
      if (current) localStorage.setItem("gm.org", current.org_id);
      else localStorage.removeItem("gm.org");
    } catch {
      setUser(null);
      setOrg(null);
      setTokens(null, null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshUser();
  }, [refreshUser]);

  const login = useCallback(
    async (email: string, password: string) => {
      const response = await authApi.login(email, password);
      setTokens(response.access_token, response.refresh_token);
      localStorage.removeItem("gm.org");
      await refreshUser();
    },
    [refreshUser],
  );

  const logout = useCallback(async () => {
    const refresh = localStorage.getItem("gm.refresh");
    if (refresh) {
      try {
        await authApi.logout(refresh);
      } catch {
        /* сессия могла уже истечь */
      }
    }
    setTokens(null, null);
    localStorage.removeItem("gm.org");
    setUser(null);
    setOrg(null);
  }, []);

  const switchOrg = useCallback(
    async (orgId: string) => {
      const response = await authApi.switch(orgId);
      localStorage.setItem("gm.org", orgId);
      setTokens(response.access_token, null); // refresh уже в хранилище
      await refreshUser();
    },
    [refreshUser],
  );

  const value = useMemo<AuthState>(
    () => ({
      user,
      org,
      memberships: user?.memberships ?? [],
      loading,
      login,
      logout,
      switchOrg,
      refreshUser,
    }),
    [user, org, loading, login, logout, switchOrg, refreshUser],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth вне AuthProvider");
  return context;
}
