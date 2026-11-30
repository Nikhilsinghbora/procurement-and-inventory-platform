"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { AuditTrail } from "@/components/AuditTrail";
import { MaterialPicker } from "@/components/MaterialPicker";
import { StatusBadge } from "@/components/StatusBadge";
import { SupplierPerformance } from "@/components/SupplierPerformance";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, Select, Table, td, useAction } from "@/components/ui";
import { api, AuditEntry, Communication, Material, Page, Supplier, SupplierContact } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";
import { CommList } from "@/components/CommList";

type Hist = { rfq_id: number; number: string; status: string; quantity: string; material_code: string; channel: string; response_status: string; sent_at: string | null };

export default function SupplierPage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useAuth();
  const sup = useApi<Supplier>(`/suppliers/${id}`);
  const hist = useApi<Hist[]>(`/suppliers/${id}/rfq-history`);
  const comms = useApi<Communication[]>(`/suppliers/${id}/communications`);
  const audit = useApi<Page<AuditEntry>>(can("audit.read") ? "/audit-logs" : null, { entity_type: "supplier", entity_id: id, limit: 100 });
  const [modal, setModal] = useState<null | "edit" | "contact" | "material" | { verify: SupplierContact } | { contact: SupplierContact }>(null);
  const act = useAction();
  const s = sup.data;
  const reload = () => { sup.reload(); audit.reload(); };
  if (!s) return <Alert>{sup.error}</Alert>;
  const write = can("suppliers.write");

  const removeMaterial = async (mid: number) => {
    const reason = prompt("Reason for removing this material?");
    if (reason) await act.run(async () => { await api(`/suppliers/${id}/materials/${mid}/remove`, { body: { reason } }); reload(); });
  };

  return (
    <>
      <PageHeader title={s.legal_name} subtitle={`${s.code}${s.gstin ? ` · GSTIN ${s.gstin}` : ""} · version ${s.version}`} actions={write && <Button variant="secondary" onClick={() => setModal("edit")}>Edit</Button>} />
      <Alert>{act.error}</Alert>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Card>
            <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm md:grid-cols-3">
              <Info k="Status" v={<StatusBadge s={s.status} />} />
              <Info k="Trade name" v={s.trade_name} /><Info k="PAN" v={s.pan} />
              <Info k="Payment terms" v={s.payment_terms} /><Info k="Currency" v={s.currency} />
              <Info k="Location" v={[s.city, s.state, s.country].filter(Boolean).join(", ")} />
              <Info k="Portal" v={s.portal_url} /><Info k="Address" v={s.address} />
              {s.status_reason && <Info k="Status reason" v={s.status_reason} />}
            </div>
          </Card>
          <SupplierPerformance sid={s.id} />
          <Card>
            <div className="mb-2 flex items-center justify-between"><span className="text-sm font-medium">Contacts</span>{write && <Button variant="secondary" onClick={() => setModal("contact")}>Add contact</Button>}</div>
            <Table head={["Name", "Email", "Phone / WhatsApp", "Preferred", "Verification", ""]} empty={s.contacts.length === 0}>
              {s.contacts.map((c) => (
                <tr key={c.id} className={c.is_active ? "" : "opacity-50"}>
                  <td className={td}>{c.name}{c.is_primary && <Badge tone="indigo">primary</Badge>}<div className="text-xs text-slate-400">{c.designation}</div></td>
                  <td className={td}>{c.email ?? "—"}</td>
                  <td className={td}>{c.phone ?? "—"}<div className="text-xs text-slate-500">{c.whatsapp && `WA ${c.whatsapp}`}</div></td>
                  <td className={td}>{c.preferred_channel}</td>
                  <td className={td}><StatusBadge s={c.verification_status} />{c.verification_method && <div className="text-xs text-slate-400">{c.verification_method}</div>}</td>
                  <td className={`${td} space-x-2 whitespace-nowrap text-xs`}>
                    {write && <button className="text-indigo-600" onClick={() => setModal({ contact: c })}>edit</button>}
                    {can("suppliers.verify_contacts") && c.verification_status !== "VERIFIED" && <button className="text-indigo-600" onClick={() => setModal({ verify: c })}>verify</button>}
                  </td>
                </tr>
              ))}
            </Table>
            <p className="mt-2 text-xs text-slate-500">Replies are only attributed to this supplier automatically when they come from a verified contact. Changing an email or number resets verification.</p>
          </Card>
          <Card>
            <div className="mb-2 flex items-center justify-between"><span className="text-sm font-medium">Materials supplied</span>{write && <Button variant="secondary" onClick={() => setModal("material")}>Add material</Button>}</div>
            <Table head={["Material", "Supplier part no.", "Lead time", "MOQ", ""]} empty={s.materials.length === 0}>
              {s.materials.map((m) => (
                <tr key={m.id}>
                  <td className={td}><span className="font-mono text-xs text-slate-500">{m.material.code}</span> {m.material.name}</td>
                  <td className={td}>{m.supplier_part_no ?? "—"}</td>
                  <td className={td}>{m.lead_time_days !== null ? `${m.lead_time_days} days` : "—"}</td>
                  <td className={td}>{m.min_order_qty ? `${fmtQty(m.min_order_qty)} ${m.material.uom}` : "—"}</td>
                  <td className={td}>{write && <button className="text-xs text-red-600" onClick={() => removeMaterial(m.id)}>remove</button>}</td>
                </tr>
              ))}
            </Table>
          </Card>
          <Card>
            <div className="mb-2 text-sm font-medium">RFQ history</div>
            <Table head={["RFQ", "Material", "Qty", "Channel", "Sent", "Response"]} empty={hist.data?.length === 0}>
              {hist.data?.map((h) => (
                <tr key={h.rfq_id}>
                  <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/rfqs/${h.rfq_id}`}>{h.number}</Link></td>
                  <td className={td}>{h.material_code}</td><td className={td}>{fmtQty(h.quantity)}</td><td className={td}>{h.channel}</td>
                  <td className={td}>{fmtDate(h.sent_at)}</td><td className={td}><StatusBadge s={h.response_status} /></td>
                </tr>
              ))}
            </Table>
            <p className="mt-2 text-xs text-slate-400">Answers to these RFQs feed the responsiveness score in the performance rating.</p>
          </Card>
          <div><div className="mb-2 text-sm font-medium">Communications</div><CommList items={comms.data ?? []} /></div>
        </div>
        <div>{audit.data && <><div className="mb-2 text-sm font-medium">Change history</div><AuditTrail entries={audit.data.items} /></>}</div>
      </div>
      {modal === "edit" && <EditSupplier s={s} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
      {(modal === "contact" || (modal && typeof modal === "object" && "contact" in modal)) && (
        <ContactModal sid={s.id} contact={modal !== "contact" && typeof modal === "object" && "contact" in modal ? modal.contact : null} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />
      )}
      {modal && typeof modal === "object" && "verify" in modal && <VerifyModal sid={s.id} c={modal.verify} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
      {modal === "material" && <MaterialModal sid={s.id} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
    </>
  );
}

function Info({ k, v }: { k: string; v: React.ReactNode }) {
  return <div><span className="text-xs text-slate-500">{k}</span><div>{v || "—"}</div></div>;
}

function EditSupplier({ s, onClose, onDone }: { s: Supplier; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ legal_name: s.legal_name, trade_name: s.trade_name ?? "", gstin: s.gstin ?? "", pan: s.pan ?? "", payment_terms: s.payment_terms ?? "", city: s.city ?? "", state: s.state ?? "", address: s.address ?? "", portal_url: s.portal_url ?? "", status: s.status, reason: "" });
  const { busy, error, run } = useAction();
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setF({ ...f, [k]: e.target.value });
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const body: Record<string, unknown> = { version: s.version, reason: f.reason };
    for (const [k, v] of Object.entries(f)) if (k !== "reason" && v !== ((s as Record<string, unknown>)[k] ?? "")) body[k] = v;
    if (await run(() => api(`/suppliers/${s.id}`, { method: "PATCH", body }))) onDone();
  };
  return (
    <Modal open onClose={onClose} title={`Edit ${s.code}`}>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Legal name"><Input value={f.legal_name} onChange={set("legal_name")} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Trade name"><Input value={f.trade_name} onChange={set("trade_name")} /></Field>
          <Field label="GSTIN"><Input value={f.gstin} onChange={set("gstin")} /></Field>
          <Field label="PAN"><Input value={f.pan} onChange={set("pan")} /></Field>
          <Field label="Payment terms"><Input value={f.payment_terms} onChange={set("payment_terms")} /></Field>
          <Field label="City"><Input value={f.city} onChange={set("city")} /></Field>
          <Field label="State"><Input value={f.state} onChange={set("state")} /></Field>
        </div>
        <Field label="Address"><Input value={f.address} onChange={set("address")} /></Field>
        <Field label="Portal URL"><Input value={f.portal_url} onChange={set("portal_url")} /></Field>
        <Field label="Status"><Select value={f.status} onChange={set("status")}>{["ACTIVE", "INACTIVE", "BLOCKED"].map((x) => <option key={x}>{x}</option>)}</Select></Field>
        <Field label="Reason for change"><Input value={f.reason} onChange={set("reason")} required /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

function ContactModal({ sid, contact, onClose, onDone }: { sid: number; contact: SupplierContact | null; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ name: contact?.name ?? "", designation: contact?.designation ?? "", email: contact?.email ?? "", phone: contact?.phone ?? "", whatsapp: contact?.whatsapp ?? "", preferred_channel: contact?.preferred_channel ?? "EMAIL", is_primary: contact?.is_primary ?? false, is_active: contact?.is_active ?? true, reason: "" });
  const { busy, error, run } = useAction();
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setF({ ...f, [k]: e.target.value });
  const identityChanged = contact && (["email", "phone", "whatsapp"] as const).some((k) => (f[k] || null) !== contact[k]);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const { reason, ...rest } = f;
    const body = Object.fromEntries(Object.entries(rest).map(([k, v]) => [k, v === "" ? null : v]));
    const ok = contact
      ? await run(() => api(`/suppliers/${sid}/contacts/${contact.id}`, { method: "PATCH", body: { ...body, reason: reason || null } }))
      : await run(() => api(`/suppliers/${sid}/contacts`, { body }));
    if (ok) onDone();
  };
  return (
    <Modal open onClose={onClose} title={contact ? `Edit ${contact.name}` : "Add contact"}>
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Name"><Input value={f.name} onChange={set("name")} required /></Field>
          <Field label="Designation"><Input value={f.designation} onChange={set("designation")} /></Field>
          <Field label="Email"><Input type="email" value={f.email} onChange={set("email")} /></Field>
          <Field label="Phone"><Input value={f.phone} onChange={set("phone")} placeholder="+91 98765 43210" /></Field>
          <Field label="WhatsApp"><Input value={f.whatsapp} onChange={set("whatsapp")} /></Field>
          <Field label="Preferred channel"><Select value={f.preferred_channel} onChange={set("preferred_channel")}>{["EMAIL", "WHATSAPP", "PHONE", "PORTAL"].map((x) => <option key={x}>{x}</option>)}</Select></Field>
        </div>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.is_primary} onChange={(e) => setF({ ...f, is_primary: e.target.checked })} /> Primary contact</label>
        {contact && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.is_active} onChange={(e) => setF({ ...f, is_active: e.target.checked })} /> Active</label>}
        {identityChanged && <Alert kind="info">Changing email/phone/WhatsApp resets verification. Another person must re-verify.</Alert>}
        {contact && <Field label="Reason (required when contact details change)"><Input value={f.reason} onChange={set("reason")} required={!!identityChanged} /></Field>}
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy}>Save</Button></div>
      </form>
    </Modal>
  );
}

function VerifyModal({ sid, c, onClose, onDone }: { sid: number; c: SupplierContact; onClose: () => void; onDone: () => void }) {
  const [method, setMethod] = useState("");
  const { busy, error, run } = useAction();
  const go = (approve: boolean) => run(() => api(`/suppliers/${sid}/contacts/${c.id}/verify`, { body: { method, approve } })).then((ok) => ok && onDone());
  return (
    <Modal open onClose={onClose} title={`Verify ${c.name}`}>
      <div className="space-y-3">
        <Alert>{error}</Alert>
        <div className="text-sm text-slate-600">{c.email} {c.phone} {c.whatsapp && `· WA ${c.whatsapp}`}</div>
        <Field label="How was this contact verified?" hint="e.g. called back on the number from the signed agreement, confirmed by known account manager">
          <Input value={method} onChange={(e) => setMethod(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2">
          <Button variant="danger" disabled={busy || !method} onClick={() => go(false)}>Reject</Button>
          <Button disabled={busy || !method} onClick={() => go(true)}>Mark verified</Button>
        </div>
      </div>
    </Modal>
  );
}

function MaterialModal({ sid, onClose, onDone }: { sid: number; onClose: () => void; onDone: () => void }) {
  const [m, setM] = useState<Material | null>(null);
  const [f, setF] = useState({ supplier_part_no: "", lead_time_days: "", min_order_qty: "" });
  const { busy, error, run } = useAction();
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!m) return;
    const ok = await run(() => api(`/suppliers/${sid}/materials`, { body: { material_id: m.id, supplier_part_no: f.supplier_part_no || null, lead_time_days: f.lead_time_days ? Number(f.lead_time_days) : null, min_order_qty: f.min_order_qty || null } }));
    if (ok) onDone();
  };
  return (
    <Modal open onClose={onClose} title="Add supplied material">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <Field label="Material"><MaterialPicker value={m} onChange={setM} /></Field>
        <div className="grid grid-cols-3 gap-3">
          <Field label="Supplier part no."><Input value={f.supplier_part_no} onChange={(e) => setF({ ...f, supplier_part_no: e.target.value })} /></Field>
          <Field label="Lead time (days)"><Input type="number" min="0" value={f.lead_time_days} onChange={(e) => setF({ ...f, lead_time_days: e.target.value })} /></Field>
          <Field label="MOQ"><Input type="number" step="any" min="0" value={f.min_order_qty} onChange={(e) => setF({ ...f, min_order_qty: e.target.value })} /></Field>
        </div>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy || !m}>Add</Button></div>
      </form>
    </Modal>
  );
}
