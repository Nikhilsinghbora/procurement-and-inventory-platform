"use client";

import { useState } from "react";
import { Alert, Badge, Button, Card, Input, PageHeader, useAction } from "@/components/ui";
import { api, Setting } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, useApi } from "@/lib/hooks";

export default function SettingsPage() {
  const { can } = useAuth();
  const list = useApi<Setting[]>("/settings");
  return (
    <>
      <PageHeader title="Settings" subtitle="Business policy that Apex still has to confirm is kept here as configuration, not code. Every change is audited." />
      <Alert>{list.error}</Alert>
      <div className="space-y-3">
        {list.data?.map((s) => <Row key={s.key} s={s} editable={can("settings.manage")} onSaved={list.setData} />)}
      </div>
    </>
  );
}

function Row({ s, editable, onSaved }: { s: Setting; editable: boolean; onSaved: (x: Setting[]) => void }) {
  const [value, setValue] = useState(String(s.value));
  const [reason, setReason] = useState("");
  const { busy, error, run } = useAction();
  const parsed = s.type === "bool" ? value === "true" : Number(value);
  const changed = String(parsed) !== String(s.value);
  const save = async () => {
    const r = await run(() => api<Setting[]>(`/settings/${s.key}`, { method: "PUT", body: { value: parsed, reason } }));
    if (r) { onSaved(r); setReason(""); }
  };
  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-xl">
          <div className="font-mono text-sm">{s.key} {s.is_default ? <Badge>default</Badge> : <Badge tone="indigo">customised</Badge>}</div>
          <div className="mt-1 text-sm text-slate-600">{s.description}</div>
          <div className="mt-1 text-xs text-slate-400">Default {String(s.default)}{s.constraint && ` · allowed ${s.constraint}`}{s.updated_at && ` · changed ${fmtDate(s.updated_at)}`}</div>
        </div>
        <div className="flex items-center gap-2">
          {s.type === "bool" ? (
            <select disabled={!editable} value={value} onChange={(e) => setValue(e.target.value)} className="rounded-md border border-slate-300 px-2 py-1.5 text-sm"><option value="true">Yes</option><option value="false">No</option></select>
          ) : (
            <Input disabled={!editable} type="number" value={value} onChange={(e) => setValue(e.target.value)} className="!w-28" />
          )}
          {editable && changed && <><Input placeholder="Reason" value={reason} onChange={(e) => setReason(e.target.value)} className="!w-48" /><Button disabled={busy || !reason} onClick={save}>Save</Button></>}
        </div>
      </div>
      {error && <div className="mt-2"><Alert>{error}</Alert></div>}
    </Card>
  );
}
