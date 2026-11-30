"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Button, Card, Field, Input, Modal, PageHeader, Select, useAction } from "@/components/ui";
import { api, newIdempotencyKey, Page, Receipt, ReplacementCase } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

type M = null | "commit" | "extend" | "receive" | "return" | "close";

export default function CasePage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useAuth();
  const c = useApi<ReplacementCase>(`/replacement-cases/${id}`);
  const receipts = useApi<Page<Receipt>>("/receipts", { kind: "REPLACEMENT", po_id: c.data?.po_id, limit: 50 });
  const [modal, setModal] = useState<M>(null);
  const x = c.data;
  if (!x) return <Alert>{c.error}</Alert>;
  const open = ["AWAITING_SUPPLIER", "REPLACEMENT_PENDING", "REFUND_PENDING"].includes(x.status);
  const manage = can("replacement.manage");
  const u = x.material.uom;
  const done = () => { setModal(null); c.reload(); receipts.reload(); };
  const mine = receipts.data?.items.filter((g) => g.replacement_case_id === x.id) ?? [];
  return (
    <>
      <PageHeader
        title={`${x.number} · ${x.supplier.legal_name}`}
        subtitle={`${x.material.code} ${x.material.name} · ${x.po_number} line ${x.po_line_no}${x.batch_no ? ` · batch ${x.batch_no}` : ""}`}
        actions={
          <>
            {manage && open && <Button variant="secondary" onClick={() => setModal("commit")}>{x.resolution ? "Change commitment" : "Record supplier commitment"}</Button>}
            {manage && x.status === "REPLACEMENT_PENDING" && <Button variant="secondary" onClick={() => setModal("extend")}>Extend deadline</Button>}
            {can("receipts.create") && x.status === "REPLACEMENT_PENDING" && <Button onClick={() => setModal("receive")}>Receive replacement</Button>}
            {can("receipts.create") && <Button variant="secondary" onClick={() => setModal("return")}>Return rejected goods</Button>}
            {manage && open && <Button variant="danger" onClick={() => setModal("close")}>Close case</Button>}
          </>
        }
      />
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={x.status} />
        {x.deadline && x.status === "REPLACEMENT_PENDING" && <span className={x.escalated_at ? "text-red-700" : "text-slate-600"}>Due {x.deadline}{x.escalated_at && " — overdue, escalated"}</span>}
        <Link className="text-indigo-700" href={`/purchase-orders/${x.po_id}`}>PO →</Link>
        {x.shortfall_requirement_id && <Link className="text-indigo-700" href={`/procurement/requirements/${x.shortfall_requirement_id}`}>Linked re-procurement requirement →</Link>}
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {[["Rejected", x.quantity_rejected], ["Replaced (accepted)", x.quantity_replaced], ["Outstanding", x.quantity_outstanding], ["Written off", x.quantity_written_off], ["Returned to supplier", x.quantity_returned]].map(([k, v]) => (
          <Card key={k}><div className="text-xs text-slate-500">{k}</div><div className="mt-1 text-xl font-semibold">{fmtQty(v)} <span className="text-sm text-slate-400">{u}</span></div></Card>
        ))}
      </div>
      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <Card className="space-y-1 text-sm">
            <div><span className="text-slate-500">Rejection reason:</span> {x.rejection_reason ?? "—"}</div>
            <div><span className="text-slate-500">Resolution:</span> {x.resolution?.toLowerCase() ?? "not agreed yet"}{x.quantity_promised && ` · ${fmtQty(x.quantity_promised)} ${u} promised`}</div>
            <div><span className="text-slate-500">Supplier commitment:</span> {x.supplier_commitment ?? "—"}</div>
            {x.close_note && <div><span className="text-slate-500">Closed:</span> {x.close_note}</div>}
          </Card>
          {mine.length > 0 && (
            <Card className="space-y-1 text-sm">
              <div className="font-medium">Replacement deliveries</div>
              {mine.map((g) => <div key={g.id}><Link className="font-mono text-xs text-indigo-700" href={`/receipts/${g.id}`}>{g.number}</Link> · {fmtQty(g.lines[0]?.quantity_received)} {u} · <StatusBadge s={g.status} /></div>)}
            </Card>
          )}
        </div>
        <Card className="space-y-2 text-sm">
          <div className="font-medium">History</div>
          {x.events.map((e) => (
            <div key={e.id} className="border-l-2 border-slate-200 pl-2">
              <div className="text-xs text-slate-400">{fmtDate(e.created_at)}</div>
              <div>{e.event.replaceAll("_", " ").toLowerCase()} {Object.entries(e.data).filter(([, v]) => v !== null).map(([k, v]) => `${k}: ${v}`).join(" · ")}</div>
              {e.note && <div className="text-xs text-slate-500">{e.note}</div>}
            </div>
          ))}
        </Card>
      </div>
      {modal === "commit" && <CommitModal c={x} onClose={() => setModal(null)} onDone={done} />}
      {modal === "extend" && <SimpleModal title="Extend deadline" path={`/replacement-cases/${id}/extend`} fields={[["deadline", "New deadline", "date"], ["reason", "Reason", "text"]]} onClose={() => setModal(null)} onDone={done} />}
      {modal === "return" && <SimpleModal title="Return rejected goods to supplier" path={`/replacement-cases/${id}/return`} fields={[["quantity", `Quantity (${u})`, "number"], ["note", "Gate pass / vehicle / docket", "text"]]} onClose={() => setModal(null)} onDone={done} />}
      {modal === "close" && <CloseModal c={x} onClose={() => setModal(null)} onDone={done} />}
      {modal === "receive" && <ReceiveModal c={x} onClose={() => setModal(null)} />}
    </>
  );
}

function CommitModal({ c, onClose, onDone }: { c: ReplacementCase; onClose: () => void; onDone: () => void }) {
  const due = new Date(Date.now() + 5 * 86400000).toISOString().slice(0, 10);
  const [f, setF] = useState({ resolution: c.resolution ?? "REPLACEMENT", quantity_promised: c.quantity_promised ?? c.quantity_outstanding, deadline: c.deadline ?? due, supplier_commitment: c.supplier_commitment ?? "" });
  const { busy, error, run } = useAction();
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    run(() => api(`/replacement-cases/${c.id}/commitment`, { body: f.resolution === "REFUND" ? { resolution: "REFUND", supplier_commitment: f.supplier_commitment } : f })).then((ok) => ok && onDone());
  };
  return (
    <Modal open onClose={onClose} title="Supplier commitment">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Supplier will"><Select value={f.resolution} onChange={(e) => setF({ ...f, resolution: e.target.value })}><option value="REPLACEMENT">Replace the goods</option><option value="REFUND">Refund (credit note)</option></Select></Field>
        {f.resolution === "REPLACEMENT" && (
          <div className="grid grid-cols-2 gap-3">
            <Field label={`Quantity promised (max ${fmtQty(c.quantity_outstanding)})`}><Input type="number" step="any" value={f.quantity_promised} onChange={(e) => setF({ ...f, quantity_promised: e.target.value })} required /></Field>
            <Field label="Deadline"><Input type="date" value={f.deadline} onChange={(e) => setF({ ...f, deadline: e.target.value })} required /></Field>
          </div>
        )}
        <Field label="Commitment (who, how, when)"><Input value={f.supplier_commitment} onChange={(e) => setF({ ...f, supplier_commitment: e.target.value })} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

function SimpleModal({ title, path, fields, onClose, onDone }: { title: string; path: string; fields: [string, string, string][]; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState<Record<string, string>>({});
  const { busy, error, run } = useAction();
  return (
    <Modal open onClose={onClose} title={title}>
      <form onSubmit={(e) => { e.preventDefault(); run(() => api(path, { body: f })).then((ok) => ok && onDone()); }} className="space-y-3">
        <Alert>{error}</Alert>
        {fields.map(([k, label, type]) => <Field key={k} label={label}><Input type={type} step="any" value={f[k] ?? ""} onChange={(e) => setF({ ...f, [k]: e.target.value })} required /></Field>)}
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

function CloseModal({ c, onClose, onDone }: { c: ReplacementCase; onClose: () => void; onDone: () => void }) {
  const [note, setNote] = useState("");
  const [req, setReq] = useState(true);
  const { busy, error, run } = useAction();
  const out = Number(c.quantity_outstanding);
  return (
    <Modal open onClose={onClose} title={`Close ${c.number}`}>
      <form onSubmit={(e) => { e.preventDefault(); run(() => api(`/replacement-cases/${c.id}/close`, { body: { note, create_requirement: req } })).then((ok) => ok && onDone()); }} className="space-y-3">
        <Alert>{error}</Alert>
        {out > 0 ? (
          <>
            <Alert kind="info">{fmtQty(out)} {c.material.uom} will be written off: finance requests a credit note for it.</Alert>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={req} onChange={(e) => setReq(e.target.checked)} /> Create a linked procurement requirement for {fmtQty(out)} {c.material.uom}</label>
          </>
        ) : <p className="text-sm text-slate-600">Everything has been replaced.</p>}
        <Field label="Note"><Input value={note} onChange={(e) => setNote(e.target.value)} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button variant="danger" disabled={busy}>Close case</Button></div>
      </form>
    </Modal>
  );
}

function ReceiveModal({ c, onClose }: { c: ReplacementCase; onClose: () => void }) {
  const router = useRouter();
  const [f, setF] = useState({ quantity: c.quantity_outstanding, delivery_date: new Date().toISOString().slice(0, 10), batch_no: "", supplier_delivery_ref: "" });
  const [key] = useState(newIdempotencyKey);
  const { busy, error, run } = useAction();
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      const g = await api<Receipt>(`/replacement-cases/${c.id}/receipts`, { body: { ...f, batch_no: f.batch_no || null, supplier_delivery_ref: f.supplier_delivery_ref || null }, headers: { "Idempotency-Key": key } });
      router.push(`/receipts/${g.id}`);
    });
  };
  return (
    <Modal open onClose={onClose} title="Receive replacement goods">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <div className="grid grid-cols-2 gap-3">
          <Field label={`Quantity (outstanding ${fmtQty(c.quantity_outstanding)})`}><Input type="number" step="any" value={f.quantity} onChange={(e) => setF({ ...f, quantity: e.target.value })} required /></Field>
          <Field label="Delivery date"><Input type="date" value={f.delivery_date} onChange={(e) => setF({ ...f, delivery_date: e.target.value })} required /></Field>
          <Field label="Batch / lot"><Input value={f.batch_no} onChange={(e) => setF({ ...f, batch_no: e.target.value })} /></Field>
          <Field label="Challan / DC no."><Input value={f.supplier_delivery_ref} onChange={(e) => setF({ ...f, supplier_delivery_ref: e.target.value })} /></Field>
        </div>
        <p className="text-xs text-slate-500">Goes to quarantine and is inspected again, like any delivery.</p>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Record receipt</Button></div>
      </form>
    </Modal>
  );
}
