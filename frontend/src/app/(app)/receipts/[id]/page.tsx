"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { ReasonModal } from "@/components/ReasonModal";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, Input, inputCls, PageHeader, Table, td, useAction } from "@/components/ui";
import { api, downloadFile, Receipt } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

export default function ReceiptPage() {
  const { id } = useParams<{ id: string }>();
  const { can, me } = useAuth();
  const g = useApi<Receipt>(`/receipts/${id}`);
  const [cancelling, setCancelling] = useState(false);
  const r = g.data;
  if (!r) return <Alert>{g.error}</Alert>;
  const pending = r.status === "PENDING_INSPECTION";
  return (
    <>
      <PageHeader
        title={`${r.number} · ${r.supplier.legal_name}`}
        subtitle={`${r.kind === "REPLACEMENT" ? "Replacement delivery" : "Delivery"} against ${r.po_number} (rev ${r.po_revision}) · ${r.delivery_date} · into ${r.warehouse.code}`}
        actions={pending && can("receipts.create") && <Button variant="danger" onClick={() => setCancelling(true)}>Cancel receipt</Button>}
      />
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={r.status} />
        <Link className="text-indigo-700" href={`/purchase-orders/${r.po_id}`}>PO →</Link>
        {r.replacement_case_id && <Link className="text-indigo-700" href={`/replacements/${r.replacement_case_id}`}>Replacement case →</Link>}
        <span className="text-slate-500">Received by {r.received_by_name} · {fmtDate(r.received_at)}{r.supplier_delivery_ref && ` · DC ${r.supplier_delivery_ref}`}{r.vehicle_ref && ` · vehicle ${r.vehicle_ref}`}</span>
      </div>
      {r.status === "CANCELLED" && <div className="mb-4"><Alert>Cancelled: {r.cancel_reason}</Alert></div>}
      {pending && <div className="mb-4"><Alert kind="info">In quarantine: on hand but not available to any requisition until quality inspection.</Alert></div>}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <Table head={["PO line", "Material", "Batch", "Received", "Accepted", "Rejected", "Reason"]}>
            {r.lines.map((l) => (
              <tr key={l.id}>
                <td className={td}>{l.po_line_no}</td>
                <td className={td}>{l.material.code} {l.material.name}</td>
                <td className={td}>{l.batch_no || "—"}</td>
                <td className={td}>{fmtQty(l.quantity_received)} {l.material.uom}</td>
                <td className={`${td} text-emerald-700`}>{fmtQty(l.quantity_accepted)}</td>
                <td className={`${td} text-red-700`}>{fmtQty(l.quantity_rejected)}</td>
                <td className={`${td} text-xs`}>{l.rejection_reason}</td>
              </tr>
            ))}
          </Table>
          {pending && can("quality.inspect") && (r.received_by_id === me?.id
            ? <Alert kind="info">You received these goods, so another inspector must record the inspection.</Alert>
            : <InspectForm r={r} onDone={g.reload} />)}
        </div>
        <div className="space-y-4">
          {r.inspection && (
            <Card className="space-y-2 text-sm">
              <div className="flex items-center justify-between"><span className="font-medium">Inspection {r.inspection.number}</span><StatusBadge s={r.inspection.result} /></div>
              <div className="text-xs text-slate-500">{r.inspection.inspector_name} · {fmtDate(r.inspection.inspected_at)}</div>
              {r.inspection.notes && <p>{r.inspection.notes}</p>}
              {Object.entries(r.inspection.checks).map(([k, v]) => <div key={k} className="text-xs"><span className="text-slate-500">{k}:</span> {String(v)}</div>)}
              {r.inspection.evidence.map((e) => (
                <button key={e.id} className="block text-left text-indigo-700 hover:underline" onClick={() => downloadFile(`/inspection-evidence/${e.id}`, e.filename)}>{e.filename} <span className="text-xs text-slate-400">sha256 {e.sha256.slice(0, 10)}…</span></button>
              ))}
              <p className="text-xs text-slate-400">Inspection results are final. Rejected quantity opened a replacement/refund case.</p>
            </Card>
          )}
          {r.notes && <Card className="text-sm"><div className="text-xs text-slate-500">Receipt notes</div>{r.notes}</Card>}
        </div>
      </div>
      {cancelling && <ReasonModal title={`Cancel ${r.number}`} path={`/receipts/${id}/cancel`} onClose={() => setCancelling(false)} onDone={() => { setCancelling(false); g.reload(); }} />}
    </>
  );
}

function InspectForm({ r, onDone }: { r: Receipt; onDone: () => void }) {
  const [rows, setRows] = useState(r.lines.map((l) => ({ line_id: l.id, quantity_accepted: l.quantity_received, quantity_rejected: "0", rejection_reason: "" })));
  const [notes, setNotes] = useState("");
  const [checks, setChecks] = useState("");
  const [files, setFiles] = useState<FileList | null>(null);
  const { busy, error, run } = useAction();
  const set = (i: number, k: string, v: string) => setRows(rows.map((x, n) => {
    if (n !== i) return x;
    const recv = Number(r.lines[i].quantity_received);
    const next = { ...x, [k]: v };
    if (k === "quantity_rejected") next.quantity_accepted = String(Math.max(recv - Number(v || 0), 0));
    if (k === "quantity_accepted") next.quantity_rejected = String(Math.max(recv - Number(v || 0), 0));
    return next;
  }));
  const submit = () => run(async () => {
    const checksObj = Object.fromEntries(checks.split("\n").map((l) => l.split(":")).filter((p) => p.length >= 2 && p[0].trim()).map(([k, ...v]) => [k.trim(), v.join(":").trim()]));
    const form = new FormData();
    form.set("payload", JSON.stringify({ lines: rows.map((x) => ({ ...x, rejection_reason: x.rejection_reason || null })), notes: notes || null, checks: checksObj }));
    for (const f of Array.from(files ?? [])) form.append("files", f);
    await api(`/receipts/${r.id}/inspection`, { form, method: "POST" });
    onDone();
  });
  return (
    <Card className="space-y-3">
      <div className="font-medium">Record quality inspection</div>
      <Alert>{error}</Alert>
      {r.lines.map((l, i) => (
        <div key={l.id} className="grid grid-cols-4 items-end gap-2 text-sm">
          <div><div className="font-medium">{l.material.code}</div><div className="text-xs text-slate-500">received {fmtQty(l.quantity_received)} {l.material.uom}{l.batch_no && ` · batch ${l.batch_no}`}</div></div>
          <label className="text-xs text-slate-600">Accepted<Input type="number" step="any" min="0" value={rows[i].quantity_accepted} onChange={(e) => set(i, "quantity_accepted", e.target.value)} /></label>
          <label className="text-xs text-slate-600">Rejected<Input type="number" step="any" min="0" value={rows[i].quantity_rejected} onChange={(e) => set(i, "quantity_rejected", e.target.value)} /></label>
          <label className="text-xs text-slate-600">Rejection reason<Input value={rows[i].rejection_reason} disabled={Number(rows[i].quantity_rejected) === 0} onChange={(e) => set(i, "rejection_reason", e.target.value)} /></label>
        </div>
      ))}
      <textarea className={inputCls} rows={2} placeholder="Inspection notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
      <textarea className={inputCls} rows={2} placeholder={"Measurements, one per line (e.g. thickness: 2.01 mm)"} value={checks} onChange={(e) => setChecks(e.target.value)} />
      <label className="block text-xs text-slate-600">Evidence (photos, test reports)<input type="file" multiple className="mt-1 block text-sm" onChange={(e) => setFiles(e.target.files)} /></label>
      <div className="flex items-center justify-between">
        <span className="text-xs text-slate-500">Accepted → usable stock. Rejected → rejected stock + replacement case. <Badge tone="amber">final</Badge></span>
        <Button onClick={submit} disabled={busy}>Submit inspection</Button>
      </div>
    </Card>
  );
}
