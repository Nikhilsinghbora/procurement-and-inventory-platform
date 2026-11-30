"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { Alert, Button, Field, Input, Modal, useAction } from "./ui";

export function ReasonModal({ title, path, onClose, onDone, label = "Reason" }: { title: string; path: string; onClose: () => void; onDone: () => void; label?: string }) {
  const [reason, setReason] = useState("");
  const { busy, error, run } = useAction();
  return (
    <Modal open onClose={onClose} title={title}>
      <form onSubmit={async (e) => { e.preventDefault(); if (await run(() => api(path, { body: { reason } }).then(() => true))) onDone(); }} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label={label}><Input autoFocus value={reason} onChange={(e) => setReason(e.target.value)} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Confirm</Button></div>
      </form>
    </Modal>
  );
}
