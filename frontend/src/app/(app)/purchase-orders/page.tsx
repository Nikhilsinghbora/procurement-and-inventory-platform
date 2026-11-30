"use client";

import Link from "next/link";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Badge, PageHeader, Pager, Table, td } from "@/components/ui";
import { inr, Page, Po } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";

const TABS = [
  { key: "open", label: "Open", status: ["ISSUED", "SENT"] },
  { key: "tosend", label: "To send", status: ["ISSUED"] },
  { key: "all", label: "All", status: [] as string[] },
];

export default function PurchaseOrdersPage() {
  const [tab, setTab] = useState("open");
  const [offset, setOffset] = useState(0);
  const status = TABS.find((t) => t.key === tab)!.status;
  const pos = useApi<Page<Po>>("/purchase-orders", { status, limit: 50, offset });
  return (
    <>
      <PageHeader title="Purchase orders" subtitle="Generated only after approval. Confirmed terms are locked; changes go through a formal, approved amendment." />
      <div className="mb-3 flex gap-1 text-sm">
        {TABS.map((t) => (
          <button key={t.key} onClick={() => { setTab(t.key); setOffset(0); }} className={`rounded-md px-3 py-1.5 ${tab === t.key ? "bg-indigo-600 text-white" : "bg-white text-slate-700 hover:bg-slate-100"}`}>{t.label}</button>
        ))}
      </div>
      <Table head={["PO", "Supplier", "Material", "Requirement", "Total", "Rev", "Sent", "Status", "Created"]} empty={pos.data?.items.length === 0}>
        {pos.data?.items.map((p) => (
          <tr key={p.id}>
            <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/purchase-orders/${p.id}`}>{p.number}</Link></td>
            <td className={td}>{p.supplier.legal_name}<div className="text-xs text-slate-400">{p.supplier.code}</div></td>
            <td className={td}>{p.material?.code} {p.material?.name}</td>
            <td className={td}><Link className="text-xs text-indigo-700" href={`/procurement/requirements/${p.requirement_id}`}>{p.requirement_number}</Link></td>
            <td className={`${td} font-medium`}>{inr(p.total)}</td>
            <td className={td}>{p.current_revision > 1 ? <Badge tone="amber">rev {p.current_revision}</Badge> : "1"}</td>
            <td className={`${td} text-xs`}>{p.send_status ? <StatusBadge s={p.send_status} /> : "—"}<div className="text-slate-400">{p.sent_at ? fmtDate(p.sent_at) : ""}</div></td>
            <td className={td}><StatusBadge s={p.status} /></td>
            <td className={`${td} text-xs text-slate-500`}>{fmtDate(p.created_at)}</td>
          </tr>
        ))}
      </Table>
      {pos.data && <Pager total={pos.data.total} limit={pos.data.limit} offset={pos.data.offset} onChange={setOffset} />}
    </>
  );
}
