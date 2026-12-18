// Экраны входа/регистрации и служебные страницы (verify/reset/invite).

import { useState, type FormEvent } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { authApi, orgsApi, setTokens } from "../api";
import { useAuth } from "../auth";

function AuthShell({ children, title }: { children: React.ReactNode; title: string }) {
  return (
    <div className="auth-wrap">
      <div className="auth-card">
        <div className="brand">
          <span className="brand-mark">◈</span> ГидроМонитор
        </div>
        <h1>{title}</h1>
        {children}
      </div>
    </div>
  );
}

export function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(email, password);
      navigate("/");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Ошибка входа");
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthShell title="Вход">
      <form onSubmit={submit}>
        <div className="field">
          <label>E-mail</label>
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus />
        </div>
        <div className="field">
          <label>Пароль</label>
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        </div>
        {error ? <div className="error-box">{error}</div> : null}
        <button className="btn" style={{ width: "100%", marginTop: 8 }} disabled={busy}>
          {busy ? "Вход…" : "Войти"}
        </button>
      </form>
      <p className="muted" style={{ textAlign: "center", marginBottom: 0 }}>
        <a href="/reset">Забыли пароль?</a> · <a href="/register">Создать организацию</a> · <a href="/showcase">Витрина</a>
      </p>
    </AuthShell>
  );
}

export function RegisterPage() {
  const navigate = useNavigate();
  const [orgName, setOrgName] = useState("");
  const [userName, setUserName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await orgsApi.register({ org_name: orgName, email, password, user_name: userName });
      const tokens = await authApi.login(email, password);
      setTokens(tokens.access_token, tokens.refresh_token);
      navigate("/");
      window.location.reload();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Ошибка регистрации");
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthShell title="Регистрация организации">
      <form onSubmit={submit}>
        <div className="field">
          <label>Название организации</label>
          <input value={orgName} onChange={(e) => setOrgName(e.target.value)} required minLength={2} />
        </div>
        <div className="field">
          <label>Ваше имя</label>
          <input value={userName} onChange={(e) => setUserName(e.target.value)} required minLength={2} />
        </div>
        <div className="field">
          <label>E-mail</label>
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
        </div>
        <div className="field">
          <label>Пароль (8+ символов, буквы и цифры)</label>
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={8} />
        </div>
        {error ? <div className="error-box">{error}</div> : null}
        <button className="btn" style={{ width: "100%", marginTop: 8 }} disabled={busy}>
          {busy ? "Создание…" : "Создать организацию"}
        </button>
      </form>
      <p className="muted" style={{ textAlign: "center" }}>
        Уже есть аккаунт? <a href="/login">Войти</a>
      </p>
    </AuthShell>
  );
}

export function VerifyPage() {
  const [params] = useSearchParams();
  const [status, setStatus] = useState<"pending" | "ok" | "error">("pending");

  useState(() => {
    const token = params.get("token") ?? "";
    authApi
      .confirmVerification(token)
      .then(() => setStatus("ok"))
      .catch(() => setStatus("error"));
  });

  return (
    <AuthShell title="Подтверждение e-mail">
      {status === "pending" ? <p className="muted">Проверяем токен…</p> : null}
      {status === "ok" ? <div className="ok-box">E-mail подтверждён.</div> : null}
      {status === "error" ? <div className="error-box">Токен недействителен или истёк.</div> : null}
      <p style={{ textAlign: "center" }}>
        <a href="/">На главную</a>
      </p>
    </AuthShell>
  );
}

export function ResetPage() {
  const [params] = useSearchParams();
  const [token, setToken] = useState(params.get("token") ?? "");
  const [password, setPassword] = useState("");
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    try {
      if (token) {
        await authApi.confirmReset(token, password);
        setDone(true);
      } else {
        return; // этап запроса обрабатывается полем ниже
      }
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Ошибка");
    }
  };

  return (
    <AuthShell title="Сброс пароля">
      {done ? (
        <>
          <div className="ok-box">Пароль изменён. Войдите с новым паролем.</div>
          <p style={{ textAlign: "center" }}>
            <a href="/login">Войти</a>
          </p>
        </>
      ) : (
        <form onSubmit={submit}>
          <div className="field">
            <label>Токен из письма</label>
            <input value={token} onChange={(e) => setToken(e.target.value)} required />
          </div>
          <div className="field">
            <label>Новый пароль</label>
            <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={8} />
          </div>
          {error ? <div className="error-box">{error}</div> : null}
          <button className="btn" style={{ width: "100%" }}>Установить пароль</button>
        </form>
      )}
    </AuthShell>
  );
}

export function InvitePage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const { user, refreshUser } = useAuth();
  const navigate = useNavigate();
  const [status, setStatus] = useState<string | null>(null);

  const accept = async () => {
    try {
      await orgsApi.acceptInvite(token);
      await refreshUser();
      navigate("/");
    } catch (exc) {
      setStatus(exc instanceof Error ? exc.message : "Ошибка");
    }
  };

  return (
    <AuthShell title="Приглашение в организацию">
      {user ? (
        <>
          <p className="muted">Вы вошли как {user.email}.</p>
          <button className="btn" style={{ width: "100%" }} onClick={() => void accept()}>
            Принять приглашение
          </button>
          {status ? <div className="error-box">{status}</div> : null}
        </>
      ) : (
        <>
          <p>
            Чтобы присоединиться, войдите или <a href="/register">зарегистрируйтесь</a> с адресом,
            на который пришло приглашение — оно применится автоматически.
          </p>
        </>
      )}
    </AuthShell>
  );
}
