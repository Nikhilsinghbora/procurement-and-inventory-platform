"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { ReasonModal } from "@/components/ReasonModal";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, inputCls, PageHeader, Table, td, useAction } from "@/components/ui";
import { api, inr, Proposal, Recommendation } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

export default function ProposalPage() {
  const { id } = useParams<{ id: string }>();
  const { can, me } = useAuth();
  const p = useApi<Proposal>(`/proposals/${id}`);
  const rec = useApi<Recommendation>(p.data?.recommendation_id ? `/recommendations/${p.data.recommendation_id}` : null);
  const act = useAction();
  const [note, setNote] = useState("");
  const [withdrawing, setWithdrawing] = useState(false);
  const x = p.data;
  if (!x) return <Alert>{p.error}</Alert>;
  const u = x.material.uom;
  const r = rec.data;
  const recOpt = r && x.recommended_option !== null ? r.options[x.recommended_option] : null;
  const decide = (approve: boolean) => act.run(async () => {
    if (!approve && !note.trim()) throw new Error("Enter the reason for rejecting");
    await api(`/proposals/${id}/decision`, { body: { approve, note: note || null } });
    await p.reload();
  });

  return (
    <>
      <PageHeader
        title={`${x.number} · ${x.material.name}`}
        subtitle={`${x.requirement_number} · submitted by ${x.submitted_by_name} ${fmtDate(x.submitted_at)}`}
        actions={x.status === "PENDING_APPROVAL" && can("purchase.propose") && <Button variant="secondary" onClick={() => setWithdrawing(true)}>Withdraw</Button>}
      />
      <Alert>{act.error}</Alert>
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge s={x.status} />
        <span>Level {x.required_level} approval required</span>
        <Link className="text-indigo-700" href={`/procurement/requirements/${x.requirement_id}/compare`}>Comparison →</Link>
      </div>
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Card><div className="text-xs text-slate-500">Total value</div><div className="mt-1 text-xl font-semibold">{inr(x.total_value)}</div><div className="text-xs text-slate-400">incl. tax and freight</div></Card>
            <Card><div className="text-xs text-slate-500">Requirement</div><div className="mt-1 text-xl font-semibold">{fmtQty(x.requirement_quantity)} <span className="text-sm text-slate-400">{u}</span></div></Card>
            <Card><div className="text-xs text-slate-500">Allocated</div><div className="mt-1 text-xl font-semibold">{fmtQty(x.allocated_quantity)} <span className="text-sm text-slate-400">{u}</span></div></Card>
            <Card><div className="text-xs text-slate-500">AI recommendation</div><div className="mt-1">{x.follows_recommendation === null ? <span className="text-slate-400">none used</span> : x.follows_recommendation ? <Badge tone="green">followed</Badge> : <Badge tone="amber">overridden</Badge>}</div></Card>
          </div>
          {x.shortfall_reason && <Alert kind="info">Unallocated {fmtQty(Number(x.requirement_quantity) - Number(x.allocated_quantity))} {u}: {x.shortfall_reason}</Alert>}
          {x.override_note && <Alert kind="info">Why it differs from the recommendation: {x.override_note}</Alert>}
          {x.note && <Alert kind="info">Note from submitter: {x.note}</Alert>}
          <Table head={["Supplier", "Quotation", "Quantity", "Unit price", "Tax", "Value"]}>
            {x.lines.map((l) => (
              <tr key={l.id}>
                <td className={td}>{l.supplier.legal_name}<div className="text-xs text-slate-400">{l.supplier.code}</div></td>
                <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/quotations/${l.quotation_id}`}>view</Link></td>
                <td className={td}>{fmtQty(l.quantity)} {u}</td>
                <td className={td}>{inr(l.unit_price)}</td>
                <td className={td}>{fmtQty(l.tax_percent)}%</td>
                <td className={`${td} font-medium`}>{inr(l.value)}</td>
              </tr>
            ))}
          </Table>
          {recOpt && x.follows_recommendation === false && (
            <Card className="text-sm"><div className="text-xs font-medium text-slate-500">The recommendation was</div>{recOpt.label} — {inr(recOpt.total_value)}, score {recOpt.score}</Card>
          )}
          {r && (
            <Card className="space-y-2 text-sm">
              <div className="flex items-center gap-2"><span className="font-medium">Recommendation explanation</span>{r.explanation_source === "AI" ? <Badge tone="indigo">AI</Badge> : <Badge>system</Badge>}</div>
              <p>{r.explanation.summary}</p>
              {r.risks.length > 0 && <ul className="list-disc pl-5 text-red-800">{r.risks.map((t, i) => <li key={i}>{t}</li>)}</ul>}
              {r.missing_information.length > 0 && <ul className="list-disc pl-5 text-slate-600">{r.missing_information.map((t, i) => <li key={i}>{t}</li>)}</ul>}
            </Card>
          )}
        </div>
        <div className="space-y-4">
          {x.status === "PENDING_APPROVAL" && (
            <Card className="space-y-3">
              <div className="font-medium">Decision</div>
              {x.can_approve ? (
                <>
                  <p className="text-xs text-slate-500">Approving generates one purchase order per supplier with these exact terms, locked against later change.</p>
                  <textarea className={inputCls} rows={3} placeholder="Note (required to reject)" value={note} onChange={(e) => setNote(e.target.value)} />
                  <div className="flex gap-2"><Button onClick={() => decide(true)} disabled={act.busy}>Approve</Button><Button variant="danger" onClick={() => decide(false)} disabled={act.busy}>Reject</Button></div>
                </>
              ) : (
                <p className="text-sm text-slate-500">{x.submitted_by_id === me?.id ? "You submitted this proposal, so someone else must approve it." : `Needs an approver with level ${x.required_level} or higher.`}</p>
              )}
            </Card>
          )}
          {x.withdrawn_reason && <Alert kind="info">Withdrawn: {x.withdrawn_reason}</Alert>}
          <Card className="space-y-2 text-sm">
            <div className="font-medium">Approval history</div>
            {x.approvals.length === 0 && <p className="text-slate-400">No decision yet.</p>}
            {x.approvals.map((a) => (
              <div key={a.id} className="border-l-2 border-slate-200 pl-2">
                <StatusBadge s={a.decision} /> by {a.approver_name} (level {a.approver_level}) · {fmtDate(a.decided_at)}
                {a.note && <div className="text-xs text-slate-500">{a.note}</div>}
              </div>
            ))}
          </Card>
          {x.purchase_orders.length > 0 && (
            <Card className="space-y-1 text-sm">
              <div className="font-medium">Purchase orders</div>
              {x.purchase_orders.map((po) => <div key={po.id}><Link className="font-mono text-indigo-700" href={`/purchase-orders/${po.id}`}>{po.number}</Link> · {po.supplier} <StatusBadge s={po.status} /></div>)}
            </Card>
          )}
        </div>
      </div>
      {withdrawing && <ReasonModal title={`Withdraw ${x.number}`} path={`/proposals/${id}/withdraw`} onClose={() => setWithdrawing(false)} onDone={() => { setWithdrawing(false); p.reload(); }} />}
    </>
  );
}
