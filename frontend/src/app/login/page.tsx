"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { AuthShell, bigButton, bigInput, InfoNote } from "@/components/AuthShell";
import { Alert, Button, Field, Input, useAction } from "@/components/ui";
import { useAuth } from "@/lib/auth";

export default function LoginPage() {
  const { login } = useAuth();
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const { busy, error, run } = useAction();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const me = await run(() => login(email, password));
    if (me) router.replace(me.must_change_password ? "/change-password" : "/");
  };

  return (
    <AuthShell
      title="Sign in"
      subtitle="Use the work account your administrator created for you."
      footer={<InfoNote>No account yet? Apex has no public sign-up. Ask your system administrator to add you with the right role.</InfoNote>}
    >
      <form onSubmit={submit} className="space-y-5">
        <Alert>{error}</Alert>
        <Field label="Work email">
          <Input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required className={bigInput} />
        </Field>
        <div>
          <div className="mb-1.5 flex items-baseline justify-between">
            <label htmlFor="password" className="text-[13px] font-semibold text-slate-700">Password</label>
            <Link href={`/forgot-password${email ? `?email=${encodeURIComponent(email)}` : ""}`} className="text-sm font-medium text-brand-700 hover:text-brand-800">
              Forgot password?
            </Link>
          </div>
          <Input id="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required className={bigInput} />
        </div>
        <Button type="submit" disabled={busy} className={bigButton}>{busy ? "Signing in…" : "Sign in"}</Button>
      </form>
    </AuthShell>
  );
}
