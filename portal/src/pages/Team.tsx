// Команда: участники, роли, приглашения.

import { useState } from "react";

import { orgsApi } from "../api";
import { useAuth } from "../auth";
import { usePolling } from "../hooks";
import { Badge, Modal, Spinner } from "../components/Layout";
import type { Invite } from "../types";

export function TeamPage() {
  const { org } = useAuth();
  const members = usePolling(() => orgsApi.members(), 15000);
  const invites = usePolling(() => orgsApi.invites(), 15000);
  const [inviting, setInviting] = useState(false);
  const canManage = org?.role === "owner" || org?.role === "operator";
  const isOwner = org?.role === "owner";

  if (members.error) return <div className="error-box">{members.error}</div>;
  if (!members.data) return <Spinner />;

  return (
    <>
      <div className="page-head">
        <h1>Команда</h1>
        {canManage ? <button className="btn" onClick={() => setInviting(true)}>+ Пригласить</button> : null}
      </div>
      <table>
        <thead>
          <tr><th>Имя</th><th>E-mail</th><th>Роль</th><th>В организации с</th><th /></tr>
        </thead>
        <tbody>
          {members.data.map((member) => (
            <tr key={member.user_id}>
              <td>{member.name}</td>
              <td className="muted">{member.email}</td>
              <td>
                <Badge tone={member.role === "owner" ? "ok" : member.role === "operator" ? "warn" : "muted"}>
                  {member.role}
                </Badge>
              </td>
              <td className="muted">{new Date(member.created_at).toLocaleDateString("ru-RU")}</td>
              <td>
                {isOwner && member.role !== "owner" ? (
                  <div className="btn-row" style={{ justifyContent: "flex-end" }}>
                    <select
                      value={member.role}
                      onChange={async (event) => {
                        await orgsApi.changeRole(member.user_id, event.target.value);
                        void members.reload();
                      }}
                    >
                      <option value="operator">operator</option>
                      <option value="viewer">viewer</option>
                    </select>
                    <button
                      className="btn-danger"
                      onClick={async () => {
                        await orgsApi.removeMember(member.user_id);
                        void members.reload();
                      }}
                    >
                      Удалить
                    </button>
                  </div>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h2>Приглашения</h2>
      {!invites.data ? (
        <Spinner />
      ) : invites.data.length === 0 ? (
        <p className="muted">Приглашений нет.</p>
      ) : (
        <table>
          <thead>
            <tr><th>E-mail</th><th>Роль</th><th>Создано</th><th>Истекает</th><th>Статус</th><th /></tr>
          </thead>
          <tbody>
            {invites.data.map((invite) => (
              <tr key={invite.id}>
                <td>{invite.email}</td>
                <td className="muted">{invite.role}</td>
                <td className="muted">{new Date(invite.created_at).toLocaleDateString("ru-RU")}</td>
                <td className="muted">{new Date(invite.expires_at).toLocaleDateString("ru-RU")}</td>
                <td>
                  {invite.accepted_at ? (
                    <Badge tone="ok">принято</Badge>
                  ) : invite.revoked ? (
                    <Badge tone="bad">отозвано</Badge>
                  ) : (
                    <Badge tone="warn">ожидает</Badge>
                  )}
                </td>
                <td>
                  {canManage && !invite.accepted_at && !invite.revoked ? (
                    <button
                      className="btn-danger"
                      onClick={async () => {
                        await orgsApi.revokeInvite(invite.id);
                        void invites.reload();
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

      {inviting ? (
        <InviteModal
          onClose={() => setInviting(false)}
          onDone={(invite) => {
            setInviting(false);
            if (invite.url) window.prompt("Ссылка приглашения (также отправлена письмом):", invite.url);
            void invites.reload();
          }}
        />
      ) : null}
    </>
  );
}

function InviteModal({ onClose, onDone }: { onClose: () => void; onDone: (invite: Invite) => void }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("viewer");
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setError(null);
    try {
      const invite = await orgsApi.createInvite(email, role);
      onDone(invite);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Ошибка");
    }
  };

  return (
    <Modal title="Пригласить участника" onClose={onClose}>
      <div className="field">
        <label>E-mail</label>
        <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
      </div>
      <div className="field">
        <label>Роль</label>
        <select value={role} onChange={(e) => setRole(e.target.value)}>
          <option value="viewer">viewer — только просмотр</option>
          <option value="operator">operator — управление станциями и составом</option>
        </select>
      </div>
      {error ? <div className="error-box">{error}</div> : null}
      <div className="btn-row" style={{ justifyContent: "flex-end" }}>
        <button className="btn-ghost" onClick={onClose}>Отмена</button>
        <button className="btn" onClick={() => void submit()}>Отправить приглашение</button>
      </div>
    </Modal>
  );
}
