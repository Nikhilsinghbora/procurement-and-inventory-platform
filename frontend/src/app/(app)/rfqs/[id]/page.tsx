"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { CommList } from "@/components/CommList";
import { ReasonModal } from "@/components/ReasonModal";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, Select, Table, td, useAction } from "@/components/ui";
import { api, Communication, inr, Page, Quotation, Rfq, RfqRecipient, Supplier } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

export default function RfqPage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useAuth();
  const rfq = useApi<Rfq>(`/rfqs/${id}`);
  const comms = useApi<Communication[]>(`/rfqs/${id}/communications`);
  const quotes = useApi<Page<Quotation>>("/quotations", { rfq_id: id, limit: 100 });
  const router = useRouter();
  const act = useAction();
  const [modal, setModal] = useState<null | "cancel" | { preview: RfqRecipient } | { respond: RfqRecipient | null }>(null);
  const r = rfq.data;
  const reload = () => { rfq.reload(); comms.reload(); quotes.reload(); };
  if (!r) return <Alert>{rfq.error}</Alert>;
  const manage = can("rfq.manage");
  const call = (path: string, body: unknown = {}) => act.run(async () => { await api(path, { body }); reload(); });

  return (
    <>
      <PageHeader
        title={`${r.number} · ${r.material.name}`}
        subtitle={`${fmtQty(r.quantity)} ${r.material.uom} · quotes due ${fmtDate(r.response_due_at)}`}
        actions={manage && (
          <>
            {r.status === "DRAFT" && <Button onClick={() => call(`/rfqs/${id}/send`)} disabled={act.busy}>Send to {r.recipients.length} supplier(s)</Button>}
            {r.status === "SENT" && <Button variant="secondary" onClick={() => setModal({ respond: null })}>Record response</Button>}
            {r.status === "SENT" && <Button variant="secondary" onClick={() => { const n = prompt("Closing note (optional)") ; call(`/rfqs/${id}/close`, { note: n }); }}>Close RFQ</Button>}
            {["DRAFT", "SENT"].includes(r.status) && <Button variant="danger" onClick={() => setModal("cancel")}>Cancel</Button>}
          </>
        )}
      />
      <Alert>{act.error}</Alert>
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={r.status} />
        <Link className="text-indigo-700" href={`/procurement/requirements/${r.requirement_id}`}>Requirement v{r.requirement_version} →</Link>
        {r.revision_of_id && <Link className="text-indigo-700" href={`/rfqs/${r.revision_of_id}`}>Revision of earlier RFQ →</Link>}
        {r.sent_at && <span className="text-slate-500">Sent {fmtDate(r.sent_at)}</span>}
      </div>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Table head={["Supplier", "Contact", "Channel", "Sent", "Follow-up", "Response", ""]} empty={r.recipients.length === 0}>
            {r.recipients.map((x) => {
              const overdue = x.response_status === "AWAITING" && x.follow_up_due_at && new Date(x.follow_up_due_at) < new Date();
              return (
                <tr key={x.id}>
                  <td className={td}><Link className="text-indigo-700" href={`/suppliers/${x.supplier.id}`}>{x.supplier.legal_name}</Link></td>
                  <td className={td}>{x.contact?.name ?? "—"}{x.contact && x.contact.verification_status !== "VERIFIED" && <Badge tone="amber">unverified</Badge>}<div className="text-xs text-slate-400">{x.channel === "EMAIL" ? x.contact?.email : x.channel === "WHATSAPP" ? x.contact?.whatsapp : x.contact?.phone}</div></td>
                  <td className={td}>{x.channel}</td>
                  <td className={td}><StatusBadge s={x.send_status} />{x.send_error && <div className="text-xs text-red-600">{x.send_error}</div>}<div className="text-xs text-slate-400">{fmtDate(x.sent_at)}</div></td>
                  <td className={`${td} text-xs ${overdue ? "text-red-700" : "text-slate-500"}`}>{r.status === "SENT" && x.response_status === "AWAITING" ? <>{fmtDate(x.follow_up_due_at)}<div>{x.reminder_count} reminder(s)</div></> : "—"}</td>
                  <td className={td}><StatusBadge s={x.response_status} /><div className="text-xs text-slate-400">{fmtDate(x.responded_at)}</div></td>
                  <td className={`${td} space-y-1 whitespace-nowrap text-xs`}>
                    <button className="block text-indigo-600" onClick={() => setModal({ preview: x })}>message</button>
                    {manage && r.status === "SENT" && ["MANUAL", "FAILED"].includes(x.send_status) && <button className="block text-indigo-600" onClick={() => { const n = prompt(`Confirm the RFQ was sent to ${x.supplier.legal_name} via ${x.channel}. Note:`); if (n !== null) call(`/rfqs/${id}/recipients/${x.id}/mark-sent`, { note: n }); }}>mark sent</button>}
                    {manage && r.status === "SENT" && x.response_status === "AWAITING" && x.send_status === "SENT" && <button className="block text-indigo-600" onClick={() => call(`/rfqs/${id}/recipients/${x.id}/remind`)}>remind</button>}
                    {manage && r.status === "SENT" && <button className="block text-indigo-600" onClick={() => setModal({ respond: x })}>record reply</button>}
                  </td>
                </tr>
              );
            })}
          </Table>
          <QuotesCard rfq={r} comms={comms.data ?? []} quotes={quotes.data?.items ?? []} onOpen={(qid) => router.push(`/quotations/${qid}`)} />
          <div><div className="mb-2 text-sm font-medium">Communication timeline</div><CommList items={comms.data ?? []} /></div>
        </div>
        <div className="space-y-4">
          <Card className="space-y-2 text-sm">
            <div className="font-medium">Request</div>
            {r.specification && <div><div className="text-xs text-slate-500">Specification</div><pre className="whitespace-pre-wrap font-sans">{r.specification}</pre></div>}
            {r.delivery_location && <div><div className="text-xs text-slate-500">Delivery</div>{r.delivery_location}</div>}
            {r.required_by && <div><div className="text-xs text-slate-500">Required by</div>{r.required_by}</div>}
            {r.notes && <div><div className="text-xs text-slate-500">Notes</div>{r.notes}</div>}
          </Card>
          <Alert kind="info">Email RFQs go out automatically. WhatsApp, phone and portal have no integration yet: send the message yourself, then click “mark sent”. Replies arriving by email/WhatsApp are matched to verified contacts; anything else goes to the Supplier inbox for verification.</Alert>
        </div>
      </div>
      {modal === "cancel" && <ReasonModal title={`Cancel ${r.number}`} path={`/rfqs/${id}/cancel`} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
      {modal && typeof modal === "object" && "preview" in modal && <Preview rfqId={r.id} rc={modal.preview} onClose={() => setModal(null)} />}
      {modal && typeof modal === "object" && "respond" in modal && <RespondModal rfq={r} rc={modal.respond} onClose={() => setModal(null)} onDone={() => { setModal(null); reload(); }} />}
    </>
  );
}

function Preview({ rfqId, rc, onClose }: { rfqId: number; rc: RfqRecipient; onClose: () => void }) {
  const p = useApi<{ subject: string; body: string; destination: string | null }>(`/rfqs/${rfqId}/preview`, { recipient_id: rc.id });
  const [copied, setCopied] = useState(false);
  return (
    <Modal open onClose={onClose} title={`Message to ${rc.supplier.legal_name}`}>
      {p.data && (
        <div className="space-y-2 text-sm">
          <div className="text-xs text-slate-500">{rc.channel} → {p.data.destination ?? "no address"}</div>
          <div className="font-medium">{p.data.subject}</div>
          <pre className="max-h-96 overflow-y-auto whitespace-pre-wrap rounded bg-slate-50 p-3 font-sans">{p.data.body}</pre>
          <div className="flex justify-end"><Button variant="secondary" onClick={async () => { await navigator.clipboard.writeText(`${p.data!.subject}\n\n${p.data!.body}`); setCopied(true); }}>{copied ? "Copied" : "Copy text"}</Button></div>
        </div>
      )}
    </Modal>
  );
}

function RespondModal({ rfq, rc, onClose, onDone }: { rfq: Rfq; rc: RfqRecipient | null; onClose: () => void; onDone: () => void }) {
  const { can } = useAuth();
  const [supplierId, setSupplierId] = useState<number | "">(rc?.supplier.id ?? "");
  const sup = useApi<Supplier>(supplierId ? `/suppliers/${supplierId}` : null);
  const [f, setF] = useState({ contact_id: rc?.contact?.id ? String(rc.contact.id) : "", channel: rc?.channel === "EMAIL" ? "EMAIL" : "PHONE", kind: "RESPONSE", body: "", declined: false, verification_note: "" });
  const [files, setFiles] = useState<FileList | null>(null);
  const { busy, error, run } = useAction();
  const contact = sup.data?.contacts.find((c) => String(c.id) === f.contact_id);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const form = new FormData();
    form.set("supplier_id", String(supplierId));
    form.set("channel", f.channel);
    form.set("kind", f.kind);
    form.set("body", f.body);
    form.set("declined", String(f.declined));
    if (f.contact_id) form.set("contact_id", f.contact_id);
    if (f.verification_note) form.set("verification_note", f.verification_note);
    for (const file of Array.from(files ?? [])) form.append("files", file);
    if (await run(() => api(`/rfqs/${rfq.id}/responses`, { form, method: "POST" }))) onDone();
  };
  return (
    <Modal open onClose={onClose} title="Record supplier response">
      <form onSubmit={submit} className="space-y-3">
        <Alert>{error}</Alert>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Supplier">
            <Select value={supplierId} onChange={(e) => { setSupplierId(Number(e.target.value)); setF({ ...f, contact_id: "" }); }} required>
              <option value="">Select…</option>
              {rfq.recipients.map((x) => <option key={x.supplier.id} value={x.supplier.id}>{x.supplier.legal_name}</option>)}
            </Select>
          </Field>
          <Field label="Contact">
            <Select value={f.contact_id} onChange={(e) => setF({ ...f, contact_id: e.target.value })}>
              <option value="">Not sure / other</option>
              {sup.data?.contacts.map((c) => <option key={c.id} value={c.id}>{c.name} {c.verification_status === "VERIFIED" ? "✓" : "(unverified)"}</option>)}
            </Select>
          </Field>
          <Field label="Received via"><Select value={f.channel} onChange={(e) => setF({ ...f, channel: e.target.value })}>{["PHONE", "PORTAL", "EMAIL", "WHATSAPP"].map((c) => <option key={c}>{c}</option>)}</Select></Field>
          <Field label="Type"><Select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}><option value="RESPONSE">Quotation / response</option><option value="CLARIFICATION">Clarification</option><option value="CALL_NOTE">Call note</option></Select></Field>
        </div>
        <Field label="What the supplier said / quoted"><textarea className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-sm" rows={4} value={f.body} onChange={(e) => setF({ ...f, body: e.target.value })} /></Field>
        <Field label="Attach quotation / documents (original files are preserved)"><input type="file" multiple onChange={(e) => setFiles(e.target.files)} className="text-sm" /></Field>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.declined} onChange={(e) => setF({ ...f, declined: e.target.checked })} /> Supplier declined to quote</label>
        {!(contact?.verification_status === "VERIFIED") && (
          can("suppliers.verify_contacts")
            ? <Field label="How did you confirm it was this supplier?" hint="Without a verified contact the response goes to the verification queue unless you state how identity was confirmed."><Input value={f.verification_note} onChange={(e) => setF({ ...f, verification_note: e.target.value })} /></Field>
            : <Alert kind="info">No verified contact selected: a colleague with verification rights must confirm the supplier’s identity in the Supplier inbox before this counts as a response.</Alert>
        )}
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy || !supplierId}>Save</Button></div>
      </form>
    </Modal>
  );
}

function QuotesCard({ rfq, comms, quotes, onOpen }: { rfq: Rfq; comms: Communication[]; quotes: Quotation[]; onOpen: (id: number) => void }) {
  const { can } = useAuth();
  const act = useAction();
  const used = new Set(quotes.map((q) => q.communication_id));
  const readable = comms.filter((c) => c.direction === "INBOUND" && c.supplier && ["MATCHED", "HUMAN_VERIFIED"].includes(c.identity_status) && !used.has(c.id) && c.kind !== "CALL_NOTE");
  const extract = (cid: number) => act.run(async () => { const q = await api<Quotation>("/quotations/extract", { body: { communication_id: cid, rfq_id: rfq.id } }); onOpen(q.id); });
  const manual = (sid: number) => act.run(async () => { const q = await api<Quotation>("/quotations", { body: { rfq_id: rfq.id, supplier_id: sid, items: [] } }); onOpen(q.id); });
  return (
    <Card className="space-y-2">
      <div className="flex items-center justify-between">
        <div className="text-sm font-medium">Quotations</div>
        <Link className="text-xs text-indigo-700" href={`/procurement/requirements/${rfq.requirement_id}/compare`}>Compare →</Link>
      </div>
      <Alert>{act.error}</Alert>
      {quotes.length === 0 && readable.length === 0 && <p className="text-sm text-slate-400">No quotations yet.</p>}
      {quotes.map((q) => (
        <div key={q.id} className="flex items-center justify-between text-sm">
          <span><Link className="font-mono text-xs text-indigo-700" href={`/quotations/${q.id}`}>{q.number}</Link> {q.supplier.legal_name} {q.revision_no > 1 && <Badge tone="amber">rev {q.revision_no}</Badge>}</span>
          <span className="flex items-center gap-2">{q.items[0]?.unit_price && <span className="text-xs">{inr(q.items[0].unit_price)}</span>}<StatusBadge s={q.status} /></span>
        </div>
      ))}
      {can("quotations.manage") && readable.map((c) => (
        <div key={c.id} className="flex items-center justify-between rounded bg-indigo-50 px-2 py-1 text-sm">
          <span>{c.supplier!.legal_name}: {c.attachments.length > 0 ? `${c.attachments.length} attachment(s)` : (c.body ?? "").slice(0, 60)}</span>
          <button className="text-xs font-medium text-indigo-700" disabled={act.busy} onClick={() => extract(c.id)}>Read as quotation</button>
        </div>
      ))}
      {can("quotations.manage") && rfq.status !== "DRAFT" && (
        <div className="pt-1 text-xs text-slate-500">Enter a quotation manually for: {rfq.recipients.map((x) => <button key={x.id} className="mr-2 text-indigo-700" disabled={act.busy} onClick={() => manual(x.supplier.id)}>{x.supplier.code}</button>)}</div>
      )}
    </Card>
  );
}
