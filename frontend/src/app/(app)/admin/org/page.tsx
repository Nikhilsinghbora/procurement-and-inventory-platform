"use client";

import { useState } from "react";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, Select, useAction } from "@/components/ui";
import { api, Facility, Warehouse } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApi } from "@/lib/hooks";

export default function OrgPage() {
  const { can } = useAuth();
  const facilities = useApi<Facility[]>("/facilities");
  const warehouses = useApi<Warehouse[]>("/warehouses", { include_inactive: true });
  const [modal, setModal] = useState<"facility" | "warehouse" | null>(null);
  const toggle = useAction();
  const manage = can("org.manage");

  const toggleWh = async (w: Warehouse) => {
    if (await toggle.run(() => api(`/warehouses/${w.id}`, { method: "PATCH", body: { is_active: !w.is_active } }))) warehouses.reload();
  };

  return (
    <>
      <PageHeader
        title="Facilities & warehouses"
        actions={manage && (<><Button variant="secondary" onClick={() => setModal("facility")}>New facility</Button><Button onClick={() => setModal("warehouse")}>New warehouse</Button></>)}
      />
      <Alert>{facilities.error || warehouses.error || toggle.error}</Alert>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {(facilities.data ?? []).map((f) => (
          <Card key={f.id}>
            <div className="flex items-baseline justify-between">
              <h3 className="font-semibold">{f.name}</h3>
              <span className="font-mono text-xs text-slate-500">{f.code}</span>
            </div>
            {f.address && <p className="text-xs text-slate-500">{f.address}</p>}
            <ul className="mt-3 divide-y divide-slate-100 text-sm">
              {(warehouses.data ?? []).filter((w) => w.facility_id === f.id).map((w) => (
                <li key={w.id} className="flex items-center justify-between py-1.5">
                  <span><span className="font-mono text-xs">{w.code}</span> {w.name}</span>
                  <span className="flex items-center gap-2">
                    {w.is_active ? <Badge tone="green">active</Badge> : <Badge>inactive</Badge>}
                    {manage && <button className="text-xs text-slate-500 hover:text-indigo-600" onClick={() => toggleWh(w)}>{w.is_active ? "deactivate" : "activate"}</button>}
                  </span>
                </li>
              ))}
            </ul>
          </Card>
        ))}
        {facilities.data?.length === 0 && <p className="text-sm text-slate-400">No facilities yet.</p>}
      </div>
      {modal && <CreateModal kind={modal} facilities={facilities.data ?? []} onClose={() => setModal(null)} onDone={() => { setModal(null); facilities.reload(); warehouses.reload(); }} />}
    </>
  );
}

function CreateModal({ kind, facilities, onClose, onDone }: { kind: "facility" | "warehouse"; facilities: Facility[]; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ code: "", name: "", address: "", facility_id: "" });
  const { busy, error, run } = useAction();
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = kind === "facility"
      ? await run(() => api("/facilities", { body: { code: f.code, name: f.name, address: f.address || null } }))
      : await run(() => api("/warehouses", { body: { code: f.code, name: f.name, facility_id: Number(f.facility_id) } }));
    if (ok) onDone();
  };
  return (
    <Modal open onClose={onClose} title={kind === "facility" ? "New facility" : "New warehouse"}>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Code *"><Input value={f.code} onChange={(e) => setF({ ...f, code: e.target.value })} required /></Field>
        <Field label="Name *"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required /></Field>
        {kind === "facility" ? (
          <Field label="Address"><Input value={f.address} onChange={(e) => setF({ ...f, address: e.target.value })} /></Field>
        ) : (
          <Field label="Facility *"><Select value={f.facility_id} onChange={(e) => setF({ ...f, facility_id: e.target.value })} required><option value="" />{facilities.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</Select></Field>
        )}
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy}>Create</Button></div>
      </form>
    </Modal>
  );
}
