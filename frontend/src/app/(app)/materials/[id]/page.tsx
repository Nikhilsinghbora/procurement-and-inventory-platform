"use client";

import { Fragment, use, useState } from "react";
import { AuditTrail } from "@/components/AuditTrail";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, Table, td, useAction } from "@/components/ui";
import { api, AuditEntry, Material, SummaryRow } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtQty, useApi } from "@/lib/hooks";

export default function MaterialDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { can } = useAuth();
  const m = useApi<Material>(`/materials/${id}`);
  const hist = useApi<AuditEntry[]>(`/materials/${id}/history`);
  const stock = useApi<SummaryRow[]>(m.data ? "/inventory/summary" : null, { q: m.data?.code });
  const [editing, setEditing] = useState(false);
  const [addingBc, setAddingBc] = useState(false);
  const retire = useAction();

  if (!m.data) return <Alert>{m.error}</Alert>;
  const mat = m.data;
  const reload = () => { m.reload(); hist.reload(); };
  const myStock = (stock.data ?? []).filter((r) => r.material.id === mat.id);

  const retireBarcode = async (bid: number) => {
    const reason = prompt("Reason for retiring this barcode?");
    if (!reason) return;
    await retire.run(() => api(`/barcodes/${bid}/deactivate`, { body: { reason } }));
    reload();
  };

  return (
    <>
      <PageHeader
        title={`${mat.code} — ${mat.name}`}
        subtitle={`${mat.category} · ${mat.uom} · version ${mat.version}`}
        actions={can("materials.write") && <Button onClick={() => setEditing(true)}>Edit (controlled change)</Button>}
      />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <h3 className="mb-2 text-sm font-semibold text-slate-700">Details</h3>
          <dl className="grid grid-cols-3 gap-y-2 text-sm">
            <dt className="text-slate-500">Status</dt><dd className="col-span-2">{mat.is_active ? <Badge tone="green">Active</Badge> : <Badge>Inactive</Badge>} {mat.is_critical && <Badge tone="red">critical</Badge>}</dd>
            <dt className="text-slate-500">Description</dt><dd className="col-span-2">{mat.description || "—"}</dd>
            {Object.entries(mat.specifications).map(([k, v]) => (
              <Fragment key={k}><dt className="text-slate-500">{k}</dt><dd className="col-span-2">{String(v)}</dd></Fragment>
            ))}
          </dl>
        </Card>
        <Card>
          <div className="mb-2 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-700">Barcodes</h3>
            {can("materials.write") && <button className="text-xs text-indigo-600" onClick={() => setAddingBc(true)}>+ add / generate</button>}
          </div>
          <Alert>{retire.error}</Alert>
          <ul className="space-y-1.5 text-sm">
            {mat.barcodes.map((b) => (
              <li key={b.id} className={`flex items-center justify-between ${b.is_active ? "" : "text-slate-400 line-through"}`}>
                <span className="font-mono text-xs">{b.barcode}</span>
                <span className="flex items-center gap-1">
                  {b.is_primary && <Badge tone="indigo">primary</Badge>}
                  <Badge>{b.source.toLowerCase()}</Badge>
                  {b.is_active && can("materials.write") && <button className="text-xs text-red-500" onClick={() => retireBarcode(b.id)}>retire</button>}
                </span>
              </li>
            ))}
            {mat.barcodes.length === 0 && <li className="text-slate-400">No barcodes</li>}
          </ul>
        </Card>
      </div>

      <h3 className="mb-2 mt-6 text-sm font-semibold text-slate-700">Stock by warehouse</h3>
      <Table head={["Warehouse", "Usable", "Quarantine", "Rejected", "Damaged"]} empty={myStock.length === 0}>
        {myStock.map((r) => (
          <tr key={r.warehouse.id}>
            <td className={td}>{r.warehouse.code}</td>
            <td className={td}>{fmtQty(r.usable)}</td><td className={td}>{fmtQty(r.quarantine)}</td>
            <td className={td}>{fmtQty(r.rejected)}</td><td className={td}>{fmtQty(r.damaged)}</td>
          </tr>
        ))}
      </Table>

      <h3 className="mb-2 mt-6 text-sm font-semibold text-slate-700">Change history</h3>
      <AuditTrail entries={hist.data ?? []} />

      {editing && <EditMaterial mat={mat} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); reload(); }} />}
      <AddBarcode open={addingBc} materialId={mat.id} onClose={() => setAddingBc(false)} onSaved={() => { setAddingBc(false); reload(); }} />
    </>
  );
}

function EditMaterial({ mat, onClose, onSaved }: { mat: Material; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState({ name: mat.name, category: mat.category, uom: mat.uom, description: mat.description ?? "", is_active: mat.is_active, is_critical: mat.is_critical });
  const [specs, setSpecs] = useState(JSON.stringify(mat.specifications, null, 2));
  const [reason, setReason] = useState("");
  const { busy, error, run, setError } = useAction();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    let specifications: Record<string, unknown>;
    try { specifications = JSON.parse(specs); } catch { setError("Specifications must be valid JSON"); return; }
    const ok = await run(() => api(`/materials/${mat.id}`, { method: "PATCH", body: { ...f, description: f.description || null, specifications, version: mat.version, reason } }));
    if (ok) onSaved();
  };

  return (
    <Modal open onClose={onClose} title={`Edit ${mat.code}`}>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Category"><Input value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })} /></Field>
          <Field label="UoM"><Input value={f.uom} onChange={(e) => setF({ ...f, uom: e.target.value })} /></Field>
        </div>
        <Field label="Description"><Input value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} /></Field>
        <Field label="Specifications (JSON)"><textarea className="w-full rounded-md border border-slate-300 p-2 font-mono text-xs" rows={5} value={specs} onChange={(e) => setSpecs(e.target.value)} /></Field>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.is_active} onChange={(e) => setF({ ...f, is_active: e.target.checked })} /> Active</label>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.is_critical} onChange={(e) => setF({ ...f, is_critical: e.target.checked })} /> Critical material (supplier recommendations put quality compliance first)</label>
        <Field label="Reason for change *"><Input value={reason} onChange={(e) => setReason(e.target.value)} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

function AddBarcode({ open, materialId, onClose, onSaved }: { open: boolean; materialId: number; onClose: () => void; onSaved: () => void }) {
  const [barcode, setBarcode] = useState("");
  const [symbology, setSymbology] = useState("CODE128");
  const [primary, setPrimary] = useState(false);
  const { busy, error, run } = useAction();
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = await run(() => api(`/materials/${materialId}/barcodes`, { body: { barcode: barcode || null, symbology, is_primary: primary } }));
    if (ok) { setBarcode(""); onSaved(); }
  };
  return (
    <Modal open={open} onClose={onClose} title="Add barcode">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Existing barcode" hint="Scan or type an existing label. Leave blank to generate a new system barcode."><Input value={barcode} onChange={(e) => setBarcode(e.target.value)} autoFocus /></Field>
        <Field label="Symbology"><Input value={symbology} onChange={(e) => setSymbology(e.target.value)} /></Field>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={primary} onChange={(e) => setPrimary(e.target.checked)} /> Make primary</label>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy}>{barcode ? "Map barcode" : "Generate barcode"}</Button></div>
      </form>
    </Modal>
  );
}
