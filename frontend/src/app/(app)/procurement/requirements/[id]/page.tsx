"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ReasonModal } from "@/components/ReasonModal";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, Select, Table, td, useAction } from "@/components/ui";
import { api, inr, Page, Po, RequirementDetail, RequirementVersion, Rfq, SupplierSuggestion } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

function useCountdown(to: string | undefined) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 30000); return () => clearInterval(t); }, []);
  if (!to) return "";
  const ms = new Date(to).getTime() - now;
  if (ms <= 0) return "closing…";
  const h = Math.floor(ms / 3600000), m = Math.floor((ms % 3600000) / 60000);
  return `${h}h ${m}m left`;
}

export default function RequirementPage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useAuth();
  const r = useApi<RequirementDetail>(`/requirements/${id}`);
  const versions = useApi<RequirementVersion[]>(`/requirements/${id}/versions`);
  const rfqs = useApi<Page<Rfq>>("/rfqs", { requirement_id: id, limit: 50 });
  const pos = useApi<Page<Po>>(can("po.read") ? "/purchase-orders" : null, { requirement_id: id, limit: 50 });
  const act = useAction();
  const [modal, setModal] = useState<null | "reopen" | "cancel" | "adjust" | "rfq" | "revise">(null);
  const left = useCountdown(r.data?.window_closes_at);
  const reload = () => { r.reload(); versions.reload(); rfqs.reload(); };
  const req = r.data;
  if (!req) return <Alert>{r.error}</Alert>;
  const manage = can("procurement.manage");
  const unconfirmed = ["COLLECTING", "FINALISED", "RFQ_IN_PROGRESS"].includes(req.status);
  const openRfq = rfqs.data?.items.find((x) => ["DRAFT", "SENT"].includes(x.status));
  const sentRfq = rfqs.data?.items.find((x) => x.status === "SENT");
  const u = req.material.uom;

  const finalise = () => act.run(async () => { await api(`/requirements/${id}/finalise`, { body: {} }); reload(); });

  return (
    <>
      <PageHeader
        title={`${req.number} · ${req.material.name}`}
        subtitle={`Version ${req.version} · created ${fmtDate(req.created_at)}${req.parent_requirement_id ? ` · follows confirmed requirement #${req.parent_requirement_id}` : ""}`}
        actions={manage && (
          <>
            {req.status === "COLLECTING" && <Button onClick={finalise} disabled={act.busy}>Finalise now</Button>}
            {["FINALISED", "RFQ_IN_PROGRESS"].includes(req.status) && <Button variant="secondary" onClick={() => setModal("reopen")}>Reopen{Number(req.waiting_demand) > 0 ? ` (+${fmtQty(req.waiting_demand)} waiting)` : ""}</Button>}
            {unconfirmed && <Button variant="secondary" onClick={() => setModal("adjust")}>Adjust quantity</Button>}
            {can("rfq.manage") && ["FINALISED", "RFQ_IN_PROGRESS"].includes(req.status) && !openRfq && <Button onClick={() => setModal("rfq")}>Create RFQ</Button>}
            {can("rfq.manage") && req.rfq_revision_needed && sentRfq && !rfqs.data?.items.some((x) => x.status === "DRAFT") && <Button onClick={() => setModal("revise")}>Issue revised RFQ</Button>}
            {unconfirmed && <Button variant="danger" onClick={() => setModal("cancel")}>Cancel</Button>}
          </>
        )}
      />
      <Alert>{act.error}</Alert>
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={req.status} />
        {req.status === "COLLECTING" && <span className="text-amber-700">Collecting demand until {fmtDate(req.window_closes_at)} ({left}). New shortages for {req.material.code} join automatically.</span>}
        {req.status === "CANCELLED" && <span className="text-slate-500">Cancelled: {req.cancel_reason}</span>}
        {(rfqs.data?.items.length ?? 0) > 0 && <Link className="font-medium text-indigo-700" href={`/procurement/requirements/${id}/compare`}>Quotations, comparison & recommendation →</Link>}
      </div>
      {req.rfq_revision_needed && <div className="mb-4"><Alert>Quantity changed since {req.latest_rfq_number} was sent ({fmtQty(req.latest_rfq_quantity)} → {fmtQty(req.procurement_quantity)} {u}). Review quotations and issue a revised RFQ if needed.</Alert></div>}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Card><div className="text-xs text-slate-500">Net shortage (live)</div><div className="mt-1 text-xl font-semibold">{fmtQty(req.shortage_quantity)} <span className="text-sm text-slate-400">{u}</span></div></Card>
        <Card><div className="text-xs text-slate-500">To procure</div><div className="mt-1 text-xl font-semibold text-indigo-700">{fmtQty(req.procurement_quantity)} <span className="text-sm text-slate-400">{u}</span></div>{req.adjustment_reason && <div className="text-xs text-slate-500">Adjusted: {req.adjustment_reason}</div>}</Card>
        <Card><div className="text-xs text-slate-500">Requisitions linked</div><div className="mt-1 text-xl font-semibold">{req.line_count}</div></Card>
        <Card><div className="text-xs text-slate-500">Waiting (after window)</div><div className={`mt-1 text-xl font-semibold ${Number(req.waiting_demand) > 0 ? "text-amber-700" : ""}`}>{fmtQty(req.waiting_demand)}</div></Card>
      </div>

      <h2 className="mb-2 mt-6 text-sm font-semibold uppercase tracking-wide text-slate-500">Originating requisitions</h2>
      <Table head={["Requisition", "Plant", "Requested by", "Needed by", "Priority", "Shortage", "Short now", "Joined"]} empty={req.lines.length === 0}>
        {req.lines.map((l) => (
          <tr key={l.id} className={l.active ? "" : "opacity-50"}>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/requisitions/${l.requisition_id}`}>{l.requisition_number}</Link></td>
            <td className={td}>{l.facility_code}</td>
            <td className={td}>{l.requested_by}</td>
            <td className={td}>{l.required_by}</td>
            <td className={td}><StatusBadge s={l.priority} /></td>
            <td className={td}><span className="font-mono text-xs">{l.shortage_number}</span> <StatusBadge s={l.shortage_status} /></td>
            <td className={`${td} font-medium`}>{fmtQty(l.quantity_short)} {u}</td>
            <td className={`${td} text-xs text-slate-500`}>v{l.added_in_version} · {fmtDate(l.added_at)}</td>
          </tr>
        ))}
      </Table>

      <h2 className="mb-2 mt-6 text-sm font-semibold uppercase tracking-wide text-slate-500">RFQs</h2>
      <Table head={["RFQ", "Qty", "Suppliers", "Responses", "Due", "Status"]} empty={rfqs.data?.items.length === 0}>
        {rfqs.data?.items.map((q) => (
          <tr key={q.id}>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/rfqs/${q.id}`}>{q.number}</Link>{q.revision_of_id && <Badge tone="amber">revision</Badge>}</td>
            <td className={td}>{fmtQty(q.quantity)} {u}</td>
            <td className={td}>{q.recipients.length}</td>
            <td className={td}>{q.recipients.filter((x) => x.response_status === "RESPONDED").length}</td>
            <td className={td}>{fmtDate(q.response_due_at)}</td>
            <td className={td}><StatusBadge s={q.status} /></td>
          </tr>
        ))}
      </Table>

      {(pos.data?.items.length ?? 0) > 0 && (
        <>
          <h2 className="mb-2 mt-6 text-sm font-semibold uppercase tracking-wide text-slate-500">Purchase orders</h2>
          <Table head={["PO", "Supplier", "Total", "Status"]}>
            {pos.data!.items.map((p) => (
              <tr key={p.id}>
                <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/purchase-orders/${p.id}`}>{p.number}</Link></td>
                <td className={td}>{p.supplier.legal_name}</td>
                <td className={td}>{inr(p.total)}</td>
                <td className={td}><StatusBadge s={p.status} /></td>
              </tr>
            ))}
          </Table>
        </>
      )}

      <h2 className="mb-2 mt-6 text-sm font-semibold uppercase tracking-wide text-slate-500">Version history</h2>
      <ol className="space-y-2">
        {versions.data?.map((v) => (
          <li key={v.id} className="rounded-md border border-slate-200 bg-white p-3 text-sm">
            <div className="flex justify-between"><span><b>v{v.version}</b> {v.event.replaceAll("_", " ").toLowerCase()}{v.reason && <span className="text-slate-500"> — {v.reason}</span>}</span><span className="text-xs text-slate-400">{fmtDate(v.created_at)}</span></div>
            <div className="mt-1 text-xs text-slate-500">status {String(v.snapshot.status)} · shortage {fmtQty(String(v.snapshot.shortage_quantity))} · to procure {fmtQty(String(v.snapshot.procurement_quantity))} · {(v.snapshot.lines as unknown[]).length} line(s)</div>
          </li>
        ))}
      </ol>

      {modal === "reopen" && <ReasonModal title={`Reopen ${req.number}`} path={`/requirements/${id}/reopen`} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
      {modal === "cancel" && <ReasonModal title={`Cancel ${req.number}`} path={`/requirements/${id}/cancel`} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
      {modal === "adjust" && <AdjustModal req={req} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
      {(modal === "rfq" || modal === "revise") && <CreateRfq req={req} revisionOf={modal === "revise" ? sentRfq : undefined} onClose={() => setModal(null)} />}
    </>
  );
}

function AdjustModal({ req, onClose, onDone }: { req: RequirementDetail; onClose: () => void; onDone: () => void }) {
  const [qty, setQty] = useState(req.adjusted_quantity ?? req.shortage_quantity);
  const [reason, setReason] = useState("");
  const { busy, error, run } = useAction();
  const save = (quantity: string | null) => run(() => api(`/requirements/${req.id}/adjust`, { body: { quantity, reason } })).then((ok) => ok && onDone());
  return (
    <Modal open onClose={onClose} title="Adjust procurement quantity">
      <form onSubmit={(e) => { e.preventDefault(); save(qty); }} className="space-y-3">
        <Alert>{error}</Alert>
        <p className="text-sm text-slate-600">Calculated shortage: <b>{fmtQty(req.shortage_quantity)} {req.material.uom}</b>. Adjust for MOQ, pack size or planned buffer. The reason is recorded.</p>
        <Field label={`Quantity to procure (${req.material.uom})`}><Input type="number" step="any" min="0" value={qty} onChange={(e) => setQty(e.target.value)} required /></Field>
        <Field label="Reason"><Input value={reason} onChange={(e) => setReason(e.target.value)} required /></Field>
        <div className="flex justify-between">
          {req.adjusted_quantity !== null ? <Button type="button" variant="secondary" disabled={!reason || busy} onClick={() => save(null)}>Use calculated shortage</Button> : <span />}
          <div className="flex gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Save</Button></div>
        </div>
      </form>
    </Modal>
  );
}

function CreateRfq({ req, revisionOf, onClose }: { req: RequirementDetail; revisionOf?: Rfq; onClose: () => void }) {
  const router = useRouter();
  const sug = useApi<SupplierSuggestion[]>("/suppliers/suggestions", { material_id: req.material.id });
  const [picked, setPicked] = useState<Record<number, string>>({});
  const due = new Date(Date.now() + 48 * 3600000);
  const [f, setF] = useState({ quantity: req.procurement_quantity, response_due_at: new Date(due.getTime() - due.getTimezoneOffset() * 60000).toISOString().slice(0, 16), notes: "" });
  const { busy, error, run } = useAction();

  useEffect(() => {
    if (revisionOf) setPicked(Object.fromEntries(revisionOf.recipients.map((x) => [x.supplier.id, x.channel])));
  }, [revisionOf]);

  const toggle = (s: SupplierSuggestion) => setPicked((p) => {
    const n = { ...p };
    if (n[s.supplier_id]) delete n[s.supplier_id]; else n[s.supplier_id] = s.default_channel ?? "EMAIL";
    return n;
  });
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const rfq = await run(() => api<Rfq>("/rfqs", { body: {
      requirement_id: req.id, quantity: f.quantity, response_due_at: new Date(f.response_due_at).toISOString(), notes: f.notes || null,
      revision_of_id: revisionOf?.id ?? null,
      recipients: Object.entries(picked).map(([sid, channel]) => ({ supplier_id: Number(sid), channel })),
    } }));
    if (rfq) router.push(`/rfqs/${rfq.id}`);
  };
  return (
    <Modal open onClose={onClose} title={revisionOf ? `Revised RFQ (replaces ${revisionOf.number})` : `RFQ for ${req.number}`}>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <div className="grid grid-cols-2 gap-3">
          <Field label={`Quantity (${req.material.uom})`}><Input type="number" step="any" value={f.quantity} onChange={(e) => setF({ ...f, quantity: e.target.value })} required /></Field>
          <Field label="Quotes due by"><Input type="datetime-local" value={f.response_due_at} onChange={(e) => setF({ ...f, response_due_at: e.target.value })} required /></Field>
        </div>
        <Field label="Suppliers" hint="Suppliers mapped to this material are listed first. New suppliers without history stay eligible.">
          <div className="max-h-64 space-y-1 overflow-y-auto rounded-md border border-slate-200 p-2">
            {sug.data?.map((s) => (
              <div key={s.supplier_id} className="flex items-center justify-between gap-2 text-sm">
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={!!picked[s.supplier_id]} onChange={() => toggle(s)} />
                  <span>{s.name} <span className="text-xs text-slate-400">{s.code}</span></span>
                  {s.is_new ? <Badge tone="indigo">new</Badge> : <span className="text-xs text-slate-500">{s.rfqs_responded}/{s.rfqs_invited} responded</span>}
                  {s.lead_time_days !== null && <span className="text-xs text-slate-400">{s.lead_time_days}d lead</span>}
                  {!s.contact_verified && <Badge tone="amber">contact unverified</Badge>}
                </label>
                {picked[s.supplier_id] && (
                  <Select className="!w-32 !py-0.5 text-xs" value={picked[s.supplier_id]} onChange={(e) => setPicked({ ...picked, [s.supplier_id]: e.target.value })}>
                    {["EMAIL", "WHATSAPP", "PHONE", "PORTAL"].map((c) => <option key={c}>{c}</option>)}
                  </Select>
                )}
              </div>
            ))}
            {sug.data?.length === 0 && <p className="text-sm text-slate-400">No active supplier is mapped to this material. <Link className="text-indigo-700" href="/suppliers">Map one in Suppliers</Link>.</p>}
          </div>
        </Field>
        <Field label="Notes to suppliers (optional)"><Input value={f.notes} onChange={(e) => setF({ ...f, notes: e.target.value })} /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy || Object.keys(picked).length === 0}>Create draft</Button></div>
      </form>
    </Modal>
  );
}
