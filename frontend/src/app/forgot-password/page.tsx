"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { AuthShell, bigButton, bigInput } from "@/components/AuthShell";
import { Alert, Button, Field, Input, useAction } from "@/components/ui";
import { api } from "@/lib/api";

function ForgotForm() {
  const params = useSearchParams();
  const [email, setEmail] = useState(params.get("email") ?? "");
  const [sent, setSent] = useState(false);
  const { busy, error, run } = useAction();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = await run(async () => {
      await api("/auth/forgot-password", { body: { email } });
      return true;
    });
    if (ok) setSent(true);
  };

  const back = (
    <p className="text-sm">
      <Link href="/login" className="font-medium text-brand-700 hover:text-brand-800">Back to sign in</Link>
    </p>
  );

  if (sent) {
    return (
      <AuthShell title="Check your email" subtitle={<>If <strong className="text-ink">{email}</strong> has an Apex account, we&apos;ve sent a link to choose a new password. It works for 30 minutes.</>} footer={back}>
        <Alert kind="info">Nothing arrived after a few minutes? Check your spam folder, or ask your system administrator to reset your password.</Alert>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Forgot your password?" subtitle="Enter your work email and we'll send you a link to choose a new one." footer={back}>
      <form onSubmit={submit} className="space-y-5">
        <Alert>{error}</Alert>
        <Field label="Work email">
          <Input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required className={bigInput} />
        </Field>
        <Button type="submit" disabled={busy} className={bigButton}>{busy ? "Sending…" : "Send reset link"}</Button>
      </form>
    </AuthShell>
  );
}

export default function ForgotPasswordPage() {
  return (
    <Suspense>
      <ForgotForm />
    </Suspense>
  );
}
