"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AuthShell, bigButton, bigInput } from "@/components/AuthShell";
import { NewPasswordFields, passwordReady } from "@/components/NewPasswordFields";
import { Alert, Button, Field, Input, useAction } from "@/components/ui";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";

/** Required after an administrator set the password (new account or admin reset); also reachable from the user menu. */
export default function ChangePasswordPage() {
  const { me, loading, login, logout } = useAuth();
  const router = useRouter();
  const [current, setCurrent] = useState("");
  const [pw, setPw] = useState("");
  const [confirm, setConfirm] = useState("");
  const { busy, error, run } = useAction();

  useEffect(() => {
    if (!loading && !me) router.replace("/login");
  }, [loading, me, router]);
  if (loading || !me) return <div className="p-8 text-slate-500">Loading…</div>;

  const forced = me.must_change_password;
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = await run(async () => {
      await api("/auth/change-password", { body: { current_password: current, new_password: pw } });
      // Changing the password revokes the current token, so sign straight back in.
      await login(me.email, pw);
      return true;
    });
    if (ok) router.replace("/");
  };

  return (
    <AuthShell
      title={forced ? "Set your own password" : "Change password"}
      subtitle={forced ? <>Welcome, {me.full_name}. Your administrator gave you a temporary password; choose your own to continue.</> : "You'll stay signed in here and be signed out on other devices."}
      footer={
        <p className="text-sm">
          {forced ? (
            <button type="button" onClick={logout} className="font-medium text-brand-700 hover:text-brand-800">Sign out</button>
          ) : (
            <button type="button" onClick={() => router.back()} className="font-medium text-brand-700 hover:text-brand-800">Cancel</button>
          )}
        </p>
      }
    >
      <form onSubmit={submit} className="space-y-5">
        <Alert>{error}</Alert>
        <Field label={forced ? "Temporary password" : "Current password"}>
          <Input type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required className={bigInput} />
        </Field>
        <NewPasswordFields pw={pw} confirm={confirm} onPw={setPw} onConfirm={setConfirm} />
        <Button type="submit" disabled={busy || !current || !passwordReady(pw, confirm)} className={bigButton}>{busy ? "Saving…" : "Save password"}</Button>
      </form>
    </AuthShell>
  );
}
