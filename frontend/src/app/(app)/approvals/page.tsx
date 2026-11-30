"use client";

import Link from "next/link";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Badge, PageHeader, Pager, Table, td } from "@/components/ui";
import { Amendment, inr, Page, Proposal } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, useApi } from "@/lib/hooks";

type Pending = { level: number; proposals: Proposal[]; amendments: (Amendment & { po_number: string; supplier: string })[] };

export default function ApprovalsPage() {
  const { can } = useAuth();
  const pending = useApi<Pending>("/approvals/pending");
  const [offset, setOffset] = useState(0);
  const all = useApi<Page<Proposal>>(can("procurement.read") ? "/proposals" : null, { limit: 30, offset });
  const p = pending.data;
  return (
    <>
      <PageHeader title="Purchase approvals" subtitle="Every purchase needs a human approval from someone other than the submitter, at the level its value requires." />
      {p && p.level > 0 && (
        <>
          <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-slate-500">Waiting for you (approval level {p.level})</h2>
          <Table head={["Request", "Material", "Suppliers", "Value", "Level", "Submitted", ""]} empty={p.proposals.length + p.amendments.length === 0}>
            {p.proposals.map((x) => (
              <tr key={`p${x.id}`}>
                <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/approvals/${x.id}`}>{x.number}</Link><div className="text-xs text-slate-400">purchase · {x.requirement_number}</div></td>
                <td className={td}>{x.material.code} {x.material.name}</td>
                <td className={td}>{[...new Set(x.lines.map((l) => l.supplier.code))].join(", ")}</td>
                <td className={`${td} font-medium`}>{inr(x.total_value)}</td>
                <td className={td}>L{x.required_level}</td>
                <td className={`${td} text-xs`}>{x.submitted_by_name}<div className="text-slate-400">{fmtDate(x.submitted_at)}</div></td>
                <td className={td}>{x.follows_recommendation === false && <Badge tone="amber">differs from AI recommendation</Badge>}</td>
              </tr>
            ))}
            {p.amendments.map((a) => (
              <tr key={`a${a.id}`}>
                <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/purchase-orders/${a.po_id}`}>{a.po_number}</Link><div className="text-xs text-slate-400">amendment → rev {a.base_revision + 1}</div></td>
                <td className={td} colSpan={2}>{a.supplier} · {a.reason}</td>
                <td className={`${td} font-medium`}>{inr(a.old_total)} → {inr(a.new_total)}</td>
                <td className={td}>L{a.required_level}</td>
                <td className={`${td} text-xs text-slate-400`}>{fmtDate(a.requested_at)}</td>
                <td className={td} />
              </tr>
            ))}
          </Table>
        </>
      )}
      {p && p.level === 0 && <Alert kind="info">You can submit allocations, but you don’t have a purchase approval level.</Alert>}
      {all.data && (
        <>
          <h2 className="mb-2 mt-6 text-sm font-semibold uppercase tracking-wide text-slate-500">All proposals</h2>
          <Table head={["Proposal", "Requirement", "Value", "Level", "Submitted by", "Status", "POs"]} empty={all.data.items.length === 0}>
            {all.data.items.map((x) => (
              <tr key={x.id}>
                <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/approvals/${x.id}`}>{x.number}</Link></td>
                <td className={td}><Link className="text-xs text-indigo-700" href={`/procurement/requirements/${x.requirement_id}`}>{x.requirement_number}</Link> <span className="text-xs text-slate-500">{x.material.code}</span></td>
                <td className={td}>{inr(x.total_value)}</td>
                <td className={td}>L{x.required_level}</td>
                <td className={`${td} text-xs`}>{x.submitted_by_name}</td>
                <td className={td}><StatusBadge s={x.status} /></td>
                <td className={td}>{x.purchase_orders.map((po) => <Link key={po.id} className="mr-2 font-mono text-xs text-indigo-700" href={`/purchase-orders/${po.id}`}>{po.number}</Link>)}</td>
              </tr>
            ))}
          </Table>
          <Pager total={all.data.total} limit={all.data.limit} offset={all.data.offset} onChange={setOffset} />
        </>
      )}
    </>
  );
}
