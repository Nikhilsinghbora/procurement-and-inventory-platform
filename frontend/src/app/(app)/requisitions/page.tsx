"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { MaterialPicker } from "@/components/MaterialPicker";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Button, Field, Input, Modal, PageHeader, Pager, Select, Table, td, useAction } from "@/components/ui";
import { api, AvailabilityRow, Material, Page, Requisition, Warehouse } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtQty, useApi } from "@/lib/hooks";

const LIMIT = 50;

export default function RequisitionsPage() {
  const { can } = useAuth();
  const all = can("requisitions.read_all");
  const tabs = [
    ...(can("requisitions.create") ? [["mine", "My requisitions"]] : []),
    ...(all ? [["open", "Open"], ["to_issue", "Ready to issue"], ["pending", "Pending approval"], ["all", "All"]] : []),
  ] as [string, string][];
  const [tab, setTab] = useState(tabs[0]?.[0] ?? "mine");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const params: Record<string, unknown> = { q, limit: LIMIT, offset };
  if (tab === "mine") params.scope = "mine";
  if (tab === "to_issue") params.to_issue = true;
  if (tab === "pending") params.status = "PENDING_APPROVAL";
  if (tab === "open") params.status = ["APPROVED", "PARTIALLY_ISSUED"];
  const list = useApi<Page<Requisition>>("/requisitions", params);
  const data = list.data;

  return (
    <>
      <PageHeader
        title="Material requisitions"
        subtitle="Request material from stores. Available stock is reserved straight away; any shortage goes to procurement."
        actions={can("requisitions.create") && <Button onClick={() => setCreating(true)}>New requisition</Button>}
      />
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-slate-200">
        <div className="flex gap-1">
          {tabs.map(([k, label]) => (
            <button key={k} onClick={() => { setTab(k); setOffset(0); }} className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === k ? "border-indigo-600 font-medium text-indigo-700" : "border-transparent text-slate-500"}`}>{label}</button>
          ))}
        </div>
        <Input placeholder="Search number / material…" value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} className="mb-2 max-w-xs" />
      </div>
      <Alert>{list.error}</Alert>
      <Table head={["Number", "Material", "Store", "Requested", "Reserved", "Issued", "Short", "Needed by", "Priority", "Status", ""]} empty={data?.items.length === 0}>
        {data?.items.map((r) => (
          <tr key={r.id}>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/requisitions/${r.id}`}>{r.number}</Link></td>
            <td className={td}><span className="font-mono text-xs text-slate-500">{r.material.code}</span> {r.material.name}</td>
            <td className={td}>{r.warehouse.code}</td>
            <td className={td}>{fmtQty(r.quantity_requested)} {r.material.uom}</td>
            <td className={td}>{fmtQty(r.quantity_reserved)}</td>
            <td className={td}>{fmtQty(r.quantity_issued)}</td>
            <td className={`${td} ${Number(r.quantity_short) > 0 ? "font-medium text-red-700" : ""}`}>{fmtQty(r.quantity_short)}</td>
            <td className={td}>{r.required_by}</td>
            <td className={td}><StatusBadge s={r.priority} /></td>
            <td className={td}><StatusBadge s={r.status} /></td>
            <td className={td}>{r.can_issue_now && can("requisitions.issue") && <Link href={`/requisitions/${r.id}#issue`} className="text-xs text-indigo-600">issue</Link>}</td>
          </tr>
        ))}
      </Table>
      {data && <Pager total={data.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
      {creating && <NewRequisition onClose={() => setCreating(false)} />}
    </>
  );
}

function NewRequisition({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const whs = useApi<Warehouse[]>("/warehouses");
  const [material, setMaterial] = useState<Material | null>(null);
  const avail = useApi<AvailabilityRow[]>(material ? `/materials/${material.id}/availability` : null);
  const tomorrow = new Date(Date.now() + 86400000).toISOString().slice(0, 10);
  const [f, setF] = useState({ warehouse_id: "", quantity: "", required_by: tomorrow, priority: "NORMAL", fulfilment_preference: "PARTIAL_ALLOWED", specification: "", remarks: "" });
  const { busy, error, run } = useAction();
  const here = avail.data?.find((a) => String(a.warehouse.id) === f.warehouse_id);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!material) return;
    const r = await run(() => api<Requisition>("/requisitions", { body: { ...f, warehouse_id: Number(f.warehouse_id), material_id: material.id, specification: f.specification || null, remarks: f.remarks || null } }));
    if (r) router.push(`/requisitions/${r.id}`);
  };

  return (
    <Modal open onClose={onClose} title="New material requisition">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Material"><MaterialPicker value={material} onChange={setMaterial} /></Field>
        <Field label="Issue from store">
          <Select value={f.warehouse_id} onChange={(e) => setF({ ...f, warehouse_id: e.target.value })} required>
            <option value="">Select…</option>
            {whs.data?.map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name} ({w.facility.code})</option>)}
          </Select>
        </Field>
        {material && f.warehouse_id && (
          <Alert kind="info">
            Available now in this store: <b>{fmtQty(here?.available ?? 0)} {material.uom}</b>
            {here && Number(here.reserved) > 0 && <> (on hand {fmtQty(here.on_hand)}, {fmtQty(here.reserved)} reserved for other requests)</>}
          </Alert>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label={`Quantity${material ? ` (${material.uom})` : ""}`}><Input type="number" step="any" min="0" value={f.quantity} onChange={(e) => setF({ ...f, quantity: e.target.value })} required /></Field>
          <Field label="Required by"><Input type="date" min={new Date().toISOString().slice(0, 10)} value={f.required_by} onChange={(e) => setF({ ...f, required_by: e.target.value })} required /></Field>
          <Field label="Priority">
            <Select value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })}>{["LOW", "NORMAL", "HIGH", "URGENT"].map((p) => <option key={p}>{p}</option>)}</Select>
          </Field>
          <Field label="If not all available">
            <Select value={f.fulfilment_preference} onChange={(e) => setF({ ...f, fulfilment_preference: e.target.value })}>
              <option value="PARTIAL_ALLOWED">Issue what is available</option>
              <option value="WAIT_FOR_FULL">Wait for the full quantity</option>
            </Select>
          </Field>
        </div>
        <Field label="Specification (if different from material master)"><Input value={f.specification} onChange={(e) => setF({ ...f, specification: e.target.value })} /></Field>
        <Field label="Remarks"><Input value={f.remarks} onChange={(e) => setF({ ...f, remarks: e.target.value })} /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy || !material}>Submit</Button></div>
      </form>
    </Modal>
  );
}
