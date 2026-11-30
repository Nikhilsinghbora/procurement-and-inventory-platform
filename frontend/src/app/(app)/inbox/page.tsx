"use client";

import { useState } from "react";
import { CommList } from "@/components/CommList";
import { Alert, Button, Field, Input, Modal, PageHeader, Select, useAction } from "@/components/ui";
import { api, Communication, Page, Rfq, Supplier } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApi } from "@/lib/hooks";

export default function InboxPage() {
  const { can } = useAuth();
  const [tab, setTab] = useState<"verify" | "unlinked" | "all">("verify");
  const params = tab === "verify" ? { needs_verification: true } : tab === "unlinked" ? { unlinked: true } : {};
  const list = useApi<Page<Communication>>("/communications", { ...params, limit: 100 });
  const [routing, setRouting] = useState<Communication | null>(null);
  const [linking, setLinking] = useState<Communication | null>(null);

  return (
    <>
      <PageHeader title="Supplier inbox" subtitle="Replies from unknown or unverified senders wait here until a person confirms who sent them. A company name in the message is not proof of identity." />
      <div className="mb-4 flex gap-1 border-b border-slate-200">
        {([["verify", "Needs verification"], ["unlinked", "Not linked to an RFQ"], ["all", "All messages"]] as const).map(([k, l]) => (
          <button key={k} onClick={() => setTab(k)} className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === k ? "border-indigo-600 font-medium text-indigo-700" : "border-transparent text-slate-500"}`}>{l}{k === "verify" && list.data && tab === "verify" ? ` (${list.data.total})` : ""}</button>
        ))}
      </div>
      <Alert>{list.error}</Alert>
      <CommList
        items={list.data?.items ?? []}
        actions={(c) => (
          <div className="flex gap-3 text-xs">
            {["UNKNOWN", "UNVERIFIED_CONTACT"].includes(c.identity_status) && can("suppliers.verify_contacts") && <button className="text-indigo-600" onClick={() => setRouting(c)}>verify sender…</button>}
            {c.direction === "INBOUND" && !c.rfq_id && c.supplier && can("rfq.manage") && <button className="text-indigo-600" onClick={() => setLinking(c)}>link to RFQ…</button>}
          </div>
        )}
      />
      {routing && <VerifyModal c={routing} onClose={() => setRouting(null)} onDone={() => { setRouting(null); list.reload(); }} />}
      {linking && <LinkModal c={linking} onClose={() => setLinking(null)} onDone={() => { setLinking(null); list.reload(); }} />}
    </>
  );
}

function VerifyModal({ c, onClose, onDone }: { c: Communication; onClose: () => void; onDone: () => void }) {
  const candidate = (c.extra?.candidate_supplier_id as number | undefined) ?? "";
  const [supplierId, setSupplierId] = useState<number | "">(candidate);
  const [q, setQ] = useState("");
  const sups = useApi<Page<Supplier>>("/suppliers", { q, limit: 20 });
  const sup = useApi<Supplier>(supplierId ? `/suppliers/${supplierId}` : null);
  const rfqs = useApi<Page<Rfq>>("/rfqs", { status: "SENT", limit: 100 });
  const [contactId, setContactId] = useState(String(c.extra?.candidate_contact_id ?? ""));
  const [rfqId, setRfqId] = useState(c.rfq_id ? String(c.rfq_id) : "");
  const [note, setNote] = useState("");
  const { busy, error, run } = useAction();
  const go = (approve: boolean) => run(() => api(`/communications/${c.id}/verify`, { body: {
    approve, note, supplier_id: approve ? supplierId || null : null, contact_id: approve && contactId ? Number(contactId) : null, rfq_id: approve && rfqId ? Number(rfqId) : null,
  } })).then((ok) => ok && onDone());
  const supplierRfqs = rfqs.data?.items.filter((r) => r.recipients.some((x) => x.supplier.id === supplierId)) ?? [];
  return (
    <Modal open onClose={onClose} title={`Verify sender ${c.sender ?? ""}`}>
      <div className="space-y-3">
        <Alert>{error}</Alert>
        <pre className="max-h-32 overflow-y-auto whitespace-pre-wrap rounded bg-slate-50 p-2 font-sans text-sm">{c.body}</pre>
        <Field label="Supplier">
          <Input placeholder="Search suppliers…" value={q} onChange={(e) => setQ(e.target.value)} className="mb-1" />
          <Select value={supplierId} onChange={(e) => { setSupplierId(Number(e.target.value)); setContactId(""); }}>
            <option value="">Select…</option>
            {sups.data?.items.map((s) => <option key={s.id} value={s.id}>{s.legal_name} ({s.code})</option>)}
          </Select>
        </Field>
        {sup.data && (
          <div className="grid grid-cols-2 gap-3">
            <Field label="Contact (optional)">
              <Select value={contactId} onChange={(e) => setContactId(e.target.value)}>
                <option value="">—</option>
                {sup.data.contacts.map((x) => <option key={x.id} value={x.id}>{x.name} ({x.verification_status.toLowerCase()})</option>)}
              </Select>
            </Field>
            <Field label="RFQ">
              <Select value={rfqId} onChange={(e) => setRfqId(e.target.value)}>
                <option value="">Auto / none</option>
                {supplierRfqs.map((r) => <option key={r.id} value={r.id}>{r.number} — {r.material.code}</option>)}
              </Select>
            </Field>
          </div>
        )}
        <Field label="How did you confirm the sender?" hint="e.g. phoned the verified contact who confirmed the new number"><Input value={note} onChange={(e) => setNote(e.target.value)} /></Field>
        <div className="flex justify-end gap-2">
          <Button variant="danger" disabled={busy || !note} onClick={() => go(false)}>Not from a supplier</Button>
          <Button disabled={busy || !note || !supplierId} onClick={() => go(true)}>Confirm supplier</Button>
        </div>
      </div>
    </Modal>
  );
}

function LinkModal({ c, onClose, onDone }: { c: Communication; onClose: () => void; onDone: () => void }) {
  const rfqs = useApi<Page<Rfq>>("/rfqs", { status: ["SENT", "CLOSED"], limit: 100 });
  const [rfqId, setRfqId] = useState("");
  const { busy, error, run } = useAction();
  const options = rfqs.data?.items.filter((r) => r.recipients.some((x) => x.supplier.id === c.supplier?.id)) ?? [];
  return (
    <Modal open onClose={onClose} title="Link message to RFQ">
      <div className="space-y-3">
        <Alert>{error}</Alert>
        <Select value={rfqId} onChange={(e) => setRfqId(e.target.value)}>
          <option value="">Select RFQ…</option>
          {options.map((r) => <option key={r.id} value={r.id}>{r.number} — {r.material.code} ({r.status.toLowerCase()})</option>)}
        </Select>
        <div className="flex justify-end"><Button disabled={busy || !rfqId} onClick={() => run(() => api(`/communications/${c.id}/link-rfq`, { body: { rfq_id: Number(rfqId) } })).then((ok) => ok && onDone())}>Link</Button></div>
      </div>
    </Modal>
  );
}
