"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useRef, useState } from "react";
import { AuditTrail } from "@/components/AuditTrail";
import { ReasonModal } from "@/components/ReasonModal";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Button, Card, Field, Input, Modal, PageHeader, Select, Table, td, useAction } from "@/components/ui";
import { api, AuditEntry, AvailabilityRow, Material, newIdempotencyKey, Page, Requisition, Txn } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

export default function RequisitionDetail() {
  const { id } = useParams<{ id: string }>();
  const { me, can } = useAuth();
  const req = useApi<Requisition>(`/requisitions/${id}`);
  const issues = useApi<Txn[]>(`/requisitions/${id}/issues`);
  const audit = useApi<Page<AuditEntry>>(can("audit.read") ? "/audit-logs" : null, { entity_type: "requisition", entity_id: id, limit: 100 });
  const r = req.data;
  const avail = useApi<AvailabilityRow[]>(r && can("inventory.read") ? `/materials/${r.material.id}/availability` : null);
  const act = useAction();
  const [modal, setModal] = useState<null | "modify" | "cancel" | "close" | "reject">(null);

  const reload = () => { req.reload(); issues.reload(); audit.reload(); avail.reload(); };
  if (!r) return <Alert>{req.error}</Alert>;
  const mine = r.requested_by.id === me?.id;
  const open = ["APPROVED", "PARTIALLY_ISSUED"].includes(r.status);
  const owner = mine || can("requisitions.approve");
  const u = r.material.uom;

  const approve = () => act.run(async () => { await api(`/requisitions/${id}/approve`, { body: {} }); reload(); });
  const recheck = () => act.run(async () => { await api(`/requisitions/${id}/recheck`, { method: "POST" }); reload(); });

  return (
    <>
      <PageHeader
        title={`${r.number} · ${r.material.name}`}
        subtitle={`Raised by ${r.requested_by.full_name} on ${fmtDate(r.created_at)} · ${r.facility.name} / ${r.warehouse.code}`}
        actions={
          <>
            {r.status === "PENDING_APPROVAL" && can("requisitions.approve") && !mine && (
              <><Button onClick={approve} disabled={act.busy}>Approve</Button><Button variant="danger" onClick={() => setModal("reject")}>Reject</Button></>
            )}
            {open && <Button variant="secondary" onClick={recheck} disabled={act.busy}>Check stock again</Button>}
            {owner && (open || r.status === "PENDING_APPROVAL") && <Button variant="secondary" onClick={() => setModal("modify")}>Modify</Button>}
            {owner && Number(r.quantity_issued) === 0 && (open || r.status === "PENDING_APPROVAL") && <Button variant="secondary" onClick={() => setModal("cancel")}>Cancel</Button>}
            {owner && r.status === "PARTIALLY_ISSUED" && <Button variant="secondary" onClick={() => setModal("close")}>Close remainder</Button>}
            {open && <Link href={`/print/requisitions/${r.id}`} target="_blank"><Button variant="secondary">Issue slip</Button></Link>}
          </>
        }
      />
      <Alert>{act.error}</Alert>
      <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
        <StatusBadge s={r.status} /> <StatusBadge s={r.priority} />
        <span className="text-slate-500">Needed by <b>{r.required_by}</b></span>
        <span className="text-slate-500">· {r.fulfilment_preference === "WAIT_FOR_FULL" ? "Waits for full quantity" : "Partial issue allowed"}</span>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <Qty label="Requested" v={r.quantity_requested} u={u} />
        <Qty label="Reserved for you" v={r.quantity_reserved} u={u} tone="indigo" />
        <Qty label="Issued" v={r.quantity_issued} u={u} tone="green" />
        <Qty label="Remaining" v={r.quantity_remaining} u={u} />
        <Qty label="Short" v={r.quantity_short} u={u} tone={Number(r.quantity_short) > 0 ? "red" : undefined} />
      </div>

      {r.shortage && (
        <Card className={`mt-4 ${r.shortage.status === "OPEN" ? "border-red-200 bg-red-50/40" : ""}`}>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <div>
              <span className="font-medium">Shortage {r.shortage.number}</span> <StatusBadge s={r.shortage.status} />
              <div className="mt-1 text-slate-600">
                When checked: requested {fmtQty(r.quantity_requested)}, available {fmtQty(r.shortage.available_at_creation)}, short {fmtQty(r.shortage.initial_shortage)} {u}.
                {r.shortage.status === "OPEN" && <> Still short <b>{fmtQty(r.shortage.quantity_short)} {u}</b>.</>}
              </div>
            </div>
            {r.shortage.requirement_number ? (
              can("procurement.read")
                ? <Link className="text-indigo-700" href={`/procurement/requirements/${r.shortage.requirement_id}`}>Procurement: {r.shortage.requirement_number} →</Link>
                : <span className="text-slate-500">Procurement: {r.shortage.requirement_number}</span>
            ) : r.shortage.status === "OPEN" && <span className="text-amber-700">Waiting for procurement review</span>}
          </div>
          {r.shortage.status === "OPEN" && mine && (
            <p className="mt-2 text-xs text-slate-500">Options: take a partial issue of what is reserved, reduce the quantity (Modify), or switch to “wait for the full quantity”.</p>
          )}
        </Card>
      )}

      <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          {open && can("requisitions.issue") && <IssuePanel r={r} onDone={reload} />}
          <Card>
            <div className="mb-2 text-sm font-medium">Issues</div>
            <Table head={["Txn", "When", "Batch", "Qty", "Note"]} empty={issues.data?.length === 0}>
              {issues.data?.map((t) => t.lines.map((l) => (
                <tr key={l.id}>
                  <td className={`${td} font-mono text-xs`}>{t.txn_number}</td>
                  <td className={td}>{fmtDate(t.performed_at)}</td>
                  <td className={td}>{l.batch_no || "—"}</td>
                  <td className={td}>{fmtQty(-Number(l.quantity))} {u}</td>
                  <td className={td}>{t.reason ?? ""}</td>
                </tr>
              )))}
            </Table>
          </Card>
          {(r.specification || r.remarks || r.approval_note || r.close_reason) && (
            <Card className="space-y-1 text-sm">
              {r.specification && <div><span className="text-slate-500">Specification:</span> {r.specification}</div>}
              {r.remarks && <div><span className="text-slate-500">Remarks:</span> {r.remarks}</div>}
              {r.approval_note && <div><span className="text-slate-500">Approval:</span> {r.approval_note}</div>}
              {r.close_reason && <div><span className="text-slate-500">Closed/rejected:</span> {r.close_reason}</div>}
            </Card>
          )}
        </div>
        <div className="space-y-4">
          {avail.data && (
            <Card>
              <div className="mb-2 text-sm font-medium">Stock of {r.material.code} by store</div>
              <ul className="space-y-1 text-sm">
                {avail.data.map((a) => (
                  <li key={a.warehouse.id} className="flex justify-between">
                    <span>{a.warehouse.code}{a.warehouse.id === r.warehouse.id && " (this store)"}</span>
                    <span><b>{fmtQty(a.available)}</b> <span className="text-xs text-slate-400">avail · {fmtQty(a.on_hand)} on hand</span></span>
                  </li>
                ))}
                {avail.data.length === 0 && <li className="text-slate-400">No usable stock anywhere</li>}
              </ul>
            </Card>
          )}
          {audit.data && <div><div className="mb-2 text-sm font-medium">History</div><AuditTrail entries={audit.data.items} /></div>}
        </div>
      </div>
      {modal === "modify" && <ModifyModal r={r} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
      {(modal === "cancel" || modal === "close" || modal === "reject") && (
        <ReasonModal
          title={{ cancel: "Cancel requisition", close: "Close remaining quantity", reject: "Reject requisition" }[modal]}
          path={`/requisitions/${id}/${modal}`}
          onClose={() => setModal(null)}
          onDone={() => { setModal(null); reload(); }}
        />
      )}
    </>
  );
}

function Qty({ label, v, u, tone }: { label: string; v: string; u: string; tone?: "indigo" | "green" | "red" }) {
  const c = tone === "red" ? "text-red-700" : tone === "green" ? "text-emerald-700" : tone === "indigo" ? "text-indigo-700" : "";
  return <Card><div className="text-xs text-slate-500">{label}</div><div className={`mt-1 text-xl font-semibold ${c}`}>{fmtQty(v)} <span className="text-sm font-normal text-slate-400">{u}</span></div></Card>;
}

function IssuePanel({ r, onDone }: { r: Requisition; onDone: () => void }) {
  const [scan, setScan] = useState("");
  const [scanned, setScanned] = useState<string | null>(null);
  const [scanMsg, setScanMsg] = useState<string | null>(null);
  const [qty, setQty] = useState("");
  const [batch, setBatch] = useState("");
  const [remarks, setRemarks] = useState("");
  const [ok, setOk] = useState<string | null>(null);
  const key = useRef(newIdempotencyKey());
  const { busy, error, run } = useAction();

  const checkScan = async () => {
    if (!scan.trim()) return;
    setScanMsg(null);
    try {
      const m = await api<Material>("/barcodes/lookup", { params: { code: scan.trim() } });
      if (m.id !== r.material.id) { setScanned(null); setScanMsg(`✗ Scanned ${m.code} — this requisition is for ${r.material.code}`); }
      else { setScanned(scan.trim()); setScanMsg(`✓ ${m.code} confirmed`); }
    } catch { setScanned(null); setScanMsg("✗ Barcode not registered"); }
    setScan("");
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const t = await run(() => api<Txn>(`/requisitions/${r.id}/issue`, {
      body: { quantity: qty, batch_no: batch, scanned_barcode: scanned, remarks: remarks || null },
      headers: { "Idempotency-Key": key.current },
    }));
    if (t) {
      setOk(`Issued ${qty} ${r.material.uom} (${t.txn_number})`);
      key.current = newIdempotencyKey();
      setQty(""); setRemarks(""); setScanned(null); setScanMsg(null);
      onDone();
    }
  };

  return (
    <Card className="border-indigo-200" >
      <div id="issue" className="mb-2 text-sm font-medium">Issue material</div>
      {!r.can_issue_now ? (
        <Alert kind="info">{Number(r.quantity_reserved) === 0 ? "Nothing reserved yet — waiting for stock." : "The requester asked to wait until the full quantity is available."}</Alert>
      ) : (
        <form onSubmit={submit} className="space-y-3">
          <Alert>{error}</Alert>
          <Alert kind="success">{ok}</Alert>
          <Field label="Scan material barcode" hint="Scanning confirms the item; you still count and enter the quantity.">
            <Input autoFocus placeholder="Scan…" value={scan} onChange={(e) => setScan(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); checkScan(); } }} />
          </Field>
          {scanMsg && <div className={`text-sm ${scanned ? "text-emerald-700" : "text-red-700"}`}>{scanMsg}</div>}
          <div className="grid grid-cols-3 gap-3">
            <Field label={`Quantity counted (max ${fmtQty(r.quantity_reserved)} ${r.material.uom})`}><Input type="number" step="any" min="0" max={r.quantity_reserved} value={qty} onChange={(e) => setQty(e.target.value)} required /></Field>
            <Field label="Batch (optional)"><Input value={batch} onChange={(e) => setBatch(e.target.value)} /></Field>
            <Field label="Remarks"><Input value={remarks} onChange={(e) => setRemarks(e.target.value)} /></Field>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-xs text-slate-500">{scanned ? "Material verified by scan" : "No scan — material will be recorded as manually selected"}</span>
            <Button disabled={busy || !qty}>Confirm issue</Button>
          </div>
        </form>
      )}
    </Card>
  );
}

function ModifyModal({ r, onClose, onDone }: { r: Requisition; onClose: () => void; onDone: () => void }) {
  const pending = r.status === "PENDING_APPROVAL";
  const [f, setF] = useState({ quantity: r.quantity_requested, fulfilment_preference: r.fulfilment_preference, priority: r.priority, required_by: r.required_by, reason: "" });
  const { busy, error, run } = useAction();
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const body: Record<string, unknown> = { reason: f.reason };
    if (Number(f.quantity) !== Number(r.quantity_requested)) body.quantity = f.quantity;
    if (f.fulfilment_preference !== r.fulfilment_preference) body.fulfilment_preference = f.fulfilment_preference;
    if (f.priority !== r.priority) body.priority = f.priority;
    if (f.required_by !== r.required_by) body.required_by = f.required_by;
    if (await run(() => api(`/requisitions/${r.id}`, { method: "PATCH", body }))) onDone();
  };
  return (
    <Modal open onClose={onClose} title={`Modify ${r.number}`}>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label={`Quantity (${r.material.uom})`} hint={pending ? undefined : "After approval the quantity can only be reduced. Raise a new requisition for more."}>
          <Input type="number" step="any" min={r.quantity_issued} max={pending ? undefined : r.quantity_requested} value={f.quantity} onChange={(e) => setF({ ...f, quantity: e.target.value })} />
        </Field>
        <div className="grid grid-cols-3 gap-3">
          <Field label="If short"><Select value={f.fulfilment_preference} onChange={(e) => setF({ ...f, fulfilment_preference: e.target.value })}><option value="PARTIAL_ALLOWED">Partial OK</option><option value="WAIT_FOR_FULL">Wait for full</option></Select></Field>
          <Field label="Priority"><Select value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })}>{["LOW", "NORMAL", "HIGH", "URGENT"].map((p) => <option key={p}>{p}</option>)}</Select></Field>
          <Field label="Required by"><Input type="date" value={f.required_by} onChange={(e) => setF({ ...f, required_by: e.target.value })} /></Field>
        </div>
        <Field label="Reason"><Input value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Back</Button><Button disabled={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}
