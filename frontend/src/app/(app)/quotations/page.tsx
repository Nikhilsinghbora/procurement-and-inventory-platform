"use client";

import Link from "next/link";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { Badge, PageHeader, Pager, Table, td } from "@/components/ui";
import { inr, Page, Quotation } from "@/lib/api";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const TABS: { key: string; label: string; status: string[] }[] = [
  { key: "review", label: "Needs review", status: ["EXTRACTING", "NEEDS_REVIEW"] },
  { key: "valid", label: "Validated", status: ["VALIDATED"] },
  { key: "all", label: "All", status: [] },
];

export default function QuotationsPage() {
  const [tab, setTab] = useState("review");
  const [offset, setOffset] = useState(0);
  const status = TABS.find((t) => t.key === tab)!.status;
  const q = useApi<Page<Quotation>>("/quotations", { status, limit: 50, offset });
  return (
    <>
      <PageHeader title="Quotations" subtitle="Supplier quotations read from emails, WhatsApp and attachments. Nothing is used for purchasing until a person validates it." />
      <div className="mb-3 flex gap-1 text-sm">
        {TABS.map((t) => (
          <button key={t.key} onClick={() => { setTab(t.key); setOffset(0); }} className={`rounded-md px-3 py-1.5 ${tab === t.key ? "bg-indigo-600 text-white" : "bg-white text-slate-700 hover:bg-slate-100"}`}>{t.label}</button>
        ))}
      </div>
      <Table head={["Quotation", "Supplier", "Requirement", "Unit price", "Qty offered", "Valid until", "Checks", "Status", "Received"]} empty={q.data?.items.length === 0}>
        {q.data?.items.map((x) => {
          const it = x.items[0];
          const errors = x.flags.filter((f) => f.severity === "error").length;
          const warnings = x.flags.filter((f) => f.severity === "warning").length;
          return (
            <tr key={x.id}>
              <td className={td}><Link className="font-mono text-xs text-indigo-700" href={`/quotations/${x.id}`}>{x.number}</Link>{x.revision_no > 1 && <Badge tone="amber">rev {x.revision_no}</Badge>}</td>
              <td className={td}>{x.supplier.legal_name}<div className="text-xs text-slate-400">{x.supplier.code}</div></td>
              <td className={td}><Link className="text-xs text-indigo-700" href={`/procurement/requirements/${x.requirement_id}`}>#{x.requirement_id}</Link></td>
              <td className={td}>{x.declined ? <Badge tone="red">declined</Badge> : inr(it?.unit_price)}</td>
              <td className={td}>{fmtQty(it?.quantity_offered)}</td>
              <td className={td}>{x.valid_until ?? "—"}</td>
              <td className={td}>
                {errors > 0 && <Badge tone="red">{errors} blocking</Badge>} {warnings > 0 && <Badge tone="amber">{warnings} to check</Badge>}
                {errors + warnings === 0 && <span className="text-xs text-slate-400">ok</span>}
                <div className="text-xs text-slate-400">{x.extraction_method === "AI" ? "AI-read" : "manual"}</div>
              </td>
              <td className={td}><StatusBadge s={x.status} />{x.after_confirmation && <Badge tone="red">after PO</Badge>}</td>
              <td className={`${td} text-xs text-slate-500`}>{fmtDate(x.created_at)}</td>
            </tr>
          );
        })}
      </Table>
      {q.data && <Pager total={q.data.total} limit={q.data.limit} offset={q.data.offset} onChange={setOffset} />}
    </>
  );
}
