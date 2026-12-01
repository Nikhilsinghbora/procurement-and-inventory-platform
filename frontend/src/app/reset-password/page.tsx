"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { AuthShell, bigButton } from "@/components/AuthShell";
import { NewPasswordFields, passwordReady } from "@/components/NewPasswordFields";
import { Alert, Button, useAction } from "@/components/ui";
import { api } from "@/lib/api";

function ResetForm() {
  const token = useSearchParams().get("token") ?? "";
  const [pw, setPw] = useState("");
  const [confirm, setConfirm] = useState("");
  const [done, setDone] = useState(false);
  const { busy, error, run } = useAction();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = await run(async () => {
      await api("/auth/reset-password", { body: { token, new_password: pw } });
      return true;
    });
    if (ok) setDone(true);
  };

  const signIn = (
    <Link href="/login" className="inline-flex h-12 w-full items-center justify-center rounded-[10px] bg-brand-600 text-[15px] font-semibold text-white hover:bg-brand-700">
      Go to sign in
    </Link>
  );

  if (done) {
    return (
      <AuthShell title="Password changed" subtitle="Sign in with your new password. You've been signed out on every other device.">
        {signIn}
      </AuthShell>
    );
  }
  if (!token) {
    return (
      <AuthShell title="Link incomplete" subtitle="This page needs the full link from the reset email. Open it again, or ask for a new one.">
        <Link href="/forgot-password" className="text-sm font-medium text-brand-700 hover:text-brand-800">Send a new reset link</Link>
      </AuthShell>
    );
  }

  return (
    <AuthShell
      title="Choose a new password"
      subtitle="Pick something you don't use anywhere else."
      footer={<p className="text-sm"><Link href="/forgot-password" className="font-medium text-brand-700 hover:text-brand-800">Link expired? Send a new one</Link></p>}
    >
      <form onSubmit={submit} className="space-y-5">
        <Alert>{error}</Alert>
        <NewPasswordFields pw={pw} confirm={confirm} onPw={setPw} onConfirm={setConfirm} />
        <Button type="submit" disabled={busy || !passwordReady(pw, confirm)} className={bigButton}>{busy ? "Saving…" : "Save new password"}</Button>
      </form>
    </AuthShell>
  );
}

export default function ResetPasswordPage() {
  return (
    <Suspense>
      <ResetForm />
    </Suspense>
  );
}
