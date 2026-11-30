"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { ReasonModal } from "@/components/ReasonModal";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, Field, Input, inputCls, Modal, PageHeader, Table, td, useAction } from "@/components/ui";
import { Amendment, api, inr, PoDetail, PoReceiving, PoRevision } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

export default function PoPage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useAuth();
  const po = useApi<PoDetail>(`/purchase-orders/${id}`);
  const act = useAction();
  const [modal, setModal] = useState<null | "cancel" | "amend" | "message" | "sent" | "short">(null);
  const rcv = useApi<PoReceiving>(`/purchase-orders/${id}/receiving`);
  const p = po.data;
  if (!p) return <Alert>{po.error}</Alert>;
  const cur = p.revisions.find((r) => r.revision === p.current_revision)!;
  const open = ["ISSUED", "SENT", "PARTIALLY_RECEIVED"].includes(p.status);
  const cancellable = ["ISSUED", "SENT"].includes(p.status) && (rcv.data?.receipts.filter((g) => g.status !== "CANCELLED").length ?? 0) === 0;
  const sendable = p.status === "ISSUED" || (["PARTIALLY_RECEIVED", "RECEIVED"].includes(p.status) && !p.send_status);
  const pendingAmend = p.amendments.find((a) => a.status === "PENDING_APPROVAL");

  return (
    <>
      <PageHeader
        title={`${p.number} · ${p.supplier.legal_name}`}
        subtitle={`${p.requirement_number} · ${p.material?.code} ${p.material?.name} · from ${p.proposal_number}`}
        actions={
          <>
            <Link href={`/print/purchase-orders/${p.id}`} target="_blank"><Button variant="secondary">Print</Button></Link>
            <Button variant="secondary" onClick={() => setModal("message")}>Message</Button>
            {can("receipts.create") && ["ISSUED", "SENT", "PARTIALLY_RECEIVED"].includes(p.status) && <Link href={`/receipts?po=${p.id}`}><Button>Receive goods</Button></Link>}
            {can("po.manage") && (sendable || ["MANUAL", "FAILED"].includes(p.send_status ?? "")) && p.send_status !== "QUEUED" && p.send_status !== "SENT" && (
              p.send_status === "MANUAL" || p.send_status === "FAILED"
                ? <Button onClick={() => setModal("sent")}>Mark as sent</Button>
                : <Button onClick={() => act.run(async () => { await api(`/purchase-orders/${id}/send`, { body: {} }); await po.reload(); })} disabled={act.busy}>Send to supplier</Button>
            )}
            {can("po.amend") && open && !pendingAmend && <Button variant="secondary" onClick={() => setModal("amend")}>Request amendment</Button>}
            {can("replacement.manage") && p.status === "PARTIALLY_RECEIVED" && <Button variant="secondary" onClick={() => setModal("short")}>Close short</Button>}
            {can("po.amend") && cancellable && <Button variant="danger" onClick={() => setModal("cancel")}>Cancel PO</Button>}
          </>
        }
      />
      <Alert>{act.error}</Alert>
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={p.status} />
        {p.send_status && <span className="text-slate-500">Dispatch: <StatusBadge s={p.send_status} /> {p.send_channel} {p.sent_at && `· ${fmtDate(p.sent_at)}`}</span>}
        {p.send_error && <span className="text-red-700">{p.send_error}</span>}
        {p.terms_intact ? <Badge tone="green">terms locked · integrity verified</Badge> : <Badge tone="red">terms integrity check FAILED</Badge>}
        <Link className="text-indigo-700" href={`/approvals/${p.proposal_id}`}>Approval →</Link>
      </div>
      {p.send_status === "MANUAL" && p.status === "ISSUED" && <div className="mb-4"><Alert kind="info">This supplier has no email contact. Send the PO via {p.send_channel} (use “Message” or “Print”), then click “Mark as sent”.</Alert></div>}
      {p.status === "CANCELLED" && <div className="mb-4"><Alert>Cancelled {fmtDate(p.cancelled_at)}: {p.cancel_reason}</Alert></div>}
      {p.current_revision > 1 && p.status === "ISSUED" && <div className="mb-4"><Alert kind="info">Revision {p.current_revision} was approved. Send the amended PO to the supplier.</Alert></div>}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <RevisionView rev={cur} />
          {rcv.data && <ReceivingView r={rcv.data} />}
          {pendingAmend && <AmendmentCard a={pendingAmend} onDone={po.reload} />}
          {p.revisions.length > 1 && (
            <>
              <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Earlier revisions (kept unchanged)</h2>
              {p.revisions.filter((r) => r.revision !== p.current_revision).reverse().map((r) => <RevisionView key={r.id} rev={r} compact />)}
            </>
          )}
        </div>
        <div className="space-y-4">
          <Card className="space-y-2 text-sm">
            <div className="font-medium">Amendment history</div>
            {p.amendments.length === 0 && <p className="text-slate-400">No amendments.</p>}
            {p.amendments.map((a) => (
              <div key={a.id} className="border-l-2 border-slate-200 pl-2">
                <StatusBadge s={a.status} /> rev {a.base_revision} → {a.base_revision + 1} · {inr(a.old_total)} → {inr(a.new_total)}
                <div className="text-xs text-slate-500">{a.reason} · supplier agreement: {a.supplier_agreement_ref}</div>
                {a.approvals.map((ap) => <div key={ap.id} className="text-xs text-slate-500">{ap.decision.toLowerCase()} by {ap.approver_name} {ap.note && `— ${ap.note}`}</div>)}
              </div>
            ))}
          </Card>
          <Alert kind="info">Supplier price increases after confirmation are not applied. A change is only possible as an amendment with the supplier’s written agreement, approved by someone other than the requester.</Alert>
        </div>
      </div>
      {modal === "short" && <ShortCloseModal poId={p.id} onClose={() => setModal(null)} onDone={() => { setModal(null); po.reload(); rcv.reload(); }} />}
      {modal === "cancel" && <ReasonModal title={`Cancel ${p.number}`} path={`/purchase-orders/${id}/cancel`} onClose={() => setModal(null)} onDone={() => { setModal(null); po.reload(); }} />}
      {modal === "amend" && <AmendModal po={p} rev={cur} onClose={() => setModal(null)} onDone={() => { setModal(null); po.reload(); }} />}
      {modal === "message" && <MessageModal poId={p.id} onClose={() => setModal(null)} />}
      {modal === "sent" && <SentModal poId={p.id} channel={p.send_channel} onClose={() => setModal(null)} onDone={() => { setModal(null); po.reload(); }} />}
    </>
  );
}

function RevisionView({ rev, compact }: { rev: PoRevision; compact?: boolean }) {
  return (
    <Card className={compact ? "opacity-70" : ""}>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-sm">
        <div className="font-medium">Revision {rev.revision}{rev.reason && <span className="font-normal text-slate-500"> — {rev.reason}</span>}</div>
        <span className="font-mono text-[11px] text-slate-400" title="SHA-256 of the locked terms">#{rev.terms_hash.slice(0, 16)}</span>
      </div>
      <Table head={["#", "Material", "Qty", "Unit price", "Tax", "Subtotal", "Tax amt"]}>
        {rev.items.map((i) => (
          <tr key={i.id}>
            <td className={td}>{i.line_no}</td>
            <td className={td}>{i.material.code} {i.description}</td>
            <td className={td}>{fmtQty(i.quantity)} {i.uom}</td>
            <td className={td}>{inr(i.unit_price)}</td>
            <td className={td}>{fmtQty(i.tax_percent)}%</td>
            <td className={td}>{inr(i.line_subtotal)}</td>
            <td className={td}>{inr(i.line_tax)}</td>
          </tr>
        ))}
      </Table>
      <div className="mt-3 grid grid-cols-2 gap-2 text-sm md:grid-cols-4">
        <div><div className="text-xs text-slate-500">Subtotal</div>{inr(rev.subtotal)}</div>
        <div><div className="text-xs text-slate-500">Tax</div>{inr(rev.tax_total)}</div>
        <div><div className="text-xs text-slate-500">Freight</div>{inr(rev.freight)}</div>
        <div><div className="text-xs text-slate-500">Total</div><b>{inr(rev.total)}</b></div>
        <div><div className="text-xs text-slate-500">Payment terms</div>{rev.payment_terms ?? "—"}</div>
        <div><div className="text-xs text-slate-500">Delivery by</div>{rev.delivery_date ?? "—"}</div>
        <div className="col-span-2"><div className="text-xs text-slate-500">Deliver to</div>{rev.delivery_location ?? "—"}</div>
      </div>
    </Card>
  );
}

function AmendmentCard({ a, onDone }: { a: Amendment; onDone: () => void }) {
  const { me } = useAuth();
  const [note, setNote] = useState("");
  const act = useAction();
  const prop = a.proposed as { payment_terms?: string; delivery_date?: string; freight?: string; items_full?: { line_no: number; quantity: string; unit_price: string; tax_percent: string }[] };
  const decide = (approve: boolean) => act.run(async () => {
    if (!approve && !note.trim()) throw new Error("Enter the reason for rejecting");
    await api(`/amendments/${a.id}/decision`, { body: { approve, note: note || null } });
    onDone();
  });
  return (
    <Card className="space-y-2 border-amber-300 text-sm">
      <div className="font-medium">Pending amendment → revision {a.base_revision + 1} <Badge tone="amber">level {a.required_level}</Badge></div>
      <Alert>{act.error}</Alert>
      <div>{a.reason}</div>
      <div className="text-xs text-slate-500">Supplier agreement: {a.supplier_agreement_ref}</div>
      <div>Total {inr(a.old_total)} → <b>{inr(a.new_total)}</b></div>
      <ul className="text-xs text-slate-600">
        {prop.items_full?.map((i) => <li key={i.line_no}>Line {i.line_no}: {fmtQty(i.quantity)} @ {inr(i.unit_price)} + {fmtQty(i.tax_percent)}%</li>)}
        <li>Payment terms: {prop.payment_terms ?? "—"} · delivery by {prop.delivery_date ?? "—"} · freight {inr(prop.freight)}</li>
      </ul>
      {a.requested_by_id === me?.id ? <p className="text-xs text-slate-500">You requested this amendment; another authorised person must approve it.</p> : (
        <>
          <textarea className={inputCls} rows={2} placeholder="Note (required to reject)" value={note} onChange={(e) => setNote(e.target.value)} />
          <div className="flex gap-2"><Button onClick={() => decide(true)} disabled={act.busy}>Approve amendment</Button><Button variant="danger" onClick={() => decide(false)} disabled={act.busy}>Reject</Button></div>
        </>
      )}
    </Card>
  );
}

function AmendModal({ po, rev, onClose, onDone }: { po: PoDetail; rev: PoRevision; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ reason: "", supplier_agreement_ref: "", payment_terms: rev.payment_terms ?? "", delivery_date: rev.delivery_date ?? "", freight: rev.freight });
  const [items, setItems] = useState(rev.items.map((i) => ({ line_no: i.line_no, quantity: i.quantity, unit_price: i.unit_price, tax_percent: i.tax_percent })));
  const { busy, error, run } = useAction();
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    run(() => api(`/purchase-orders/${po.id}/amendments`, { body: {
      reason: f.reason, supplier_agreement_ref: f.supplier_agreement_ref,
      payment_terms: f.payment_terms !== (rev.payment_terms ?? "") ? f.payment_terms : null,
      delivery_date: f.delivery_date && f.delivery_date !== rev.delivery_date ? f.delivery_date : null,
      freight: Number(f.freight) !== Number(rev.freight) ? f.freight : null,
      items: items.map((i, n) => {
        const o = rev.items[n];
        return { line_no: i.line_no, quantity: Number(i.quantity) !== Number(o.quantity) ? i.quantity : null, unit_price: Number(i.unit_price) !== Number(o.unit_price) ? i.unit_price : null, tax_percent: Number(i.tax_percent) !== Number(o.tax_percent) ? i.tax_percent : null };
      }),
    } })).then((ok) => ok && onDone());
  };
  return (
    <Modal open onClose={onClose} title={`Amend ${po.number} (revision ${rev.revision} → ${rev.revision + 1})`}>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <p className="text-xs text-slate-500">Only for changes the supplier and Apex have both agreed. The amendment takes effect after approval by someone other than you; the current terms stay on record.</p>
        {items.map((i, n) => (
          <div key={i.line_no} className="grid grid-cols-3 gap-2">
            <Field label={`Line ${i.line_no} qty`}><Input type="number" step="any" value={i.quantity} onChange={(e) => setItems(items.map((x, k) => (k === n ? { ...x, quantity: e.target.value } : x)))} /></Field>
            <Field label="Unit price"><Input type="number" step="any" value={i.unit_price} onChange={(e) => setItems(items.map((x, k) => (k === n ? { ...x, unit_price: e.target.value } : x)))} /></Field>
            <Field label="Tax %"><Input type="number" step="any" value={i.tax_percent} onChange={(e) => setItems(items.map((x, k) => (k === n ? { ...x, tax_percent: e.target.value } : x)))} /></Field>
          </div>
        ))}
        <div className="grid grid-cols-3 gap-2">
          <Field label="Payment terms"><Input value={f.payment_terms} onChange={(e) => setF({ ...f, payment_terms: e.target.value })} /></Field>
          <Field label="Delivery by"><Input type="date" value={f.delivery_date} onChange={(e) => setF({ ...f, delivery_date: e.target.value })} /></Field>
          <Field label="Freight"><Input type="number" step="any" value={f.freight} onChange={(e) => setF({ ...f, freight: e.target.value })} /></Field>
        </div>
        <Field label="Reason"><Input value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} required /></Field>
        <Field label="Supplier agreement reference" hint="e.g. supplier email date/subject, signed letter, call with name and time"><Input value={f.supplier_agreement_ref} onChange={(e) => setF({ ...f, supplier_agreement_ref: e.target.value })} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Submit for approval</Button></div>
      </form>
    </Modal>
  );
}

function MessageModal({ poId, onClose }: { poId: number; onClose: () => void }) {
  const m = useApi<{ subject: string; body: string }>(`/purchase-orders/${poId}/message`);
  const [copied, setCopied] = useState(false);
  return (
    <Modal open onClose={onClose} title="PO message">
      {m.data && (
        <div className="space-y-2 text-sm">
          <div className="font-medium">{m.data.subject}</div>
          <pre className="max-h-96 overflow-y-auto whitespace-pre-wrap rounded bg-slate-50 p-3 font-sans">{m.data.body}</pre>
          <div className="flex justify-end"><Button variant="secondary" onClick={async () => { await navigator.clipboard.writeText(`${m.data!.subject}\n\n${m.data!.body}`); setCopied(true); }}>{copied ? "Copied" : "Copy text"}</Button></div>
        </div>
      )}
    </Modal>
  );
}

function SentModal({ poId, channel, onClose, onDone }: { poId: number; channel: string | null; onClose: () => void; onDone: () => void }) {
  const [note, setNote] = useState("");
  const { busy, error, run } = useAction();
  return (
    <Modal open onClose={onClose} title="Confirm the PO was sent">
      <form onSubmit={(e) => { e.preventDefault(); run(() => api(`/purchase-orders/${poId}/mark-sent`, { body: { note } })).then((ok) => ok && onDone()); }} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label={`How was it sent${channel ? ` (${channel})` : ""}?`} hint="e.g. WhatsApp to +91… at 14:05, uploaded to supplier portal ref …"><Input value={note} onChange={(e) => setNote(e.target.value)} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Confirm</Button></div>
      </form>
    </Modal>
  );
}

function ReceivingView({ r }: { r: PoReceiving }) {
  return (
    <Card className="space-y-3">
      <div className="font-medium">Receiving & quality{r.short_closed && <Badge tone="amber">closed short</Badge>}</div>
      {r.close_reason && <div className="text-xs text-slate-500">Closed short: {r.close_reason}</div>}
      <Table head={["Line", "Ordered", "Received", "In QC", "Accepted", "Rejected", "Replacement pending", "Written off", "Open to receive", ""]}>
        {r.lines.map((l) => (
          <tr key={l.line_no}>
            <td className={td}>{l.line_no} · {l.material_code}</td>
            <td className={td}>{fmtQty(l.ordered)} {l.uom}</td>
            <td className={td}>{fmtQty(l.received)}</td>
            <td className={td}>{Number(l.pending_inspection) > 0 ? <Badge tone="amber">{fmtQty(l.pending_inspection)}</Badge> : "—"}</td>
            <td className={`${td} text-emerald-700`}>{fmtQty(l.accepted_total)}</td>
            <td className={`${td} text-red-700`}>{fmtQty(l.rejected)}</td>
            <td className={td}>{fmtQty(l.replacement_outstanding)}</td>
            <td className={td}>{fmtQty(l.written_off)}</td>
            <td className={td}>{fmtQty(l.outstanding_receipt)}</td>
            <td className={td}>{l.complete ? <Badge tone="green">complete</Badge> : ""}</td>
          </tr>
        ))}
      </Table>
      {r.receipts.length > 0 && <div className="text-sm">Receipts: {r.receipts.map((g) => <Link key={g.id} className="mr-3 font-mono text-xs text-indigo-700" href={`/receipts/${g.id}`}>{g.number} <StatusBadge s={g.status} /></Link>)}</div>}
      {r.cases.length > 0 && <div className="text-sm">Replacement cases: {r.cases.map((c) => <Link key={c.id} className="mr-3 font-mono text-xs text-indigo-700" href={`/replacements/${c.id}`}>{c.number} <StatusBadge s={c.status} /></Link>)}</div>}
    </Card>
  );
}

function ShortCloseModal({ poId, onClose, onDone }: { poId: number; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [req, setReq] = useState(true);
  const { busy, error, run } = useAction();
  return (
    <Modal open onClose={onClose} title="Close PO short">
      <form onSubmit={(e) => { e.preventDefault(); run(() => api(`/purchase-orders/${poId}/short-close`, { body: { reason, create_requirement: req } })).then((ok) => ok && onDone()); }} className="space-y-3">
        <Alert>{error}</Alert>
        <p className="text-sm text-slate-600">Use when the supplier will not deliver the rest. No more deliveries are accepted against this PO; open replacement cases continue.</p>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={req} onChange={(e) => setReq(e.target.checked)} /> Create a linked procurement requirement for the undelivered quantity</label>
        <Field label="Reason (authorised exception)"><Input value={reason} onChange={(e) => setReason(e.target.value)} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button variant="danger" disabled={busy}>Close short</Button></div>
      </form>
    </Modal>
  );
}
