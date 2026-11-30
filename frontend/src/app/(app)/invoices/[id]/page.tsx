"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { ReasonModal } from "@/components/ReasonModal";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, Field, Input, inputCls, Modal, PageHeader, Table, td, useAction } from "@/components/ui";
import { api, CreditNoteT, downloadFile, inr, InvoiceDetail } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const REASON: Record<string, string> = {
  REJECTED: "rejected at QC", PENDING_INSPECTION: "awaiting inspection", NOT_RECEIVED: "not received", EXCEEDS_ORDER: "beyond ordered qty",
  ALREADY_INVOICED: "already invoiced", PRICE_ABOVE_PO: "price above PO", TAX_ABOVE_PO: "GST above PO",
};

export default function InvoicePage() {
  const { id } = useParams<{ id: string }>();
  const { can, me } = useAuth();
  const inv = useApi<InvoiceDetail>(`/invoices/${id}`);
  const act = useAction();
  const [note, setNote] = useState("");
  const [modal, setModal] = useState<null | "reject" | "pay" | { cn: number } | { record: CreditNoteT }>(null);
  const i = inv.data;
  if (!i) return <Alert>{inv.error}</Alert>;
  const r = i.reconciliation;
  const rejected = i.status === "REJECTED";
  const approve = () => act.run(async () => { await api(`/invoices/${id}/approve`, { body: { note: note || null } }); setNote(""); await inv.reload(); });
  const done = () => { setModal(null); inv.reload(); };

  return (
    <>
      <PageHeader
        title={`${i.number} · ${i.supplier.legal_name} invoice ${i.supplier_invoice_no}`}
        subtitle={`Dated ${i.invoice_date} · against ${i.po_number} · recorded ${fmtDate(i.recorded_at)}`}
        actions={
          <>
            {i.attachment_name && <Button variant="secondary" onClick={() => downloadFile(`/invoices/${id}/attachment`, i.attachment_name!)}>Invoice document</Button>}
            {can("invoices.manage") && Number(i.approved_amount) > Number(i.paid_amount) && <Button variant="secondary" onClick={() => setModal("pay")}>Record payment</Button>}
            {can("invoices.manage") && Number(i.approved_amount) === 0 && !rejected && <Button variant="danger" onClick={() => setModal("reject")}>Reject</Button>}
          </>
        }
      />
      <Alert>{act.error}</Alert>
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={i.status} /> <span>Payment: <StatusBadge s={i.payment_status} /></span>
        {r?.procurement_status && <span className="text-slate-500">PO delivery status: <StatusBadge s={r.procurement_status} /></span>}
        <Link className="text-indigo-700" href={`/purchase-orders/${i.po_id}`}>PO →</Link>
      </div>
      {rejected && <Alert>Rejected: {i.rejected_reason}</Alert>}
      {r?.lines && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
            <Card><div className="text-xs text-slate-500">Invoiced (computed)</div><div className="mt-1 text-lg font-semibold">{inr(r.invoiced_total)}</div><div className="text-xs text-slate-400">printed {inr(r.stated_total)}</div></Card>
            <Card><div className="text-xs text-slate-500">Payable (undisputed)</div><div className="mt-1 text-lg font-semibold text-emerald-700">{inr(r.payable_total)}</div></Card>
            <Card><div className="text-xs text-slate-500">Disputed / on hold</div><div className={`mt-1 text-lg font-semibold ${Number(r.disputed_total) > 0 ? "text-red-700" : ""}`}>{inr(r.disputed_total)}</div>{Number(r.credit_notes_verified) > 0 && <div className="text-xs text-slate-500">credit notes {inr(r.credit_notes_verified)} · open {inr(r.disputed_unresolved)}</div>}</Card>
            <Card><div className="text-xs text-slate-500">Approved</div><div className="mt-1 text-lg font-semibold">{inr(i.approved_amount)}</div></Card>
            <Card><div className="text-xs text-slate-500">Paid</div><div className="mt-1 text-lg font-semibold">{inr(i.paid_amount)}</div></Card>
          </div>

          <h2 className="mb-2 mt-6 text-sm font-semibold uppercase tracking-wide text-slate-500">Reconciliation statement</h2>
          <Table head={["Line", "Ordered", "Received", "Accepted", "Rejected", "Invoiced", "Payable", "Accepted value (pre-tax)", "Discrepancy (pre-tax)", "Disputes"]}>
            {r.lines.map((l) => (
              <tr key={l.po_line_no}>
                <td className={td}>{l.po_line_no} · {l.material_code}</td>
                <td className={td}>{fmtQty(l.ordered)} @ {inr(l.po_unit_price)}<div className="text-xs text-slate-400">GST {fmtQty(l.po_tax_percent)}%</div></td>
                <td className={td}>{fmtQty(l.received)}{Number(l.pending_inspection) > 0 && <div><Badge tone="amber">{fmtQty(l.pending_inspection)} in QC</Badge></div>}</td>
                <td className={td}>{fmtQty(Number(l.accepted) + Number(l.replacement_accepted))}{Number(l.replacement_accepted) > 0 && <div className="text-xs text-slate-400">incl. {fmtQty(l.replacement_accepted)} replacement</div>}</td>
                <td className={td}>{fmtQty(l.rejected)}{Number(l.replacement_outstanding) > 0 && <div className="text-xs text-amber-700">{fmtQty(l.replacement_outstanding)} replacement pending</div>}</td>
                <td className={td}>{fmtQty(l.invoiced_quantity)} @ {inr(l.invoiced_unit_price)}<div className="text-xs text-slate-400">GST {fmtQty(l.invoiced_tax_percent)}% · {inr(l.invoiced_amount)}</div></td>
                <td className={`${td} text-emerald-700`}>{fmtQty(l.payable_quantity)} @ {inr(l.payable_unit_price)}<div className="text-xs">{inr(l.payable_amount)}</div></td>
                <td className={td}>{inr(l.accepted_value_pre_tax)}</td>
                <td className={`${td} ${Number(l.discrepancy_pre_tax) > 0 ? "text-red-700" : ""}`}>{inr(l.discrepancy_pre_tax)}</td>
                <td className={`${td} text-xs`}>
                  {l.disputes.map((d, k) => <div key={k} className="text-red-700">{REASON[d.reason] ?? d.reason}: {fmtQty(d.quantity)} · {inr(d.amount)}</div>)}
                  {can("invoices.manage") && Number(l.credit_note_eligible_quantity) > 0 && !rejected && <button className="mt-1 block text-indigo-700" onClick={() => setModal({ cn: l.po_line_no })}>request credit note</button>}
                </td>
              </tr>
            ))}
          </Table>
          {Number(r.freight_invoiced) > 0 && <p className="mt-1 text-xs text-slate-500">Freight invoiced {inr(r.freight_invoiced)}, payable {inr(r.freight_payable)}.</p>}
          {r.flags.length > 0 && <div className="mt-3 space-y-1">{r.flags.map((f, k) => <div key={k} className="rounded border border-amber-200 bg-amber-50 px-2 py-1 text-xs text-amber-900">{f.message}</div>)}</div>}
        </>
      )}

      <div className="mt-6 grid grid-cols-1 gap-4 xl:grid-cols-3">
        <Card className="space-y-3">
          <div className="font-medium">Approve</div>
          {!rejected && can("invoices.approve") && Number(r?.approvable_now ?? 0) > 0 ? (
            i.recorded_by_id === me?.id ? <p className="text-sm text-slate-500">You recorded this invoice; another approver must approve it.</p> : (
              <>
                <p className="text-sm">Approve <b>{inr(r.approvable_now)}</b> for payment.{Number(r.disputed_total) > 0 && <> <b className="text-red-700">{inr(r.disputed_total)}</b> stays on hold.</>}</p>
                <textarea className={inputCls} rows={2} placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
                <Button onClick={approve} disabled={act.busy}>Approve undisputed amount</Button>
              </>
            )
          ) : <p className="text-sm text-slate-500">{rejected ? "Rejected." : Number(r?.disputed_unresolved ?? 0) > 0 ? "Nothing more to approve until the disputed items are resolved (replacement accepted, credit note verified or the supplier corrects the invoice)." : "Nothing waiting for approval."}</p>}
          {i.approvals.map((a) => <div key={a.id} className="border-l-2 border-slate-200 pl-2 text-xs">{inr(a.amount)} approved by {a.approver_name} · {fmtDate(a.approved_at)} · held {inr(a.held_amount)}{a.note && ` — ${a.note}`}</div>)}
        </Card>
        <Card className="space-y-2">
          <div className="font-medium">Credit notes</div>
          {i.credit_notes.length === 0 && <p className="text-sm text-slate-400">None. A credit note can be requested for rejected quantity the supplier will not replace.</p>}
          {i.credit_notes.map((c) => (
            <div key={c.id} className="text-sm">
              <span className="font-mono text-xs">{c.number}</span> line {c.po_line_no}: {fmtQty(c.quantity)} → {inr(c.amount_requested)} <StatusBadge s={c.status} />
              {c.amount_received && <div className="text-xs text-slate-500">Supplier {c.supplier_credit_note_no}: {inr(c.amount_received)}</div>}
              {can("invoices.manage") && ["REQUESTED", "RECEIVED"].includes(c.status) && <button className="ml-2 text-xs text-indigo-700" onClick={() => setModal({ record: c })}>record supplier credit note</button>}
            </div>
          ))}
        </Card>
        <Card className="space-y-2">
          <div className="font-medium">Payments</div>
          {i.payments.length === 0 && <p className="text-sm text-slate-400">No payments recorded.</p>}
          {i.payments.map((p) => <div key={p.id} className="text-sm">{inr(p.amount)} on {p.paid_on} · {p.reference}</div>)}
        </Card>
      </div>
      {modal === "reject" && <ReasonModal title={`Reject ${i.number}`} path={`/invoices/${id}/reject`} onClose={() => setModal(null)} onDone={done} />}
      {modal === "pay" && <FormModal title="Record payment" path={`/invoices/${id}/payments`} initial={{ amount: String(Number(i.approved_amount) - Number(i.paid_amount)), paid_on: new Date().toISOString().slice(0, 10), reference: "" }} labels={{ amount: "Amount", paid_on: "Paid on", reference: "Bank reference (UTR / cheque)" }} onClose={() => setModal(null)} onDone={done} />}
      {modal && typeof modal === "object" && "cn" in modal && <FormModal title={`Request credit note (line ${modal.cn})`} path={`/invoices/${id}/credit-notes`} initial={{ po_line_no: String(modal.cn), quantity: r.lines.find((l) => l.po_line_no === modal.cn)?.credit_note_eligible_quantity ?? "", reason: "" }} labels={{ quantity: "Quantity", reason: "Reason" }} onClose={() => setModal(null)} onDone={done} />}
      {modal && typeof modal === "object" && "record" in modal && <FormModal title={`Supplier credit note for ${modal.record.number}`} path={`/credit-notes/${modal.record.id}/record`} initial={{ supplier_credit_note_no: "", credit_note_date: new Date().toISOString().slice(0, 10), amount: modal.record.amount_requested }} labels={{ supplier_credit_note_no: "Supplier credit note no.", credit_note_date: "Date", amount: "Amount credited (incl. GST)" }} onClose={() => setModal(null)} onDone={done} />}
    </>
  );
}

function FormModal({ title, path, initial, labels, onClose, onDone }: { title: string; path: string; initial: Record<string, string>; labels: Record<string, string>; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState(initial);
  const { busy, error, run } = useAction();
  return (
    <Modal open onClose={onClose} title={title}>
      <form onSubmit={(e) => { e.preventDefault(); run(() => api(path, { body: f })).then((ok) => ok && onDone()); }} className="space-y-3">
        <Alert>{error}</Alert>
        {Object.entries(labels).map(([k, label]) => (
          <Field key={k} label={label}><Input type={k.includes("date") || k === "paid_on" ? "date" : ["amount", "quantity"].includes(k) ? "number" : "text"} step="any" value={f[k] ?? ""} onChange={(e) => setF({ ...f, [k]: e.target.value })} required /></Field>
        ))}
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}
