"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Button, Field, Input, Modal, PageHeader, Pager, Select, Table, td, useAction } from "@/components/ui";
import { api, inr, Invoice, InvoiceDetail, Page, Po, PoDetail } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtQty, useApi } from "@/lib/hooks";

const TABS = [
  { key: "pending", label: "To approve / disputed", status: ["RECEIVED", "PARTIALLY_APPROVED"], payment: [] as string[] },
  { key: "unpaid", label: "Approved, unpaid", status: ["APPROVED", "PARTIALLY_APPROVED"], payment: ["UNPAID", "PARTIALLY_PAID"] },
  { key: "all", label: "All", status: [] as string[], payment: [] as string[] },
];

export default function InvoicesPage() {
  const { can } = useAuth();
  const [tab, setTab] = useState("pending");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState(false);
  const t = TABS.find((x) => x.key === tab)!;
  const list = useApi<Page<Invoice>>("/invoices", { status: t.status, payment_status: t.payment, limit: 50, offset });
  return (
    <>
      <PageHeader
        title="Supplier invoices"
        subtitle="Three-way match against the PO and the quality-accepted receipts. Only the undisputed portion can be approved; payment is tracked separately from delivery."
        actions={can("invoices.manage") && <Button onClick={() => setOpen(true)}>Record invoice</Button>}
      />
      <div className="mb-3 flex gap-1 text-sm">
        {TABS.map((x) => (
          <button key={x.key} onClick={() => { setTab(x.key); setOffset(0); }} className={`rounded-md px-3 py-1.5 ${tab === x.key ? "bg-indigo-600 text-white" : "bg-white text-slate-700 hover:bg-slate-100"}`}>{x.label}</button>
        ))}
      </div>
      <Table head={["Invoice", "Supplier inv. no.", "Supplier", "PO", "Stated total", "Payable", "Disputed", "Approved", "Paid", "Status"]} empty={list.data?.items.length === 0}>
        {list.data?.items.map((i) => (
          <tr key={i.id}>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/invoices/${i.id}`}>{i.number}</Link></td>
            <td className={td}>{i.supplier_invoice_no}<div className="text-xs text-slate-400">{i.invoice_date}</div></td>
            <td className={td}>{i.supplier.legal_name}</td>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/purchase-orders/${i.po_id}`}>{i.po_number}</Link></td>
            <td className={td}>{inr(i.stated_total)}</td>
            <td className={td}>{inr(i.payable_total)}</td>
            <td className={`${td} ${Number(i.disputed_total) > 0 ? "font-medium text-red-700" : ""}`}>{inr(i.disputed_total)}</td>
            <td className={td}>{inr(i.approved_amount)}</td>
            <td className={td}>{inr(i.paid_amount)} <StatusBadge s={i.payment_status} /></td>
            <td className={td}><StatusBadge s={i.status} /></td>
          </tr>
        ))}
      </Table>
      {list.data && <Pager total={list.data.total} limit={list.data.limit} offset={list.data.offset} onChange={setOffset} />}
      {open && <RecordModal onClose={() => setOpen(false)} />}
    </>
  );
}

function RecordModal({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const pos = useApi<Page<Po>>("/purchase-orders", { status: ["SENT", "PARTIALLY_RECEIVED", "RECEIVED", "CLOSED"], limit: 200 });
  const [poId, setPoId] = useState("");
  const po = useApi<PoDetail>(poId ? `/purchase-orders/${poId}` : null);
  const [f, setF] = useState({ supplier_invoice_no: "", invoice_date: new Date().toISOString().slice(0, 10), stated_total: "", freight: "0", notes: "" });
  const [lines, setLines] = useState<{ po_line_no: number; quantity: string; unit_price: string; tax_percent: string }[]>([]);
  const [file, setFile] = useState<File | null>(null);
  const { busy, error, run } = useAction();
  useEffect(() => {
    const rev = po.data?.revisions.find((r) => r.revision === po.data!.current_revision);
    if (rev) setLines(rev.items.map((i) => ({ po_line_no: i.line_no, quantity: i.quantity, unit_price: i.unit_price, tax_percent: i.tax_percent })));
  }, [po.data]);
  const computed = lines.reduce((s, l) => s + Number(l.quantity) * Number(l.unit_price) * (1 + Number(l.tax_percent) / 100), 0) + Number(f.freight || 0);
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      const form = new FormData();
      form.set("payload", JSON.stringify({ po_id: Number(poId), ...f, notes: f.notes || null, lines: lines.filter((l) => Number(l.quantity) > 0) }));
      if (file) form.set("file", file);
      const inv = await api<InvoiceDetail>("/invoices", { form, method: "POST" });
      router.push(`/invoices/${inv.id}`);
    });
  };
  return (
    <Modal open onClose={onClose} title="Record supplier invoice">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Purchase order"><Select value={poId} onChange={(e) => setPoId(e.target.value)} required><option value="">Select…</option>{pos.data?.items.map((p) => <option key={p.id} value={p.id}>{p.number} · {p.supplier.legal_name} · {inr(p.total)}</option>)}</Select></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Supplier invoice no."><Input value={f.supplier_invoice_no} onChange={(e) => setF({ ...f, supplier_invoice_no: e.target.value })} required /></Field>
          <Field label="Invoice date"><Input type="date" value={f.invoice_date} onChange={(e) => setF({ ...f, invoice_date: e.target.value })} required /></Field>
        </div>
        {lines.map((l, n) => (
          <div key={l.po_line_no} className="grid grid-cols-4 items-end gap-2">
            <span className="pb-2 text-sm">Line {l.po_line_no}</span>
            <Field label="Qty invoiced"><Input type="number" step="any" value={l.quantity} onChange={(e) => setLines(lines.map((x, k) => (k === n ? { ...x, quantity: e.target.value } : x)))} /></Field>
            <Field label="Unit price"><Input type="number" step="any" value={l.unit_price} onChange={(e) => setLines(lines.map((x, k) => (k === n ? { ...x, unit_price: e.target.value } : x)))} /></Field>
            <Field label="GST %"><Input type="number" step="any" value={l.tax_percent} onChange={(e) => setLines(lines.map((x, k) => (k === n ? { ...x, tax_percent: e.target.value } : x)))} /></Field>
          </div>
        ))}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Freight"><Input type="number" step="any" value={f.freight} onChange={(e) => setF({ ...f, freight: e.target.value })} /></Field>
          <Field label="Total printed on invoice" hint={`Lines + freight = ${inr(computed)}`}><Input type="number" step="any" value={f.stated_total} onChange={(e) => setF({ ...f, stated_total: e.target.value })} required /></Field>
        </div>
        <Field label="Invoice document"><input type="file" className="text-sm" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></Field>
        <p className="text-xs text-slate-500">Enter exactly what the supplier billed (quantities, prices, GST). The system compares it with the PO and accepted receipts. {lines.length > 0 && `PO line 1 ordered ${fmtQty(lines[0].quantity)}.`}</p>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy || !poId}>Record & reconcile</Button></div>
      </form>
    </Modal>
  );
}
