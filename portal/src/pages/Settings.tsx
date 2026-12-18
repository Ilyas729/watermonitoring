// Настройки: профиль организации, API-ключи (внешние системы), журнал аудита, e-mail.

import { useState } from "react";

import { authApi, orgsApi } from "../api";
import { useAuth } from "../auth";
import { usePolling } from "../hooks";
import { Badge, Modal, Spinner } from "../components/Layout";
import type { ApiKey } from "../types";

export function SettingsPage() {
  const { org, user, refreshUser } = useAuth();
  const profile = usePolling(() => orgsApi.profile(), 30000);
  const keys = usePolling(() => orgsApi.apiKeys(), 30000);
  const [editing, setEditing] = useState(false);
  const [creatingKey, setCreatingKey] = useState(false);
  const [keyCreated, setKeyCreated] = useState<ApiKey | null>(null);
  const [verifySent, setVerifySent] = useState(false);

  // B7: секция API-ключей и журнал аудита — owner/operator (журнал — отдельный экран).
  const canManage = org?.role === "owner" || org?.role === "operator";

  if (!profile.data) return <Spinner />;

  return (
    <>
      <div className="page-head">
        <h1>Настройки</h1>
        {canManage ? <button className="btn-ghost" onClick={() => setEditing(true)}>Переименовать</button> : null}
      </div>

      <div className="cards">
        <div className="stat-card">
          <div className="stat-label">Организация</div>
          <div className="stat-value" style={{ fontSize: 18 }}>{profile.data.name}</div>
          <div className="stat-note">slug: {profile.data.slug}</div>
        </div>
        <div className="stat-card">
          <div className="stat-label">Тариф</div>
          <div className="stat-value" style={{ fontSize: 18 }}>
            <Badge tone={profile.data.tariff === "pro" ? "ok" : "muted"}>
              {profile.data.tariff === "pro" ? "PRO" : "FREE"}
            </Badge>
          </div>
          <div className="stat-note">
            создана {new Date(profile.data.created_at).toLocaleDateString("ru-RU")} ·{" "}
            <a className="link" href="/usage">потребление и квоты</a>
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-label">Аккаунт</div>
          <div className="stat-value" style={{ fontSize: 18 }}>{user?.name}</div>
          <div className="stat-note">
            {user?.email}{" "}
            {user?.email_verified ? (
              <Badge tone="ok">e-mail подтверждён</Badge>
            ) : (
              <button
                className="btn-ghost"
                onClick={async () => {
                  await authApi.requestVerification();
                  setVerifySent(true);
                }}
              >
                подтвердить e-mail
              </button>
            )}
          </div>
        </div>
      </div>
      {verifySent ? <div className="ok-box">Письмо отправлено — ссылка в консоли сервиса auth (EMAIL_TRANSPORT=console) или в Mailpit.</div> : null}

      {canManage ? (
        <>
          <h2>API-ключи (внешние системы-потребители данных)</h2>
          <p className="muted">
            Ключ передаётся в заголовке <code>X-Api-Key</code> к эндпоинтам рядов/пропусков/полноты.
          </p>
          <div className="btn-row" style={{ marginBottom: 10 }}>
            <button className="btn" onClick={() => setCreatingKey(true)}>+ Ключ</button>
          </div>
          {!keys.data ? (
            <Spinner />
          ) : keys.data.length === 0 ? (
            <p className="muted">Ключей нет.</p>
          ) : (
        <table>
          <thead>
            <tr><th>Название</th><th>Префикс</th><th>Создан</th><th>Последнее использование</th><th>Статус</th><th /></tr>
          </thead>
          <tbody>
            {keys.data.map((key) => (
              <tr key={key.id}>
                <td>{key.name}</td>
                <td className="muted">{key.key_prefix}…</td>
                <td className="muted">{new Date(key.created_at).toLocaleDateString("ru-RU")}</td>
                <td className="muted">{key.last_used_at ? new Date(key.last_used_at).toLocaleString("ru-RU") : "—"}</td>
                <td>
                  {key.revoked_at ? <Badge tone="bad">отозван</Badge> : <Badge tone="ok">активен</Badge>}
                </td>
                <td>
                  {canManage && !key.revoked_at ? (
                    <button
                      className="btn-danger"
                      onClick={async () => {
                        await orgsApi.revokeApiKey(key.id);
                        void keys.reload();
                      }}
                    >
                      Отозвать
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
        </>
      ) : null}

      {editing ? (
        <Modal title="Переименовать организацию" onClose={() => setEditing(false)}>
          <RenameForm
            current={profile.data.name}
            onDone={() => {
              setEditing(false);
              void profile.reload();
            }}
          />
        </Modal>
      ) : null}
      {creatingKey ? (
        <Modal title="Новый API-ключ" onClose={() => setCreatingKey(false)}>
          <CreateKeyForm
            onDone={(key) => {
              setCreatingKey(false);
              setKeyCreated(key);
              void keys.reload();
            }}
          />
        </Modal>
      ) : null}
      {keyCreated ? (
        <Modal title="Ключ создан" onClose={() => setKeyCreated(null)}>
          <p>Секретный ключ показывается <b>один раз</b>:</p>
          <div className="token-box">{keyCreated.key}</div>
          <div className="btn-row" style={{ justifyContent: "flex-end", marginTop: 10 }}>
            <button className="btn" onClick={() => setKeyCreated(null)}>Готово</button>
          </div>
        </Modal>
      ) : null}
    </>
  );
}

function RenameForm({ current, onDone }: { current: string; onDone: () => void }) {
  const [name, setName] = useState(current);
  return (
    <>
      <div className="field">
        <label>Название</label>
        <input value={name} onChange={(e) => setName(e.target.value)} minLength={2} />
      </div>
      <div className="btn-row" style={{ justifyContent: "flex-end" }}>
        <button
          className="btn"
          onClick={async () => {
            await orgsApi.update({ name });
            onDone();
          }}
        >
          Сохранить
        </button>
      </div>
    </>
  );
}

function CreateKeyForm({ onDone }: { onDone: (key: ApiKey) => void }) {
  const [name, setName] = useState("");
  return (
    <>
      <div className="field">
        <label>Название ключа</label>
        <input value={name} onChange={(e) => setName(e.target.value)} minLength={2} />
      </div>
      <div className="btn-row" style={{ justifyContent: "flex-end" }}>
        <button
          className="btn"
          disabled={name.length < 2}
          onClick={async () => onDone(await orgsApi.createApiKey(name))}
        >
          Создать
        </button>
      </div>
    </>
  );
}
