"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Field, Input, Modal, PageHeader, Pager, Select, Table, td, useAction } from "@/components/ui";
import { api, newIdempotencyKey, Page, Po, PoReceiving, Receipt, Warehouse } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const TABS = [
  { key: "pending", label: "Awaiting inspection", status: ["PENDING_INSPECTION"] },
  { key: "all", label: "All", status: [] as string[] },
];

export default function ReceiptsPage() {
  return <Suspense><Receipts /></Suspense>;
}

function Receipts() {
  const { can } = useAuth();
  const sp = useSearchParams();
  const [tab, setTab] = useState("pending");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState(!!sp.get("po"));
  const status = TABS.find((t) => t.key === tab)!.status;
  const list = useApi<Page<Receipt>>("/receipts", { status, limit: 50, offset });
  return (
    <>
      <PageHeader
        title="Goods receipts & quality inspection"
        subtitle="Received goods wait in quarantine. Only quantity accepted by quality inspection becomes usable stock."
        actions={can("receipts.create") && <Button onClick={() => setOpen(true)}>Receive goods</Button>}
      />
      <div className="mb-3 flex gap-1 text-sm">
        {TABS.map((t) => (
          <button key={t.key} onClick={() => { setTab(t.key); setOffset(0); }} className={`rounded-md px-3 py-1.5 ${tab === t.key ? "bg-indigo-600 text-white" : "bg-white text-slate-700 hover:bg-slate-100"}`}>{t.label}</button>
        ))}
      </div>
      <Table head={["Receipt", "PO", "Supplier", "Material", "Received", "Accepted", "Rejected", "Store", "Status", "Received at"]} empty={list.data?.items.length === 0}>
        {list.data?.items.map((g) => {
          const sum = (k: "quantity_received" | "quantity_accepted" | "quantity_rejected") => g.lines.reduce((s, l) => s + Number(l[k] ?? 0), 0);
          return (
            <tr key={g.id}>
              <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/receipts/${g.id}`}>{g.number}</Link>{g.kind === "REPLACEMENT" && <Badge tone="amber">replacement</Badge>}</td>
              <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/purchase-orders/${g.po_id}`}>{g.po_number}</Link></td>
              <td className={td}>{g.supplier.legal_name}</td>
              <td className={td}>{g.lines.map((l) => l.material.code).join(", ")}</td>
              <td className={td}>{fmtQty(sum("quantity_received"))}</td>
              <td className={td}>{g.inspection ? fmtQty(sum("quantity_accepted")) : "—"}</td>
              <td className={td}>{g.inspection ? <span className={sum("quantity_rejected") > 0 ? "text-red-700" : ""}>{fmtQty(sum("quantity_rejected"))}</span> : "—"}</td>
              <td className={td}>{g.warehouse.code}</td>
              <td className={td}><StatusBadge s={g.status} /></td>
              <td className={`${td} text-xs text-slate-500`}>{fmtDate(g.received_at)}<div>{g.received_by_name}</div></td>
            </tr>
          );
        })}
      </Table>
      {list.data && <Pager total={list.data.total} limit={list.data.limit} offset={list.data.offset} onChange={setOffset} />}
      {open && <ReceiveModal initialPo={sp.get("po")} onClose={() => setOpen(false)} />}
    </>
  );
}

function ReceiveModal({ initialPo, onClose }: { initialPo: string | null; onClose: () => void }) {
  const router = useRouter();
  const pos = useApi<Page<Po>>("/purchase-orders", { status: ["ISSUED", "SENT", "PARTIALLY_RECEIVED"], limit: 200 });
  const whs = useApi<Warehouse[]>("/warehouses");
  const [poId, setPoId] = useState(initialPo ?? "");
  const pic = useApi<PoReceiving>(poId ? `/purchase-orders/${poId}/receiving` : null);
  const [f, setF] = useState({ warehouse_id: "", delivery_date: new Date().toISOString().slice(0, 10), supplier_delivery_ref: "", vehicle_ref: "", notes: "" });
  const [qty, setQty] = useState<Record<number, { quantity: string; batch_no: string }>>({});
  const [key] = useState(newIdempotencyKey);
  const { busy, error, run } = useAction();
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      const lines = Object.entries(qty).filter(([, v]) => Number(v.quantity) > 0).map(([ln, v]) => ({ po_line_no: Number(ln), quantity: v.quantity, batch_no: v.batch_no || null }));
      if (!lines.length) throw new Error("Enter the quantity received");
      const g = await api<Receipt>("/receipts", { body: { po_id: Number(poId), warehouse_id: Number(f.warehouse_id), delivery_date: f.delivery_date, lines, supplier_delivery_ref: f.supplier_delivery_ref || null, vehicle_ref: f.vehicle_ref || null, notes: f.notes || null }, headers: { "Idempotency-Key": key } });
      router.push(`/receipts/${g.id}`);
    });
  };
  return (
    <Modal open onClose={onClose} title="Receive goods against a PO">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Purchase order">
          <Select value={poId} onChange={(e) => { setPoId(e.target.value); setQty({}); }} required>
            <option value="">Select…</option>
            {pos.data?.items.map((p) => <option key={p.id} value={p.id}>{p.number} · {p.supplier.legal_name} · {p.material?.code}</option>)}
          </Select>
        </Field>
        {pic.data && (
          <div className="space-y-2 rounded-md border border-slate-200 p-2">
            {pic.data.lines.map((l) => (
              <div key={l.line_no} className="grid grid-cols-3 items-end gap-2 text-sm">
                <div><div className="font-medium">{l.material_code}</div><div className="text-xs text-slate-500">ordered {fmtQty(l.ordered)} · received {fmtQty(l.received)} · open {fmtQty(l.outstanding_receipt)} {l.uom}</div></div>
                <Field label={`Counted qty (${l.uom})`}><Input type="number" step="any" min="0" value={qty[l.line_no]?.quantity ?? ""} onChange={(e) => setQty({ ...qty, [l.line_no]: { batch_no: qty[l.line_no]?.batch_no ?? "", quantity: e.target.value } })} /></Field>
                <Field label="Batch / lot"><Input value={qty[l.line_no]?.batch_no ?? ""} onChange={(e) => setQty({ ...qty, [l.line_no]: { quantity: qty[l.line_no]?.quantity ?? "", batch_no: e.target.value } })} /></Field>
              </div>
            ))}
          </div>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Into store"><Select value={f.warehouse_id} onChange={(e) => setF({ ...f, warehouse_id: e.target.value })} required><option value="">Select…</option>{whs.data?.filter((w) => w.is_active).map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name}</option>)}</Select></Field>
          <Field label="Delivery date"><Input type="date" value={f.delivery_date} onChange={(e) => setF({ ...f, delivery_date: e.target.value })} required /></Field>
          <Field label="Supplier challan / DC no."><Input value={f.supplier_delivery_ref} onChange={(e) => setF({ ...f, supplier_delivery_ref: e.target.value })} /></Field>
          <Field label="Vehicle no."><Input value={f.vehicle_ref} onChange={(e) => setF({ ...f, vehicle_ref: e.target.value })} /></Field>
        </div>
        <Field label="Notes"><Input value={f.notes} onChange={(e) => setF({ ...f, notes: e.target.value })} /></Field>
        <p className="text-xs text-slate-500">Goods go to quarantine. Quality inspection decides what becomes usable.</p>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy}>Record receipt</Button></div>
      </form>
    </Modal>
  );
}
