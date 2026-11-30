"use client";

import { useState } from "react";
import { MaterialPicker } from "@/components/MaterialPicker";
import { Alert, Button, Card, Field, Input, PageHeader, Select, useAction } from "@/components/ui";
import { api, Material, newIdempotencyKey, Warehouse } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApi } from "@/lib/hooks";

type Kind = "transfer" | "damage" | "adjustment";
const TABS: { kind: Kind; label: string; perm: string; help: string }[] = [
  { kind: "transfer", label: "Warehouse transfer", perm: "inventory.transfer", help: "Move usable stock between warehouses." },
  { kind: "damage", label: "Record damage", perm: "inventory.damage", help: "Move usable stock into the DAMAGED bucket. It stops counting as available." },
  { kind: "adjustment", label: "Adjustment", perm: "inventory.adjust", help: "Authorised correction (+/−) to any stock bucket. Use for count variances. A reason is mandatory and audited." },
];

export default function MovementsPage() {
  const { can } = useAuth();
  const tabs = TABS.filter((t) => can(t.perm));
  const [kind, setKind] = useState<Kind | null>(tabs[0]?.kind ?? null);
  if (!kind) return <Alert kind="info">You don&apos;t have permission to post inventory movements.</Alert>;
  const tab = TABS.find((t) => t.kind === kind)!;
  return (
    <>
      <PageHeader title="Inventory movements" subtitle="Material issue and goods receipt are posted from requisitions (Phase 2) and purchase orders (Phase 4)." />
      <div className="mb-4 flex gap-1 border-b border-slate-200">
        {tabs.map((t) => (
          <button key={t.kind} onClick={() => setKind(t.kind)} className={`-mb-px border-b-2 px-3 py-2 text-sm ${kind === t.kind ? "border-indigo-600 font-medium text-indigo-700" : "border-transparent text-slate-500 hover:text-slate-700"}`}>{t.label}</button>
        ))}
      </div>
      <MovementForm key={kind} kind={kind} help={tab.help} />
    </>
  );
}

function MovementForm({ kind, help }: { kind: Kind; help: string }) {
  const whs = useApi<Warehouse[]>("/warehouses");
  const [material, setMaterial] = useState<Material | null>(null);
  const [f, setF] = useState({ from: "", to: "", wh: "", qty: "", batch: "", reason: "", status: "USABLE", direction: "-" });
  const [idemKey, setIdemKey] = useState(newIdempotencyKey);
  const [done, setDone] = useState<string | null>(null);
  const { busy, error, run } = useAction();
  const set = (k: keyof typeof f, v: string) => setF((p) => ({ ...p, [k]: v }));

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!material) return;
    setDone(null);
    const common = { material_id: material.id, batch_no: f.batch, reason: f.reason || null };
    const req =
      kind === "transfer"
        ? api<{ txn_number: string }>("/inventory/transfers", { body: { ...common, from_warehouse_id: Number(f.from), to_warehouse_id: Number(f.to), quantity: f.qty }, headers: { "Idempotency-Key": idemKey } })
        : kind === "damage"
          ? api<{ txn_number: string }>("/inventory/damages", { body: { ...common, warehouse_id: Number(f.wh), quantity: f.qty }, headers: { "Idempotency-Key": idemKey } })
          : api<{ txn_number: string }>("/inventory/adjustments", { body: { ...common, warehouse_id: Number(f.wh), stock_status: f.status, quantity_delta: `${f.direction === "-" ? "-" : ""}${f.qty}` }, headers: { "Idempotency-Key": idemKey } });
    const res = await run(() => req);
    if (res) {
      setDone(`Posted ${res.txn_number}`);
      setIdemKey(newIdempotencyKey());
      setF((p) => ({ ...p, qty: "", reason: "" }));
    }
  };

  const whOptions = (whs.data ?? []).map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name}</option>);

  return (
    <Card className="max-w-2xl">
      <p className="mb-4 text-sm text-slate-600">{help}</p>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Alert kind="success">{done}</Alert>
        <Field label="Material *"><MaterialPicker value={material} onChange={setMaterial} /></Field>
        {kind === "transfer" ? (
          <div className="grid grid-cols-2 gap-3">
            <Field label="From warehouse *"><Select value={f.from} onChange={(e) => set("from", e.target.value)} required><option value="" />{whOptions}</Select></Field>
            <Field label="To warehouse *"><Select value={f.to} onChange={(e) => set("to", e.target.value)} required><option value="" />{whOptions}</Select></Field>
          </div>
        ) : (
          <Field label="Warehouse *"><Select value={f.wh} onChange={(e) => set("wh", e.target.value)} required><option value="" />{whOptions}</Select></Field>
        )}
        {kind === "adjustment" && (
          <div className="grid grid-cols-2 gap-3">
            <Field label="Stock bucket"><Select value={f.status} onChange={(e) => set("status", e.target.value)}>{["USABLE", "QUARANTINE", "REJECTED", "DAMAGED"].map((s) => <option key={s}>{s}</option>)}</Select></Field>
            <Field label="Direction"><Select value={f.direction} onChange={(e) => set("direction", e.target.value)}><option value="-">Decrease (−)</option><option value="+">Increase (+)</option></Select></Field>
          </div>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label={`Physical quantity *${material ? ` (${material.uom})` : ""}`} hint="Count and enter the actual quantity. A barcode scan never sets it.">
            <Input type="number" step="0.0001" min="0.0001" value={f.qty} onChange={(e) => set("qty", e.target.value)} required />
          </Field>
          <Field label="Batch / lot"><Input value={f.batch} onChange={(e) => set("batch", e.target.value)} /></Field>
        </div>
        <Field label={`Reason${kind === "transfer" ? "" : " *"}`}><Input value={f.reason} onChange={(e) => set("reason", e.target.value)} required={kind !== "transfer"} /></Field>
        <div className="flex justify-end"><Button disabled={busy || !material}>Post movement</Button></div>
      </form>
    </Card>
  );
}
