"use client";

import Link from "next/link";
import { useState } from "react";
import { Alert, Input, PageHeader, Select, Table, td } from "@/components/ui";
import { SummaryRow, Warehouse } from "@/lib/api";
import { fmtQty, useApi } from "@/lib/hooks";

export default function StockPage() {
  const [warehouse, setWarehouse] = useState("");
  const [q, setQ] = useState("");
  const whs = useApi<Warehouse[]>("/warehouses");
  const rows = useApi<SummaryRow[]>("/inventory/summary", { warehouse_id: warehouse, q });

  return (
    <>
      <PageHeader title="Stock on hand" subtitle="Only USABLE stock can be issued. Quarantined, rejected and damaged quantities are never counted as available." />
      <div className="mb-4 flex flex-wrap gap-3">
        <Input placeholder="Filter material…" value={q} onChange={(e) => setQ(e.target.value)} className="max-w-xs" />
        <Select value={warehouse} onChange={(e) => setWarehouse(e.target.value)} className="max-w-xs">
          <option value="">All warehouses</option>
          {(whs.data ?? []).map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name}</option>)}
        </Select>
      </div>
      <Alert>{rows.error}</Alert>
      <Table head={["Material", "Warehouse", "Usable", "Quarantine", "Rejected", "Damaged", ""]} empty={rows.data?.length === 0}>
        {rows.data?.map((r) => (
          <tr key={`${r.material.id}-${r.warehouse.id}`} className="hover:bg-slate-50">
            <td className={td}><Link href={`/materials/${r.material.id}`} className="hover:underline"><span className="font-mono text-xs text-slate-500">{r.material.code}</span> {r.material.name}</Link></td>
            <td className={td}>{r.warehouse.code}</td>
            <td className={`${td} font-semibold`}>{fmtQty(r.usable)} <span className="text-xs font-normal text-slate-400">{r.material.uom}</span></td>
            <td className={`${td} text-amber-700`}>{Number(r.quarantine) ? fmtQty(r.quarantine) : ""}</td>
            <td className={`${td} text-red-700`}>{Number(r.rejected) ? fmtQty(r.rejected) : ""}</td>
            <td className={`${td} text-red-700`}>{Number(r.damaged) ? fmtQty(r.damaged) : ""}</td>
            <td className={td}><Link className="text-xs text-indigo-600" href={`/inventory/ledger?material_id=${r.material.id}&warehouse_id=${r.warehouse.id}`}>ledger →</Link></td>
          </tr>
        ))}
      </Table>
    </>
  );
}
