"use client";

import { useState } from "react";
import { ImportDialog } from "@/components/ImportDialog";
import { MaterialPicker } from "@/components/MaterialPicker";
import { Alert, Badge, Button, Field, Input, Modal, PageHeader, Pager, Select, Table, td, useAction } from "@/components/ui";
import { api, Material, OpeningEntry, Page, Warehouse } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const LIMIT = 100;

export default function OpeningStockPage() {
  const { can } = useAuth();
  const [status, setStatus] = useState("PENDING_VERIFICATION");
  const [warehouse, setWarehouse] = useState("");
  const [offset, setOffset] = useState(0);
  const [verifying, setVerifying] = useState<OpeningEntry | null>(null);
  const [direct, setDirect] = useState(false);
  const [importing, setImporting] = useState(false);
  const whs = useApi<Warehouse[]>("/warehouses");
  const list = useApi<Page<OpeningEntry>>("/opening-stock", { status, warehouse_id: warehouse, limit: LIMIT, offset });
  const cancel = useAction();
  const canCount = can("inventory.opening.count");

  const doCancel = async (e: OpeningEntry) => {
    const reason = prompt("Reason for cancelling this entry?");
    if (!reason) return;
    if (await cancel.run(() => api(`/opening-stock/${e.id}/cancel`, { body: { reason } }))) list.reload();
  };

  return (
    <>
      <PageHeader
        title="Opening stock verification"
        subtitle="Spreadsheet quantities are reference only. Stock is created only from a physical count entered by a verifying employee."
        actions={
          <>
            {can("materials.import") && <Button variant="secondary" onClick={() => setImporting(true)}>Import reference sheet</Button>}
            {canCount && <Button onClick={() => setDirect(true)}>Record a count</Button>}
          </>
        }
      />
      <div className="mb-4 flex flex-wrap gap-3">
        <Select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }} className="max-w-xs">
          <option value="PENDING_VERIFICATION">Pending verification</option>
          <option value="POSTED">Posted (verified)</option>
          <option value="CANCELLED">Cancelled</option>
          <option value="">All</option>
        </Select>
        <Select value={warehouse} onChange={(e) => { setWarehouse(e.target.value); setOffset(0); }} className="max-w-xs">
          <option value="">All warehouses</option>
          {(whs.data ?? []).map((w) => <option key={w.id} value={w.id}>{w.code}</option>)}
        </Select>
      </div>
      <Alert>{list.error || cancel.error}</Alert>
      <Table head={["Material", "Warehouse", "Batch", "Location", "Reference qty", "Counted qty", "Status", "Verified", ""]} empty={list.data?.items.length === 0}>
        {list.data?.items.map((e) => {
          const variance = e.counted_quantity !== null && e.reference_quantity !== null ? Number(e.counted_quantity) - Number(e.reference_quantity) : null;
          return (
            <tr key={e.id}>
              <td className={td}><span className="font-mono text-xs">{e.material.code}</span> {e.material.name}</td>
              <td className={td}>{e.warehouse.code}</td>
              <td className={`${td} text-xs`}>{e.batch_no || "—"}</td>
              <td className={`${td} text-xs`}>{e.location || "—"}</td>
              <td className={`${td} text-slate-400`} title={e.reference_source ?? ""}>{e.status === "PENDING_VERIFICATION" && e.reference_quantity !== null ? <span className="text-xs italic">hidden until counted</span> : fmtQty(e.reference_quantity)}</td>
              <td className={`${td} font-medium`}>
                {fmtQty(e.counted_quantity)}
                {variance !== null && variance !== 0 && <span className={`ml-1 text-xs ${variance < 0 ? "text-red-600" : "text-amber-600"}`}>({variance > 0 ? "+" : ""}{fmtQty(variance)})</span>}
              </td>
              <td className={td}><Badge tone={e.status === "POSTED" ? "green" : e.status === "CANCELLED" ? "slate" : "amber"}>{e.status.replace("_", " ").toLowerCase()}</Badge></td>
              <td className={`${td} text-xs text-slate-500`}>{fmtDate(e.verified_at)}</td>
              <td className={`${td} whitespace-nowrap`}>
                {canCount && e.status === "PENDING_VERIFICATION" && (
                  <>
                    <Button className="!px-2 !py-0.5 text-xs" onClick={() => setVerifying(e)}>Enter count</Button>{" "}
                    <button className="text-xs text-slate-500 hover:text-red-600" onClick={() => doCancel(e)}>cancel</button>
                  </>
                )}
              </td>
            </tr>
          );
        })}
      </Table>
      {list.data && <Pager total={list.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />}

      {verifying && <VerifyModal entry={verifying} onClose={() => setVerifying(null)} onDone={() => { setVerifying(null); list.reload(); }} />}
      {direct && <DirectCount warehouses={whs.data ?? []} onClose={() => setDirect(false)} onDone={() => { setDirect(false); list.reload(); }} />}
      <ImportDialog
        open={importing}
        onClose={() => setImporting(false)}
        onDone={() => list.reload()}
        endpoint="/imports/opening-stock-reference"
        title="Import legacy stock sheet (reference only)"
        help={<>Columns: <code>warehouse_code, material_code, quantity</code> (required), <code>batch_no, location</code>. Rows become <b>pending verification</b> entries. They do <b>not</b> create stock until someone physically counts and verifies them.</>}
      />
    </>
  );
}

function VerifyModal({ entry, onClose, onDone }: { entry: OpeningEntry; onClose: () => void; onDone: () => void }) {
  const [qty, setQty] = useState("");
  const [location, setLocation] = useState(entry.location ?? "");
  const [remarks, setRemarks] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const { busy, error, run } = useAction();
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (await run(() => api(`/opening-stock/${entry.id}/verify`, { body: { counted_quantity: qty, location: location || null, remarks: remarks || null } }))) onDone();
  };
  return (
    <Modal open onClose={onClose} title="Enter physical count">
      <form onSubmit={submit} className="space-y-3">
        <div className="rounded-md bg-slate-50 p-3 text-sm">
          <div><span className="font-mono text-xs">{entry.material.code}</span> {entry.material.name}</div>
          <div className="text-slate-500">{entry.warehouse.code}{entry.batch_no && ` · batch ${entry.batch_no}`}</div>
        </div>
        <Alert>{error}</Alert>
        {/* The spreadsheet reference qty is intentionally NOT shown or pre-filled, so the count is done blind. */}
        <Field label={`Counted quantity (${entry.material.uom}) *`} hint="Enter what you physically counted. The sheet quantity is hidden so the count stays independent.">
          <Input type="number" step="0.0001" min="0" value={qty} onChange={(e) => setQty(e.target.value)} required autoFocus />
        </Field>
        <Field label="Location / bin"><Input value={location} onChange={(e) => setLocation(e.target.value)} /></Field>
        <Field label="Remarks"><Input value={remarks} onChange={(e) => setRemarks(e.target.value)} /></Field>
        <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-0.5" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} /> I physically counted this stock. My name and the time will be recorded.</label>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy || !confirmed}>Verify &amp; post</Button></div>
      </form>
    </Modal>
  );
}

function DirectCount({ warehouses, onClose, onDone }: { warehouses: Warehouse[]; onClose: () => void; onDone: () => void }) {
  const [material, setMaterial] = useState<Material | null>(null);
  const [f, setF] = useState({ wh: "", batch: "", location: "", qty: "", remarks: "" });
  const [confirmed, setConfirmed] = useState(false);
  const { busy, error, run } = useAction();
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!material) return;
    const ok = await run(() => api("/opening-stock/count", { body: { material_id: material.id, warehouse_id: Number(f.wh), batch_no: f.batch, location: f.location || null, counted_quantity: f.qty, remarks: f.remarks || null } }));
    if (ok) onDone();
  };
  return (
    <Modal open onClose={onClose} title="Record a physical count">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Material *"><MaterialPicker value={material} onChange={setMaterial} /></Field>
        <Field label="Warehouse *"><Select value={f.wh} onChange={(e) => setF({ ...f, wh: e.target.value })} required><option value="" />{warehouses.map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name}</option>)}</Select></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Batch / lot"><Input value={f.batch} onChange={(e) => setF({ ...f, batch: e.target.value })} /></Field>
          <Field label="Location / bin"><Input value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} /></Field>
        </div>
        <Field label={`Counted quantity${material ? ` (${material.uom})` : ""} *`}><Input type="number" step="0.0001" min="0" value={f.qty} onChange={(e) => setF({ ...f, qty: e.target.value })} required /></Field>
        <Field label="Remarks"><Input value={f.remarks} onChange={(e) => setF({ ...f, remarks: e.target.value })} /></Field>
        <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-0.5" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} /> I physically counted this stock.</label>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy || !confirmed || !material}>Verify &amp; post</Button></div>
      </form>
    </Modal>
  );
}
