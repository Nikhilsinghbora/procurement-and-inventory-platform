"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Alert, Badge, Button, PageHeader, Pager, Select, Table, td, useAction } from "@/components/ui";
import { api, LedgerRow, newIdempotencyKey, Page, Warehouse } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

const TYPES = ["OPENING_BALANCE", "TRANSFER", "DAMAGE", "ADJUSTMENT", "REVERSAL", "GOODS_RECEIPT", "MATERIAL_ISSUE", "PRODUCTION_CONSUMPTION", "REJECTION", "REPLACEMENT_RECEIPT"];
const LIMIT = 100;

export default function LedgerPage() {
  return <Suspense><Ledger /></Suspense>;
}

function Ledger() {
  const sp = useSearchParams();
  const { can } = useAuth();
  const [warehouse, setWarehouse] = useState(sp.get("warehouse_id") ?? "");
  const [type, setType] = useState("");
  const [offset, setOffset] = useState(0);
  const materialId = sp.get("material_id") ?? "";
  const whs = useApi<Warehouse[]>("/warehouses");
  const rows = useApi<Page<LedgerRow>>("/inventory/ledger", { material_id: materialId, warehouse_id: warehouse, txn_type: type, limit: LIMIT, offset });
  const rev = useAction();

  const reverse = async (r: LedgerRow) => {
    const reason = prompt(`Reverse ${r.txn_number} (${r.txn_type})? Enter the reason:`);
    if (!reason) return;
    const ok = await rev.run(() => api(`/inventory/transactions/${r.txn_id}/reverse`, { body: { reason }, headers: { "Idempotency-Key": newIdempotencyKey() } }));
    if (ok) rows.reload();
  };

  return (
    <>
      <PageHeader title="Inventory ledger" subtitle="Immutable movement history. Mistakes are corrected with reversal or adjustment entries, never edits." />
      <div className="mb-4 flex flex-wrap gap-3">
        <Select value={warehouse} onChange={(e) => { setWarehouse(e.target.value); setOffset(0); }} className="max-w-xs">
          <option value="">All warehouses</option>
          {(whs.data ?? []).map((w) => <option key={w.id} value={w.id}>{w.code}</option>)}
        </Select>
        <Select value={type} onChange={(e) => { setType(e.target.value); setOffset(0); }} className="max-w-xs">
          <option value="">All types</option>
          {TYPES.map((t) => <option key={t}>{t}</option>)}
        </Select>
        {materialId && <a href="/inventory/ledger" className="self-center text-xs text-indigo-600">clear material filter</a>}
      </div>
      <Alert>{rows.error || rev.error}</Alert>
      <Table head={["When", "Txn", "Type", "Material", "Wh", "Status", "Batch", "Qty", "Balance", "By", "Reason / ref", ""]} empty={rows.data?.items.length === 0}>
        {rows.data?.items.map((r) => (
          <tr key={r.line_id}>
            <td className={`${td} whitespace-nowrap text-xs text-slate-500`}>{fmtDate(r.performed_at)}</td>
            <td className={`${td} font-mono text-xs`}>{r.txn_number}</td>
            <td className={td}><Badge tone={r.txn_type === "REVERSAL" ? "amber" : "slate"}>{r.txn_type}</Badge></td>
            <td className={td}><span className="font-mono text-xs">{r.material.code}</span></td>
            <td className={td}>{r.warehouse.code}</td>
            <td className={`${td} text-xs`}>{r.stock_status}</td>
            <td className={`${td} text-xs`}>{r.batch_no || "—"}</td>
            <td className={`${td} font-medium ${Number(r.quantity) < 0 ? "text-red-600" : "text-emerald-700"}`}>{Number(r.quantity) > 0 ? "+" : ""}{fmtQty(r.quantity)}</td>
            <td className={td}>{fmtQty(r.balance_after)}</td>
            <td className={`${td} text-xs`}>{r.performed_by}</td>
            <td className={`${td} max-w-xs text-xs text-slate-600`}>{r.reason}{r.reference_id && <div className="text-slate-400">{r.reference_type}: {r.reference_id}</div>}</td>
            <td className={td}>
              {can("inventory.adjust") && !["REVERSAL", "OPENING_BALANCE"].includes(r.txn_type) && (
                <Button variant="secondary" className="!px-2 !py-0.5 text-xs" disabled={rev.busy} onClick={() => reverse(r)}>Reverse</Button>
              )}
            </td>
          </tr>
        ))}
      </Table>
      {rows.data && <Pager total={rows.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
    </>
  );
}
