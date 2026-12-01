import { bigInput } from "@/components/AuthShell";
import { Field, Input } from "@/components/ui";

export const MIN_PASSWORD = 10;

/** New password + confirmation, with the same rule the API enforces. */
export function NewPasswordFields({ pw, confirm, onPw, onConfirm }: { pw: string; confirm: string; onPw: (v: string) => void; onConfirm: (v: string) => void }) {
  const mismatch = confirm.length > 0 && pw !== confirm;
  return (
    <>
      <Field label="New password" hint={`At least ${MIN_PASSWORD} characters.`}>
        <Input type="password" autoComplete="new-password" value={pw} onChange={(e) => onPw(e.target.value)} required minLength={MIN_PASSWORD} className={bigInput} />
      </Field>
      <Field label="Confirm new password">
        <Input type="password" autoComplete="new-password" value={confirm} onChange={(e) => onConfirm(e.target.value)} required aria-invalid={mismatch} className={bigInput} />
      </Field>
      {mismatch && <p className="-mt-2 text-sm text-red-700">The two passwords don&apos;t match.</p>}
    </>
  );
}

export const passwordReady = (pw: string, confirm: string) => pw.length >= MIN_PASSWORD && pw === confirm;
