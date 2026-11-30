"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ReasonModal } from "@/components/ReasonModal";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, Field, Input, inputCls, PageHeader, Select, useAction } from "@/components/ui";
import { api, downloadAttachment, Flag, inr, QuotationDetail, QuotationItem } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

type Header = {
  supplier_reference: string; quote_date: string; valid_until: string; currency: string; payment_terms: string; delivery_days: string;
  delivery_date: string; freight: string; quality_compliance: string; notes: string; declined: boolean;
};
type ItemForm = { [K in keyof Omit<QuotationItem, "id" | "line_no">]: string | number | boolean | null };

const s = (v: unknown) => (v === null || v === undefined ? "" : String(v));
const nn = (v: string) => (v.trim() === "" ? null : v.trim());

function toHeader(q: QuotationDetail): Header {
  return {
    supplier_reference: s(q.supplier_reference), quote_date: s(q.quote_date), valid_until: s(q.valid_until), currency: q.currency,
    payment_terms: s(q.payment_terms), delivery_days: s(q.delivery_days), delivery_date: s(q.delivery_date), freight: s(q.freight),
    quality_compliance: s(q.quality_compliance), notes: s(q.notes), declined: q.declined,
  };
}

function toItems(q: QuotationDetail): ItemForm[] {
  return q.items.map((i) => ({
    material_id: i.material_id, description: s(i.description), specification_offered: s(i.specification_offered), uom: s(i.uom),
    quantity_offered: s(i.quantity_offered), unit_price: s(i.unit_price), tax_percent: s(i.tax_percent), quoted_line_total: s(i.quoted_line_total),
    moq: s(i.moq), delivery_days: s(i.delivery_days), complies_with_spec: i.complies_with_spec, deviation_note: s(i.deviation_note),
  }));
}

const SEV: Record<Flag["severity"], string> = { error: "border-red-200 bg-red-50 text-red-800", warning: "border-amber-200 bg-amber-50 text-amber-900", info: "border-slate-200 bg-slate-50 text-slate-700" };

export default function QuotationPage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useAuth();
  const q = useApi<QuotationDetail>(`/quotations/${id}`);
  const act = useAction();
  const [h, setH] = useState<Header | null>(null);
  const [items, setItems] = useState<ItemForm[]>([]);
  const [ack, setAck] = useState(false);
  const [note, setNote] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const d = q.data;

  useEffect(() => {
    if (d) { setH(toHeader(d)); setItems(toItems(d)); setAck(false); }
  }, [d]);

  // Poll while the AI is reading the document
  useEffect(() => {
    if (d?.status !== "EXTRACTING") return;
    const t = setInterval(() => q.reload(), 2500);
    return () => clearInterval(t);
  }, [d?.status, q]);

  if (!d || !h) return <Alert>{q.error}</Alert>;
  const editable = d.status === "NEEDS_REVIEW" && can("quotations.manage");
  const errors = d.flags.filter((f) => f.severity === "error");
  const warnings = d.flags.filter((f) => f.severity === "warning");
  const evidence = d.extraction?.raw?.evidence ?? [];
  const ev = (field: string) => evidence.find((e) => e.field === field)?.quote;
  const flagFor = (field: string) => d.flags.find((f) => f.field === field && f.severity !== "info");
  const dirty = JSON.stringify(h) !== JSON.stringify(toHeader(d)) || JSON.stringify(items) !== JSON.stringify(toItems(d));

  const save = () => act.run(async () => {
    const body = {
      row_version: d.row_version,
      supplier_reference: nn(h.supplier_reference), quote_date: nn(h.quote_date), valid_until: nn(h.valid_until), currency: nn(h.currency),
      payment_terms: nn(h.payment_terms), delivery_days: nn(h.delivery_days), delivery_date: nn(h.delivery_date), freight: nn(h.freight),
      quality_compliance: nn(h.quality_compliance), notes: nn(h.notes), declined: h.declined,
      items: items.map((i) => Object.fromEntries(Object.entries(i).map(([k, v]) => [k, typeof v === "string" ? nn(v) : v]))),
    };
    await api(`/quotations/${id}`, { method: "PUT", body });
    await q.reload();
  });
  const validate = () => act.run(async () => {
    if (dirty) throw new Error("Save your corrections first");
    await api(`/quotations/${id}/validate`, { body: { acknowledge_warnings: ack, note: note || null } });
    await q.reload();
  });
  const reExtract = () => act.run(async () => { await api(`/quotations/${id}/re-extract`, { body: {} }); await q.reload(); });

  const hField = (label: string, key: keyof Header, type = "text", path: string = key) => (
    <Field label={label} hint={ev(path) ? `“${ev(path)}”` : undefined}>
      <Input type={type} value={String(h[key])} disabled={!editable} onChange={(e) => setH({ ...h, [key]: e.target.value })}
        className={flagFor(path) ? "!border-amber-400" : ""} />
    </Field>
  );
  const setItem = (n: number, k: keyof ItemForm, v: string | boolean | null | number) => setItems(items.map((it, i) => (i === n ? { ...it, [k]: v } : it)));

  return (
    <>
      <PageHeader
        title={`${d.number} · ${d.supplier.legal_name}`}
        subtitle={`For ${d.requirement_number} (${d.material.code} ${d.material.name}) · requested ${fmtQty(d.requested_quantity)} ${d.material.uom}${d.rfq_number ? ` · ${d.rfq_number}` : ""}`}
        actions={editable && (
          <>
            {d.documents.length > 0 && <Button variant="secondary" onClick={reExtract} disabled={act.busy}>Read again with AI</Button>}
            <Button variant="secondary" onClick={save} disabled={act.busy || !dirty}>Save corrections</Button>
            <Button variant="danger" onClick={() => setRejecting(true)}>Reject</Button>
          </>
        )}
      />
      <Alert>{act.error}</Alert>
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={d.status} />
        {d.revision_no > 1 && <Badge tone="amber">revision {d.revision_no}</Badge>}
        <span className="text-slate-500">{d.extraction_method === "AI" ? `Read by AI (${d.extraction_model ?? "model"})` : "Entered manually"} · {fmtDate(d.created_at)}</span>
        <Link className="text-indigo-700" href={`/procurement/requirements/${d.requirement_id}/compare`}>Comparison →</Link>
        {d.rfq_id && <Link className="text-indigo-700" href={`/rfqs/${d.rfq_id}`}>RFQ →</Link>}
      </div>
      {d.status === "EXTRACTING" && <div className="mb-4"><Alert kind="info">AI is reading the supplier’s documents… this page refreshes automatically.</Alert></div>}
      {d.extraction_error && <div className="mb-4"><Alert kind="info">{d.extraction_error}</Alert></div>}
      {d.after_confirmation && <div className="mb-4"><Alert>Received after the purchase was confirmed. PO terms are locked; this quotation is kept for the record and not used.</Alert></div>}
      {d.status === "REJECTED" && <div className="mb-4"><Alert>Rejected: {d.rejected_reason}</Alert></div>}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <Card className="space-y-3">
            <div className="flex items-center justify-between"><div className="font-medium">Quoted terms</div>
              <label className="flex items-center gap-2 text-sm"><input type="checkbox" disabled={!editable} checked={h.declined} onChange={(e) => setH({ ...h, declined: e.target.checked })} /> Supplier declined</label>
            </div>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              {hField("Supplier ref.", "supplier_reference")}
              {hField("Quote date", "quote_date", "date")}
              {hField("Valid until", "valid_until", "date")}
              {hField("Currency", "currency")}
              {hField("Payment terms", "payment_terms")}
              {hField("Delivery (days)", "delivery_days", "number")}
              {hField("Delivery date", "delivery_date", "date")}
              {hField("Freight (total)", "freight", "number")}
            </div>
            {hField("Quality compliance / certification", "quality_compliance")}
            {hField("Notes", "notes")}
          </Card>

          <Card className="space-y-3">
            <div className="flex items-center justify-between">
              <div className="font-medium">Quoted lines</div>
              {editable && <Button variant="secondary" onClick={() => setItems([...items, { material_id: null, description: "", specification_offered: "", uom: d.material.uom, quantity_offered: "", unit_price: "", tax_percent: "", quoted_line_total: "", moq: "", delivery_days: "", complies_with_spec: null, deviation_note: "" }])}>Add line</Button>}
            </div>
            {items.map((it, n) => {
              const p = (k: string) => `items[${n}].${k}`;
              const inp = (label: string, k: keyof ItemForm, type = "text", evk: string = k) => (
                <Field label={label} hint={ev(p(evk)) ? `“${ev(p(evk))}”` : undefined}>
                  <Input type={type} step="any" value={s(it[k])} disabled={!editable} onChange={(e) => setItem(n, k, e.target.value)} className={flagFor(p(evk)) ? "!border-amber-400" : ""} />
                </Field>
              );
              return (
                <div key={n} className="rounded-md border border-slate-200 p-3">
                  <div className="mb-2 flex items-center justify-between text-sm">
                    <span className="font-medium">Line {n + 1}</span>
                    <label className="flex items-center gap-2">
                      <span className="text-xs text-slate-500">Is for</span>
                      <Select className="!w-56 !py-0.5 text-xs" disabled={!editable} value={it.material_id ? "1" : ""} onChange={(e) => setItem(n, "material_id", e.target.value ? d.material.id : null)}>
                        <option value="1">{d.material.code} (requested material)</option>
                        <option value="">something else / not comparable</option>
                      </Select>
                      {editable && items.length > 1 && <button className="text-xs text-red-600" onClick={() => setItems(items.filter((_, i) => i !== n))}>remove</button>}
                    </label>
                  </div>
                  <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                    {inp("Description", "description")}
                    {inp("UOM", "uom")}
                    {inp("Qty offered", "quantity_offered", "number")}
                    {inp("Unit price (pre-tax)", "unit_price", "number")}
                    {inp("Tax %", "tax_percent", "number")}
                    {inp("Line total (as quoted)", "quoted_line_total", "number", "line_total")}
                    {inp("MOQ", "moq", "number")}
                    {inp("Delivery (days)", "delivery_days", "number")}
                  </div>
                  <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
                    {inp("Specification offered", "specification_offered")}
                    <Field label="Meets requested spec?">
                      <Select disabled={!editable} value={it.complies_with_spec === null ? "" : String(it.complies_with_spec)} onChange={(e) => setItem(n, "complies_with_spec", e.target.value === "" ? null : e.target.value === "true")}>
                        <option value="">Not confirmed</option><option value="true">Yes</option><option value="false">No — deviation</option>
                      </Select>
                    </Field>
                    {inp("Deviation note", "deviation_note")}
                  </div>
                  {it.unit_price && it.quantity_offered && (
                    <div className="mt-2 text-xs text-slate-500">
                      Calculated: {fmtQty(String(it.quantity_offered))} × {inr(String(it.unit_price))} = {inr(Number(it.quantity_offered) * Number(it.unit_price))} + tax {fmtQty(String(it.tax_percent || 0))}% = <b>{inr(Number(it.quantity_offered) * Number(it.unit_price) * (1 + Number(it.tax_percent || 0) / 100))}</b>
                    </div>
                  )}
                </div>
              );
            })}
          </Card>
        </div>

        <div className="space-y-4">
          <Card className="space-y-2">
            <div className="font-medium">Original documents</div>
            {d.documents.length === 0 && <p className="text-sm text-slate-400">No attachment — values come from the message text or manual entry.</p>}
            {d.documents.map((doc) => (
              <button key={doc.id} onClick={() => downloadAttachment(doc.attachment)} className="block text-left text-sm text-indigo-700 hover:underline">
                {doc.attachment.filename} <span className="text-xs text-slate-400">({Math.round(doc.attachment.size_bytes / 1024)} KB · sha256 {doc.attachment.sha256.slice(0, 10)}…)</span>
              </button>
            ))}
            <p className="text-xs text-slate-400">Originals are stored unchanged. Text under each field is the exact phrase the AI quoted from the document.</p>
          </Card>

          <Card className="space-y-2">
            <div className="font-medium">Checks</div>
            {d.flags.length === 0 && <p className="text-sm text-emerald-700">No issues found.</p>}
            {d.flags.map((f, i) => (
              <div key={i} className={`rounded border px-2 py-1.5 text-xs ${SEV[f.severity]}`}><b className="uppercase">{f.severity}</b> · {f.message}</div>
            ))}
          </Card>

          {d.status === "NEEDS_REVIEW" && can("quotations.manage") && (
            <Card className="space-y-3">
              <div className="font-medium">Validate</div>
              <p className="text-xs text-slate-500">Compare every value with the original. Validated quotations are used for comparison and purchasing and can no longer be edited (a supplier revision becomes a new quotation).</p>
              {errors.length > 0 && <Alert>{errors.length} blocking issue(s) must be fixed first.</Alert>}
              {warnings.length > 0 && <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={ack} onChange={(e) => setAck(e.target.checked)} /> I have checked the {warnings.length} warning(s) against the original document.</label>}
              <textarea className={inputCls} rows={2} placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
              <Button onClick={validate} disabled={act.busy || errors.length > 0 || (warnings.length > 0 && !ack)}>Validate quotation</Button>
            </Card>
          )}
          {d.status === "VALIDATED" && <Alert kind="success">Validated {fmtDate(d.validated_at)}{d.validation_note ? ` — ${d.validation_note}` : ""}</Alert>}
        </div>
      </div>
      {rejecting && <ReasonModal title={`Reject ${d.number}`} path={`/quotations/${id}/reject`} onClose={() => setRejecting(false)} onDone={() => { setRejecting(false); q.reload(); }} />}
    </>
  );
}
