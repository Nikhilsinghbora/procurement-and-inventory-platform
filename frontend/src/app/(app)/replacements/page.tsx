"use client";

import Link from "next/link";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Badge, PageHeader, Pager, Table, td } from "@/components/ui";
import { Page, ReplacementCase } from "@/lib/api";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const TABS = [
  { key: "open", label: "Open", status: ["AWAITING_SUPPLIER", "REPLACEMENT_PENDING", "REFUND_PENDING"] },
  { key: "all", label: "All", status: [] as string[] },
];

export default function ReplacementsPage() {
  const [tab, setTab] = useState("open");
  const [offset, setOffset] = useState(0);
  const status = TABS.find((t) => t.key === tab)!.status;
  const list = useApi<Page<ReplacementCase>>("/replacement-cases", { status, limit: 50, offset });
  const today = new Date().toISOString().slice(0, 10);
  return (
    <>
      <PageHeader title="Replacements & refunds" subtitle="One case per quality rejection. Replacement-pending quantity is not stock: it is never available until it arrives and passes inspection." />
      <div className="mb-3 flex gap-1 text-sm">
        {TABS.map((t) => (
          <button key={t.key} onClick={() => { setTab(t.key); setOffset(0); }} className={`rounded-md px-3 py-1.5 ${tab === t.key ? "bg-indigo-600 text-white" : "bg-white text-slate-700 hover:bg-slate-100"}`}>{t.label}</button>
        ))}
      </div>
      <Table head={["Case", "PO", "Supplier", "Material", "Rejected", "Replaced", "Outstanding", "Resolution", "Deadline", "Status", "Opened"]} empty={list.data?.items.length === 0}>
        {list.data?.items.map((c) => (
          <tr key={c.id}>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/replacements/${c.id}`}>{c.number}</Link></td>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/purchase-orders/${c.po_id}`}>{c.po_number}</Link></td>
            <td className={td}>{c.supplier.legal_name}</td>
            <td className={td}>{c.material.code}</td>
            <td className={td}>{fmtQty(c.quantity_rejected)}</td>
            <td className={td}>{fmtQty(c.quantity_replaced)}</td>
            <td className={`${td} font-medium`}>{fmtQty(c.quantity_outstanding)}</td>
            <td className={td}>{c.resolution?.toLowerCase() ?? "—"}</td>
            <td className={td}>{c.deadline ?? "—"}{c.status === "REPLACEMENT_PENDING" && c.deadline && c.deadline < today && <Badge tone="red">overdue</Badge>}</td>
            <td className={td}><StatusBadge s={c.status} /></td>
            <td className={`${td} text-xs text-slate-500`}>{fmtDate(c.created_at)}</td>
          </tr>
        ))}
      </Table>
      {list.data && <Pager total={list.data.total} limit={list.data.limit} offset={list.data.offset} onChange={setOffset} />}
    </>
  );
}
