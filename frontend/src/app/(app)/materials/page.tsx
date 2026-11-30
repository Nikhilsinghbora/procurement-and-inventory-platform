"use client";

import Link from "next/link";
import { useState } from "react";
import { ImportDialog } from "@/components/ImportDialog";
import { Alert, Badge, Button, Field, Input, Modal, PageHeader, Pager, Select, Table, td, useAction } from "@/components/ui";
import { api, Material, Page } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApi } from "@/lib/hooks";

const LIMIT = 50;

export default function MaterialsPage() {
  const { can } = useAuth();
  const [q, setQ] = useState("");
  const [category, setCategory] = useState("");
  const [inactive, setInactive] = useState(false);
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const list = useApi<Page<Material>>("/materials", { q, category, include_inactive: inactive, limit: LIMIT, offset });
  const cats = useApi<string[]>("/materials/categories");

  return (
    <>
      <PageHeader
        title="Material master"
        subtitle="Raw materials and components across all facilities"
        actions={
          <>
            {can("materials.import") && <Button variant="secondary" onClick={() => setImporting(true)}>Import CSV/Excel</Button>}
            {can("materials.write") && <Button onClick={() => setCreating(true)}>New material</Button>}
          </>
        }
      />
      <div className="mb-4 flex flex-wrap gap-3">
        <Input placeholder="Search code or name…" value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} className="max-w-xs" />
        <Select value={category} onChange={(e) => { setCategory(e.target.value); setOffset(0); }} className="max-w-xs">
          <option value="">All categories</option>
          {(cats.data ?? []).map((c) => <option key={c}>{c}</option>)}
        </Select>
        <label className="flex items-center gap-2 text-sm text-slate-600">
          <input type="checkbox" checked={inactive} onChange={(e) => setInactive(e.target.checked)} /> Include inactive
        </label>
      </div>
      <Alert>{list.error}</Alert>
      <Table head={["Code", "Name", "Category", "UoM", "Primary barcode", "Status"]} empty={list.data?.items.length === 0}>
        {list.data?.items.map((m) => (
          <tr key={m.id} className="hover:bg-slate-50">
            <td className={td}><Link href={`/materials/${m.id}`} className="font-mono text-indigo-700 hover:underline">{m.code}</Link></td>
            <td className={td}>{m.name}</td>
            <td className={td}>{m.category}</td>
            <td className={td}>{m.uom}</td>
            <td className={`${td} font-mono text-xs`}>{m.barcodes.find((b) => b.is_primary && b.is_active)?.barcode ?? "—"}</td>
            <td className={td}>{m.is_active ? <Badge tone="green">Active</Badge> : <Badge>Inactive</Badge>}</td>
          </tr>
        ))}
      </Table>
      {list.data && <Pager total={list.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />}

      <CreateMaterial open={creating} onClose={() => setCreating(false)} onCreated={() => { setCreating(false); list.reload(); cats.reload(); }} />
      <ImportDialog
        open={importing}
        onClose={() => setImporting(false)}
        onDone={() => { list.reload(); cats.reload(); }}
        endpoint="/imports/materials"
        title="Import materials"
        help={<>Columns: <code>code, name, category, uom</code> (required), <code>description, barcode</code>, and any <code>spec_&lt;name&gt;</code> columns. Existing codes are skipped, never overwritten. If any row is invalid, nothing is imported.</>}
      />
    </>
  );
}

function CreateMaterial({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: () => void }) {
  const [f, setF] = useState({ code: "", name: "", category: "", uom: "KG", description: "", barcode: "", generate_barcode: true });
  const [specs, setSpecs] = useState<{ k: string; v: string }[]>([{ k: "", v: "" }]);
  const { busy, error, run } = useAction();
  const set = (k: string, v: unknown) => setF((p) => ({ ...p, [k]: v }));

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const specifications = Object.fromEntries(specs.filter((s) => s.k.trim()).map((s) => [s.k.trim(), s.v]));
    const ok = await run(() => api("/materials", { body: { ...f, barcode: f.barcode || null, generate_barcode: !f.barcode && f.generate_barcode, description: f.description || null, specifications } }));
    if (ok) onCreated();
  };

  return (
    <Modal open={open} onClose={onClose} title="New material">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Code *"><Input value={f.code} onChange={(e) => set("code", e.target.value)} required /></Field>
          <Field label="Unit of measure *"><Input value={f.uom} onChange={(e) => set("uom", e.target.value)} required /></Field>
        </div>
        <Field label="Name *"><Input value={f.name} onChange={(e) => set("name", e.target.value)} required /></Field>
        <Field label="Category *"><Input value={f.category} onChange={(e) => set("category", e.target.value)} required /></Field>
        <Field label="Description"><Input value={f.description} onChange={(e) => set("description", e.target.value)} /></Field>
        <Field label="Specifications">
          <div className="space-y-2">
            {specs.map((s, i) => (
              <div key={i} className="flex gap-2">
                <Input placeholder="e.g. grade" value={s.k} onChange={(e) => setSpecs(specs.map((x, j) => (j === i ? { ...x, k: e.target.value } : x)))} />
                <Input placeholder="e.g. SS304" value={s.v} onChange={(e) => setSpecs(specs.map((x, j) => (j === i ? { ...x, v: e.target.value } : x)))} />
              </div>
            ))}
            <button type="button" className="text-xs text-indigo-600" onClick={() => setSpecs([...specs, { k: "", v: "" }])}>+ add specification</button>
          </div>
        </Field>
        <Field label="Existing barcode" hint="Leave blank to generate a system barcode">
          <Input value={f.barcode} onChange={(e) => set("barcode", e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={busy}>Create</Button>
        </div>
      </form>
    </Modal>
  );
}
