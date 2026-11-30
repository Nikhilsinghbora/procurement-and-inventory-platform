"use client";

import Link from "next/link";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, PageHeader, Table, td } from "@/components/ui";
import { Page, Rfq } from "@/lib/api";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const TABS: [string, string, string[]][] = [["open", "Open", ["DRAFT", "SENT"]], ["closed", "Closed", ["CLOSED", "SUPERSEDED", "CANCELLED"]], ["all", "All", []]];

export default function RfqsPage() {
  const [tab, setTab] = useState("open");
  const list = useApi<Page<Rfq>>("/rfqs", { status: TABS.find((t) => t[0] === tab)![2], limit: 200 });
  return (
    <>
      <PageHeader title="Requests for quotation" subtitle="RFQs are raised from finalised procurement requirements. Each supplier is tracked separately." />
      <div className="mb-4 flex gap-1 border-b border-slate-200">
        {TABS.map(([k, label]) => <button key={k} onClick={() => setTab(k)} className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === k ? "border-indigo-600 font-medium text-indigo-700" : "border-transparent text-slate-500"}`}>{label}</button>)}
      </div>
      <Alert>{list.error}</Alert>
      <Table head={["RFQ", "Material", "Qty", "Suppliers", "Responded", "Overdue", "Quotes due", "Status"]} empty={list.data?.items.length === 0}>
        {list.data?.items.map((r) => {
          const now = Date.now();
          const overdue = r.recipients.filter((x) => x.response_status === "AWAITING" && x.follow_up_due_at && new Date(x.follow_up_due_at).getTime() < now).length;
          return (
            <tr key={r.id}>
              <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/rfqs/${r.id}`}>{r.number}</Link></td>
              <td className={td}><span className="font-mono text-xs text-slate-500">{r.material.code}</span> {r.material.name}</td>
              <td className={td}>{fmtQty(r.quantity)} {r.material.uom}</td>
              <td className={td}>{r.recipients.length}</td>
              <td className={td}>{r.recipients.filter((x) => x.response_status === "RESPONDED").length}</td>
              <td className={`${td} ${overdue ? "font-medium text-red-700" : ""}`}>{r.status === "SENT" ? overdue : "—"}</td>
              <td className={td}>{fmtDate(r.response_due_at)}</td>
              <td className={td}><StatusBadge s={r.status} /></td>
            </tr>
          );
        })}
      </Table>
    </>
  );
}
