"use client";

import { useState } from "react";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, Table, td, useAction } from "@/components/ui";
import { api, Page, User } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, useApi } from "@/lib/hooks";

type RoleFull = { code: string; name: string; permissions: { code: string; description: string }[] };
type Perm = { code: string; description: string };

export default function UsersPage() {
  const { can } = useAuth();
  const [q, setQ] = useState("");
  const users = useApi<Page<User>>("/users", { q, limit: 200 });
  const roles = useApi<RoleFull[]>("/roles");
  const perms = useApi<Perm[]>("/permissions");
  const [editing, setEditing] = useState<User | "new" | null>(null);
  const [tab, setTab] = useState<"users" | "roles">("users");
  const manage = can("users.manage");

  return (
    <>
      <PageHeader title="Users & roles" subtitle="Apex has no self sign-up. Add each person here; their role decides what they see and can approve." actions={manage && tab === "users" && <Button onClick={() => setEditing("new")}>New user</Button>} />
      <div className="mb-4 flex gap-1 border-b border-slate-200">
        {(["users", "roles"] as const).map((t) => (
          <button key={t} onClick={() => setTab(t)} className={`-mb-px border-b-2 px-3 py-2 text-sm capitalize ${tab === t ? "border-brand-600 font-medium text-brand-700" : "border-transparent text-slate-500"}`}>{t === "roles" ? "Role permissions" : "Users"}</button>
        ))}
      </div>
      {tab === "users" ? (
        <>
          <Input placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} className="mb-4 max-w-xs" />
          <Alert>{users.error}</Alert>
          <Table head={["Name", "Email", "Employee code", "Roles", "Status", "Last login", ""]} empty={users.data?.items.length === 0}>
            {users.data?.items.map((u) => (
              <tr key={u.id}>
                <td className={td}>{u.full_name}</td>
                <td className={td}>{u.email}</td>
                <td className={td}>{u.employee_code ?? "—"}</td>
                <td className={td}><div className="flex flex-wrap gap-1">{u.roles.map((r) => <Badge key={r.code} tone="indigo">{r.name}</Badge>)}</div></td>
                <td className={td}>{!u.is_active ? <Badge tone="red">Inactive</Badge> : u.must_change_password ? <Badge tone="amber">Must change password</Badge> : <Badge tone="green">Active</Badge>}</td>
                <td className={`${td} text-xs text-slate-500`}>{fmtDate(u.last_login_at)}</td>
                <td className={td}>{manage && <button className="text-xs text-brand-600" onClick={() => setEditing(u)}>edit</button>}</td>
              </tr>
            ))}
          </Table>
        </>
      ) : (
        <RolePermissions roles={roles.data ?? []} perms={perms.data ?? []} editable={can("roles.manage")} onSaved={roles.reload} />
      )}
      {editing && <UserModal user={editing === "new" ? null : editing} roles={roles.data ?? []} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); users.reload(); }} />}
    </>
  );
}

function UserModal({ user, roles, onClose, onSaved }: { user: User | null; roles: RoleFull[]; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState({ email: user?.email ?? "", full_name: user?.full_name ?? "", employee_code: user?.employee_code ?? "", password: "", is_active: user?.is_active ?? true });
  const [roleCodes, setRoleCodes] = useState<string[]>(user?.roles.map((r) => r.code) ?? []);
  const [reason, setReason] = useState("");
  const [newPw, setNewPw] = useState("");
  const { busy, error, run } = useAction();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = user
      ? await run(() => api(`/users/${user.id}`, { method: "PATCH", body: { full_name: f.full_name, is_active: f.is_active, role_codes: roleCodes, reason: reason || null } }))
      : await run(() => api("/users", { body: { email: f.email, full_name: f.full_name, employee_code: f.employee_code || null, password: f.password, role_codes: roleCodes } }));
    if (ok !== undefined) onSaved();
  };
  const resetPw = async () => {
    if (!user) return;
    const ok = await run(async () => { await api(`/users/${user.id}/reset-password`, { body: { new_password: newPw } }); return true; });
    if (ok) { setNewPw(""); alert("Password reset. Their existing sessions were signed out, and they must choose a new password at next sign-in."); }
  };
  const toggle = (c: string) => setRoleCodes((r) => (r.includes(c) ? r.filter((x) => x !== c) : [...r, c]));

  return (
    <Modal open onClose={onClose} title={user ? `Edit ${user.full_name}` : "New user"}>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Email"><Input type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} disabled={!!user} required /></Field>
        <Field label="Full name"><Input value={f.full_name} onChange={(e) => setF({ ...f, full_name: e.target.value })} required /></Field>
        {!user && (
          <>
            <Field label="Employee code"><Input value={f.employee_code} onChange={(e) => setF({ ...f, employee_code: e.target.value })} /></Field>
            <Field label="Temporary password" hint="At least 10 characters. Share it with them privately; they must replace it at first sign-in."><Input type="password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} required minLength={10} /></Field>
          </>
        )}
        <Field label="Roles">
          <div className="grid grid-cols-2 gap-1">
            {roles.map((r) => <label key={r.code} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={roleCodes.includes(r.code)} onChange={() => toggle(r.code)} /> {r.name}</label>)}
          </div>
        </Field>
        {user && (
          <>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.is_active} onChange={(e) => setF({ ...f, is_active: e.target.checked })} /> Active (unticking signs the user out everywhere)</label>
            <Field label="Reason for change"><Input value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
          </>
        )}
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy || roleCodes.length === 0}>Save</Button></div>
      </form>
      {user && (
        <Card className="mt-4">
          <div className="mb-1 text-sm font-semibold">Reset password</div>
          <p className="mb-2 text-xs text-slate-500">Sets a temporary password they must change at next sign-in. Users can also reset their own from the sign-in page.</p>
          <div className="flex gap-2"><Input type="password" placeholder="Temporary password (min 10)" value={newPw} onChange={(e) => setNewPw(e.target.value)} /><Button variant="secondary" disabled={busy || newPw.length < 10} onClick={resetPw}>Reset</Button></div>
        </Card>
      )}
    </Modal>
  );
}

function RolePermissions({ roles, perms, editable, onSaved }: { roles: RoleFull[]; perms: Perm[]; editable: boolean; onSaved: () => void }) {
  const [draft, setDraft] = useState<Record<string, string[]>>({});
  const { busy, error, run } = useAction();
  const current = (r: RoleFull) => draft[r.code] ?? r.permissions.map((p) => p.code);
  const toggle = (r: RoleFull, p: string) => {
    const cur = current(r);
    setDraft({ ...draft, [r.code]: cur.includes(p) ? cur.filter((x) => x !== p) : [...cur, p] });
  };
  const save = async (r: RoleFull) => {
    const reason = prompt(`Reason for changing ${r.name} permissions?`);
    if (!reason) return;
    if (await run(() => api(`/roles/${r.code}/permissions`, { method: "PUT", body: { permission_codes: current(r), reason } }))) {
      const d = { ...draft };
      delete d[r.code];
      setDraft(d);
      onSaved();
    }
  };
  return (
    <>
      <Alert kind="info">These are the seeded defaults. The final role-to-permission mapping still needs Apex sign-off (see docs/decisions.md).</Alert>
      <div className="mt-3"><Alert>{error}</Alert></div>
      <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200 bg-white">
        <table className="text-xs">
          <thead className="bg-slate-50">
            <tr>
              <th className="px-2 py-2 text-left">Permission</th>
              {roles.map((r) => <th key={r.code} className="px-2 py-2 text-center font-medium" title={r.code}>{r.name}</th>)}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {perms.map((p) => (
              <tr key={p.code}>
                <td className="px-2 py-1.5"><div className="font-mono">{p.code}</div><div className="text-slate-400">{p.description}</div></td>
                {roles.map((r) => (
                  <td key={r.code} className="px-2 text-center">
                    <input type="checkbox" checked={current(r).includes(p.code)} disabled={!editable || r.code === "SYSTEM_ADMIN"} onChange={() => toggle(r, p.code)} />
                  </td>
                ))}
              </tr>
            ))}
            {editable && (
              <tr>
                <td />
                {roles.map((r) => <td key={r.code} className="px-2 py-2 text-center">{draft[r.code] && <Button className="!px-2 !py-0.5 text-xs" disabled={busy} onClick={() => save(r)}>Save</Button>}</td>)}
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}
