"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { GradeBadge } from "@/components/GradeBadge";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Button, Field, Input, Modal, PageHeader, Pager, Table, td, useAction } from "@/components/ui";
import { api, Page, Supplier, SupplierRating } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApi } from "@/lib/hooks";

const LIMIT = 50;

export default function SuppliersPage() {
  const { can } = useAuth();
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const list = useApi<Page<Supplier>>("/suppliers", { q, limit: LIMIT, offset });
  const ratings = useApi<SupplierRating[]>("/supplier-ratings");
  const rating = new Map((ratings.data ?? []).map((r) => [r.supplier_id, r]));
  return (
    <>
      <PageHeader title="Suppliers" subtitle="Supplier master, verified contacts and materials supplied." actions={can("suppliers.write") && <Button onClick={() => setCreating(true)}>New supplier</Button>} />
      <Input placeholder="Search code, name, GSTIN…" value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} className="mb-4 max-w-xs" />
      <Alert>{list.error}</Alert>
      <Table head={["Code", "Name", "Rating", "City", "Materials", "Contacts", "Payment terms", "Status"]} empty={list.data?.items.length === 0}>
        {list.data?.items.map((s) => {
          const verified = s.contacts.filter((c) => c.verification_status === "VERIFIED").length;
          return (
            <tr key={s.id}>
              <td className={td}><Link href={`/suppliers/${s.id}`} className="font-mono text-xs text-indigo-700">{s.code}</Link></td>
              <td className={td}>{s.legal_name}{s.trade_name && <span className="text-slate-400"> ({s.trade_name})</span>}</td>
              <td className={td}>{(() => { const r = rating.get(s.id); return r ? <><GradeBadge g={r.effective_grade} overridden={r.overridden} title={r.override?.reason} />{r.effective_score && <span className="ml-1 text-xs text-slate-400">{r.effective_score}</span>}</> : "—"; })()}</td>
              <td className={td}>{s.city ?? "—"}</td>
              <td className={td}>{s.materials.length}</td>
              <td className={td}>{s.contacts.length} <span className={`text-xs ${verified ? "text-emerald-700" : "text-amber-700"}`}>({verified} verified)</span></td>
              <td className={td}>{s.payment_terms ?? "—"}</td>
              <td className={td}><StatusBadge s={s.status} /></td>
            </tr>
          );
        })}
      </Table>
      {list.data && <Pager total={list.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
      {creating && <NewSupplier onClose={() => setCreating(false)} />}
    </>
  );
}

function NewSupplier({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const [f, setF] = useState({ legal_name: "", trade_name: "", gstin: "", pan: "", city: "", state: "", address: "", payment_terms: "", portal_url: "" });
  const { busy, error, run } = useAction();
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const s = await run(() => api<Supplier>("/suppliers", { body: Object.fromEntries(Object.entries(f).map(([k, v]) => [k, v || null])) }));
    if (s) router.push(`/suppliers/${s.id}`);
  };
  return (
    <Modal open onClose={onClose} title="New supplier">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Legal name"><Input value={f.legal_name} onChange={set("legal_name")} required /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Trade name"><Input value={f.trade_name} onChange={set("trade_name")} /></Field>
          <Field label="GSTIN"><Input value={f.gstin} onChange={set("gstin")} placeholder="27ABCDE1234F1Z5" /></Field>
          <Field label="PAN"><Input value={f.pan} onChange={set("pan")} /></Field>
          <Field label="Payment terms"><Input value={f.payment_terms} onChange={set("payment_terms")} placeholder="30 days" /></Field>
          <Field label="City"><Input value={f.city} onChange={set("city")} /></Field>
          <Field label="State"><Input value={f.state} onChange={set("state")} /></Field>
        </div>
        <Field label="Address"><Input value={f.address} onChange={set("address")} /></Field>
        <Field label="Supplier portal URL"><Input value={f.portal_url} onChange={set("portal_url")} /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy}>Create</Button></div>
      </form>
    </Modal>
  );
}
