"use client";

import Link from "next/link";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Card, PageHeader, Table, td } from "@/components/ui";
import { Page, Requirement, Shortage } from "@/lib/api";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const TABS: [string, string, string[]][] = [
  ["active", "Active", ["COLLECTING", "FINALISED", "RFQ_IN_PROGRESS"]],
  ["collecting", "Collecting", ["COLLECTING"]],
  ["ready", "Ready for RFQ", ["FINALISED"]],
  ["rfq", "RFQ in progress", ["RFQ_IN_PROGRESS"]],
  ["closed", "Ordered / cancelled", ["ORDERED", "CANCELLED"]],
];

export default function ProcurementPage() {
  const [tab, setTab] = useState("active");
  const statuses = TABS.find((t) => t[0] === tab)![2];
  const reqs = useApi<Page<Requirement>>("/requirements", { status: statuses, limit: 200 });
  const waiting = useApi<Page<Shortage>>("/shortages", { unlinked: true, limit: 200 });
  const open = useApi<Page<Shortage>>("/shortages", { status: "OPEN", limit: 200 });

  return (
    <>
      <PageHeader title="Procurement requirements" subtitle="Shortages for the same material are consolidated during the demand-collection window, then finalised for RFQ." />
      {waiting.data && waiting.data.total > 0 && (
        <Card className="mb-4 border-amber-300 bg-amber-50">
          <div className="mb-2 text-sm font-medium text-amber-900">{waiting.data.total} shortage(s) arrived after their requirement was finalised — reopen the requirement to include them</div>
          <ul className="space-y-1 text-sm">
            {waiting.data.items.map((s) => (
              <li key={s.id}>
                <span className="font-mono text-xs">{s.number}</span> {s.material.code} — short {fmtQty(s.quantity_short)} {s.material.uom} (<Link className="text-indigo-700" href={`/requisitions/${s.requisition_id}`}>{s.requisition_number}</Link>, {s.facility_code})
              </li>
            ))}
          </ul>
        </Card>
      )}
      <div className="mb-4 flex gap-1 border-b border-slate-200">
        {TABS.map(([k, label]) => (
          <button key={k} onClick={() => setTab(k)} className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === k ? "border-indigo-600 font-medium text-indigo-700" : "border-transparent text-slate-500"}`}>{label}</button>
        ))}
      </div>
      <Alert>{reqs.error}</Alert>
      <Table head={["Requirement", "Material", "Requisitions", "Shortage", "To procure", "Window closes", "RFQ", "Status"]} empty={reqs.data?.items.length === 0}>
        {reqs.data?.items.map((r) => (
          <tr key={r.id}>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/procurement/requirements/${r.id}`}>{r.number}</Link> <span className="text-xs text-slate-400">v{r.version}</span></td>
            <td className={td}><span className="font-mono text-xs text-slate-500">{r.material.code}</span> {r.material.name}</td>
            <td className={td}>{r.line_count}{Number(r.waiting_demand) > 0 && <span className="ml-1 text-xs text-amber-700">+{fmtQty(r.waiting_demand)} waiting</span>}</td>
            <td className={td}>{fmtQty(r.shortage_quantity)} {r.material.uom}</td>
            <td className={`${td} font-medium`}>{fmtQty(r.procurement_quantity)}{r.adjusted_quantity !== null && <span className="ml-1 text-xs text-slate-400">(adjusted)</span>}</td>
            <td className={td}>{r.status === "COLLECTING" ? fmtDate(r.window_closes_at) : "—"}</td>
            <td className={td}>{r.latest_rfq_number ? <Link className="text-indigo-700" href={`/rfqs/${r.latest_rfq_id}`}>{r.latest_rfq_number}</Link> : "—"}{r.rfq_revision_needed && <span className="ml-1 text-xs text-red-700">revise</span>}</td>
            <td className={td}><StatusBadge s={r.status} /></td>
          </tr>
        ))}
      </Table>

      <h2 className="mb-2 mt-8 text-sm font-semibold uppercase tracking-wide text-slate-500">Open shortage tickets</h2>
      <Table head={["Ticket", "Material", "Requisition", "Plant", "Requested", "Available then", "Short now", "Requirement"]} empty={open.data?.items.length === 0}>
        {open.data?.items.map((s) => (
          <tr key={s.id}>
            <td className={`${td} font-mono text-xs`}>{s.number}</td>
            <td className={td}>{s.material.code}</td>
            <td className={td}><Link className="text-indigo-700" href={`/requisitions/${s.requisition_id}`}>{s.requisition_number}</Link></td>
            <td className={td}>{s.facility_code}</td>
            <td className={td}>{fmtQty(s.quantity_requested)}</td>
            <td className={td}>{fmtQty(s.available_at_creation)}</td>
            <td className={`${td} font-medium text-red-700`}>{fmtQty(s.quantity_short)} {s.material.uom}</td>
            <td className={td}>{s.requirement_number ? <Link className="text-indigo-700" href={`/procurement/requirements/${s.requirement_id}`}>{s.requirement_number}</Link> : <span className="text-amber-700">waiting</span>}</td>
          </tr>
        ))}
      </Table>
    </>
  );
}
