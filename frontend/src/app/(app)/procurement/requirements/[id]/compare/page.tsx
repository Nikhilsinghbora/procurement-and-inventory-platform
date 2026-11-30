"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { GradeBadge } from "@/components/GradeBadge";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, Field, Input, inputCls, PageHeader, Table, td, useAction } from "@/components/ui";
import { AllocationOption, api, Comparison, downloadFile, inr, Page, Proposal, Recommendation } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const yn = (v: boolean | null | undefined) => (v === true ? <Badge tone="green">yes</Badge> : v === false ? <Badge tone="red">no</Badge> : <span className="text-xs text-slate-400">not stated</span>);

export default function ComparePage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { can } = useAuth();
  const cmp = useApi<Comparison>(`/requirements/${id}/comparison`);
  const recs = useApi<Recommendation[]>(`/requirements/${id}/recommendations`);
  const props = useApi<Page<Proposal>>("/proposals", { requirement_id: id, limit: 20 });
  const ai = useApi<{ enabled: boolean; model: string | null }>("/ai/status");
  const act = useAction();
  const rec = recs.data?.[0];
  const [alloc, setAlloc] = useState<Record<number, string>>({});
  const [override, setOverride] = useState("");
  const [shortfall, setShortfall] = useState("");
  const [note, setNote] = useState("");

  const c = cmp.data;
  const eligible = useMemo(() => c?.rows.filter((r) => r.eligible && r.candidate_id) ?? [], [c]);
  const pending = props.data?.items.find((p) => p.status === "PENDING_APPROVAL");

  const pick = (o: AllocationOption) => setAlloc(Object.fromEntries(o.allocations.map((a) => [a.quotation_item_id, a.quantity])));
  useEffect(() => {
    if (rec && rec.recommended_option !== null) pick(rec.options[rec.recommended_option]);
  }, [rec]);

  if (!c) return <Alert>{cmp.error}</Alert>;
  const u = c.uom;
  const need = Number(c.quantity_needed);
  const lines = Object.entries(alloc).filter(([, q]) => Number(q) > 0);
  const allocated = lines.reduce((s, [, q]) => s + Number(q), 0);
  const rowFor = (iid: string) => eligible.find((x) => String(x.candidate_id) === iid);
  let value = 0;
  const freightQuotes = new Set<number>();
  for (const [iid, q] of lines) {
    const r = rowFor(iid);
    if (!r) continue;
    value += Number(q) * Number(r.unit_price) * (1 + Number(r.tax_percent) / 100);
    if (!freightQuotes.has(r.quotation_id)) { freightQuotes.add(r.quotation_id); value += Number(r.freight ?? 0); }
  }
  const recOpt = rec && rec.recommended_option !== null ? rec.options[rec.recommended_option] : null;
  const follows = recOpt ? JSON.stringify(recOpt.allocations.map((a) => [a.quotation_item_id, Number(a.quantity)]).sort()) === JSON.stringify(lines.map(([k, q]) => [Number(k), Number(q)]).sort()) : null;
  const canPropose = can("purchase.propose") && ["FINALISED", "RFQ_IN_PROGRESS"].includes(c.requirement_status) && !pending;

  const generate = () => act.run(async () => { await api(`/requirements/${id}/recommendations`, { body: {} }); await recs.reload(); });
  const submit = () => act.run(async () => {
    const p = await api<Proposal>("/proposals", { body: {
      requirement_id: Number(id), recommendation_id: rec?.id ?? null, override_note: override || null, shortfall_reason: shortfall || null, note: note || null,
      lines: lines.map(([iid, q]) => ({ quotation_item_id: Number(iid), quantity: q })),
    } });
    router.push(`/approvals/${p.id}`);
  });

  return (
    <>
      <PageHeader
        title={`Compare quotations · ${c.requirement_number}`}
        subtitle={`${c.material.code} ${c.material.name} · need ${fmtQty(c.quantity_needed)} ${u}${c.required_by ? ` by ${c.required_by}` : ""}`}
        actions={
          <>
            <Button variant="secondary" onClick={() => act.run(() => downloadFile(`/requirements/${id}/comparison.xlsx`, "comparison.xlsx"))}>Export to Excel</Button>
            {can("purchase.propose") && ["FINALISED", "RFQ_IN_PROGRESS"].includes(c.requirement_status) && <Button onClick={generate} disabled={act.busy || eligible.length === 0}>{rec ? "Re-run recommendation" : "Generate recommendation"}</Button>}
          </>
        }
      />
      <Alert>{act.error}</Alert>
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={c.requirement_status} />
        <Link className="text-indigo-700" href={`/procurement/requirements/${id}`}>← Requirement</Link>
        <span className="text-slate-500">Scenario <b>{c.scenario}</b>: {c.scenario_reasons.join("; ")}</span>
        <span className="text-xs text-slate-400">weights {Object.entries(c.weights).map(([k, v]) => `${k} ${v}%`).join(" · ")}</span>
      </div>
      {pending && <div className="mb-4"><Alert kind="info"><Link className="font-medium underline" href={`/approvals/${pending.id}`}>{pending.number}</Link> is awaiting approval ({inr(pending.total_value)}).</Alert></div>}

      <Table head={["Supplier", "Rating", "Quotation", "Qty offered", "Unit price", "Tax", "Landed/unit", "Delivery", "Payment", "Valid until", "Spec", "Score", ""]} empty={c.rows.length === 0}>
        {c.rows.map((r, i) => (
          <tr key={i} className={r.eligible ? "" : "opacity-60"}>
            <td className={td}>{r.supplier_name}<div className="text-xs text-slate-400">{r.supplier_code}{r.is_new_supplier && <Badge tone="indigo">no PO history</Badge>}</div></td>
            <td className={td}><GradeBadge g={r.performance?.effective_grade} overridden={r.performance?.overridden} title={r.performance?.override_reason} />{r.performance?.delivery_score && <div className="text-[11px] leading-tight text-slate-400">delivery {Math.round(Number(r.performance.delivery_score))} · quality {r.performance.quality_score ? Math.round(Number(r.performance.quality_score)) : "—"}</div>}</td>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/quotations/${r.quotation_id}`}>{r.quotation_number}</Link>{(r.open_warnings?.length ?? 0) > 0 && <div><Badge tone="amber">{r.open_warnings!.length} warning(s)</Badge></div>}</td>
            <td className={td}>{fmtQty(r.quantity_offered)}{r.covers_full_quantity === false && <div><Badge tone="amber">partial</Badge></div>}{r.moq && <div className="text-xs text-slate-400">MOQ {fmtQty(r.moq)}</div>}</td>
            <td className={td}>{inr(r.unit_price)}</td>
            <td className={td}>{r.tax_percent ? `${fmtQty(r.tax_percent)}%` : "—"}</td>
            <td className={`${td} font-medium`}>{inr(r.landed_unit_price)}{Number(r.freight) > 0 && <div className="text-xs text-slate-400">incl. freight {inr(r.freight)}</div>}</td>
            <td className={td}>{r.delivery_days ?? "—"}{r.delivery_days !== null && r.delivery_days !== undefined && " d"}{r.meets_required_by === false && <div><Badge tone="red">late</Badge></div>}<div className="text-xs text-slate-400">{r.expected_delivery}</div></td>
            <td className={td}>{r.payment_terms ?? "—"}</td>
            <td className={td}>{r.valid_until ?? "—"}</td>
            <td className={td}>{yn(r.complies_with_spec)}{r.deviation_note && <div className="text-xs text-red-600">{r.deviation_note}</div>}</td>
            <td className={td}>{r.total_score ?? "—"}{r.scores && <div className="text-[11px] leading-tight text-slate-400">{Object.entries(r.scores).map(([k, v]) => `${k} ${v === null ? "n/a" : Math.round(Number(v))}`).join(" · ")}</div>}</td>
            <td className={`${td} text-xs text-red-700`}>{r.ineligible_reason}</td>
          </tr>
        ))}
      </Table>
      <p className="mt-2 text-xs text-slate-400">Landed unit price = unit price + tax + freight spread over the quantity. Scores are 0–100 per criterion; criteria a supplier did not state score 0 and are listed as missing information. “history” is the supplier’s verified performance rating (a manager override counts as its grade); a supplier without enough history shows n/a and is not penalised — its other criteria are reweighted.</p>

      {rec && (
        <div className="mt-6 grid grid-cols-1 gap-4 xl:grid-cols-3">
          <div className="space-y-3 xl:col-span-2">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Allocation options</h2>
            {rec.options.map((o, i) => (
              <Card key={i} className={i === rec.recommended_option ? "border-indigo-300 ring-1 ring-indigo-200" : ""}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-sm font-medium">{i === rec.recommended_option && <Badge tone="indigo">recommended</Badge>} {o.label}</div>
                  <div className="text-sm">score <b>{o.score}</b></div>
                </div>
                <div className="mt-2 grid grid-cols-2 gap-2 text-sm md:grid-cols-5">
                  <div><div className="text-xs text-slate-500">Total (incl. tax, freight)</div><b>{inr(o.total_value)}</b></div>
                  <div><div className="text-xs text-slate-500">Weighted avg / {u}</div>{inr(o.weighted_avg_unit_price)}</div>
                  <div><div className="text-xs text-slate-500">Allocated</div>{fmtQty(o.allocated_quantity)} {u}</div>
                  <div><div className="text-xs text-slate-500">Unallocated</div><span className={Number(o.unallocated_quantity) > 0 ? "text-red-700" : ""}>{fmtQty(o.unallocated_quantity)} {u}</span></div>
                  <div><div className="text-xs text-slate-500">Latest delivery</div>{o.latest_delivery_days ?? "—"} d</div>
                </div>
                <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
                  <span>{o.allocations.map((a) => `${a.supplier_code}: ${fmtQty(a.quantity)} ${u} @ ${inr(a.unit_price)} = ${inr(a.value)}`).join("  ·  ")}</span>
                  {canPropose && <button className="text-indigo-700" onClick={() => pick(o)}>use this allocation ↓</button>}
                </div>
              </Card>
            ))}
          </div>
          <div className="space-y-3">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Why</h2>
            <Card className="space-y-3 text-sm">
              <div className="flex items-center gap-2 text-xs text-slate-500">
                {rec.explanation_source === "AI" ? <Badge tone="indigo">AI explanation · {rec.ai_model}</Badge> : <Badge>system explanation</Badge>}
                <span>{fmtDate(rec.created_at)}</span>
              </div>
              {rec.ai_note && <div className="text-xs text-amber-700">{rec.ai_note}</div>}
              <p>{rec.explanation.summary}</p>
              {(rec.explanation.tradeoffs?.length ?? 0) > 0 && <div><div className="text-xs font-medium text-slate-500">Trade-offs</div><ul className="list-disc pl-5">{rec.explanation.tradeoffs!.map((t, i) => <li key={i}>{t}</li>)}</ul></div>}
              {rec.risks.length > 0 && <div><div className="text-xs font-medium text-slate-500">Risks</div><ul className="list-disc pl-5 text-red-800">{rec.risks.map((t, i) => <li key={i}>{t}</li>)}</ul></div>}
              {rec.missing_information.length > 0 && <div><div className="text-xs font-medium text-slate-500">Missing information</div><ul className="list-disc pl-5 text-slate-600">{rec.missing_information.map((t, i) => <li key={i}>{t}</li>)}</ul></div>}
              <p className="text-xs text-slate-400">Numbers and ranking are calculated by the system from validated quotations{ai.data?.enabled ? "; AI only writes the explanation and is checked against those figures" : ""}. The decision and approval stay with people.</p>
            </Card>
          </div>
        </div>
      )}

      {canPropose && eligible.length > 0 && (
        <Card className="mt-6 space-y-3">
          <div className="font-medium">Submit allocation for approval</div>
          <Table head={["Supplier", "Quotation", "Offered", "Unit price", "Allocate"]}>
            {eligible.map((r) => (
              <tr key={r.candidate_id!}>
                <td className={td}>{r.supplier_name}</td>
                <td className={`${td} font-mono text-xs`}>{r.quotation_number}</td>
                <td className={td}>{fmtQty(r.quantity_offered)} {u}</td>
                <td className={td}>{inr(r.unit_price)}</td>
                <td className={td}><Input type="number" step="any" min="0" max={r.quantity_offered} className="!w-32" value={alloc[r.candidate_id!] ?? ""} onChange={(e) => setAlloc({ ...alloc, [r.candidate_id!]: e.target.value })} /></td>
              </tr>
            ))}
          </Table>
          <div className="flex flex-wrap gap-6 text-sm">
            <span>Allocated <b>{fmtQty(allocated)}</b> of {fmtQty(need)} {u}</span>
            <span>Value <b>{inr(value)}</b> (incl. tax and freight)</span>
            {follows === false && <Badge tone="amber">differs from recommendation</Badge>}
            {follows === true && <Badge tone="green">matches recommendation</Badge>}
          </div>
          {allocated > need && <Alert>Allocation exceeds the requirement. Adjust the requirement quantity first if a larger pack is needed.</Alert>}
          {follows === false && <Field label="Why a different allocation? (optional unless your policy requires it)"><Input value={override} onChange={(e) => setOverride(e.target.value)} /></Field>}
          {allocated > 0 && allocated < need && <Field label={`${fmtQty(need - allocated)} ${u} unallocated — reason (authorised exception)`}><Input value={shortfall} onChange={(e) => setShortfall(e.target.value)} /></Field>}
          <textarea className={inputCls} rows={2} placeholder="Note to approver (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
          <div className="flex justify-end"><Button onClick={submit} disabled={act.busy || allocated <= 0 || allocated > need}>Submit for approval</Button></div>
        </Card>
      )}

      {(props.data?.items.length ?? 0) > 0 && (
        <>
          <h2 className="mb-2 mt-6 text-sm font-semibold uppercase tracking-wide text-slate-500">Proposals</h2>
          <Table head={["Proposal", "Value", "Level", "Follows AI", "Submitted", "Status", "POs"]}>
            {props.data!.items.map((p) => (
              <tr key={p.id}>
                <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/approvals/${p.id}`}>{p.number}</Link></td>
                <td className={td}>{inr(p.total_value)}</td>
                <td className={td}>L{p.required_level}</td>
                <td className={td}>{p.follows_recommendation === null ? "—" : p.follows_recommendation ? "yes" : "override"}</td>
                <td className={`${td} text-xs`}>{p.submitted_by_name} · {fmtDate(p.submitted_at)}</td>
                <td className={td}><StatusBadge s={p.status} /></td>
                <td className={td}>{p.purchase_orders.map((po) => <Link key={po.id} className="mr-2 font-mono text-xs text-indigo-700" href={`/purchase-orders/${po.id}`}>{po.number}</Link>)}</td>
              </tr>
            ))}
          </Table>
        </>
      )}
    </>
  );
}
