"use client";

import { useParams } from "next/navigation";
import { useEffect } from "react";
import { inr, PoDetail } from "@/lib/api";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

/** Purchase order — printable copy of the current, locked revision. */
export default function PrintPo() {
  const { id } = useParams<{ id: string }>();
  const { data: p, error } = useApi<PoDetail>(`/purchase-orders/${id}`);
  useEffect(() => { if (p) setTimeout(() => window.print(), 300); }, [p]);
  if (error) return <p className="p-8 text-red-700">{error}</p>;
  if (!p) return <p className="p-8 text-slate-400">Loading…</p>;
  const rev = p.revisions.find((r) => r.revision === p.current_revision)!;
  const cell = "border border-slate-400 px-2 py-1";
  return (
    <div className="mx-auto max-w-3xl bg-white p-8 text-sm text-black">
      <div className="flex items-start justify-between border-b-2 border-black pb-2">
        <div><div className="text-lg font-bold">APEX INDUSTRIAL COMPONENTS PVT. LTD.</div><div>Purchase Order{rev.revision > 1 ? ` — Amendment ${rev.revision - 1}` : ""}</div></div>
        <div className="text-right"><div className="font-mono text-lg font-bold">{p.number}</div><div>Revision {rev.revision} · {fmtDate(rev.created_at)}</div>{p.status === "CANCELLED" && <div className="font-bold text-red-700">CANCELLED</div>}</div>
      </div>
      <div className="mt-4 grid grid-cols-2 gap-4">
        <div><div className="text-xs uppercase text-slate-500">Supplier</div><div className="font-medium">{p.supplier.legal_name}</div><div>{p.supplier.code}</div></div>
        <div><div className="text-xs uppercase text-slate-500">Deliver to</div><div>{rev.delivery_location ?? "Apex Industrial Components"}</div><div>By {rev.delivery_date ?? "as quoted"}</div></div>
      </div>
      <table className="mt-4 w-full border-collapse">
        <thead><tr>{["#", "Material", "Qty", "Unit price", "GST", "Amount"].map((h) => <th key={h} className={`${cell} text-left`}>{h}</th>)}</tr></thead>
        <tbody>
          {rev.items.map((i) => (
            <tr key={i.id}>
              <td className={cell}>{i.line_no}</td>
              <td className={cell}><span className="font-mono">{i.material.code}</span> — {i.description ?? i.material.name}</td>
              <td className={cell}>{fmtQty(i.quantity)} {i.uom}</td>
              <td className={cell}>{inr(i.unit_price)}</td>
              <td className={cell}>{fmtQty(i.tax_percent)}%</td>
              <td className={`${cell} text-right`}>{inr(i.line_subtotal)}</td>
            </tr>
          ))}
          <tr><td className={cell} colSpan={5}>Subtotal</td><td className={`${cell} text-right`}>{inr(rev.subtotal)}</td></tr>
          <tr><td className={cell} colSpan={5}>GST</td><td className={`${cell} text-right`}>{inr(rev.tax_total)}</td></tr>
          <tr><td className={cell} colSpan={5}>Freight</td><td className={`${cell} text-right`}>{inr(rev.freight)}</td></tr>
          <tr><td className={`${cell} font-bold`} colSpan={5}>Total ({rev.currency})</td><td className={`${cell} text-right font-bold`}>{inr(rev.total)}</td></tr>
        </tbody>
      </table>
      <div className="mt-4 space-y-1">
        <div><b>Payment terms:</b> {rev.payment_terms ?? "as agreed"}</div>
        {rev.revision > 1 && <div><b>Amendment:</b> {rev.reason}</div>}
        <p className="mt-3 text-xs">These terms are confirmed and locked. Any change requires a written amendment issued by Apex. Please acknowledge quoting the PO number. Terms reference #{rev.terms_hash.slice(0, 16)}.</p>
      </div>
      <div className="mt-12 grid grid-cols-2 gap-8 text-xs">
        <div className="border-t border-black pt-1">For Apex Industrial Components — Procurement</div>
        <div className="border-t border-black pt-1">Supplier acknowledgement</div>
      </div>
    </div>
  );
}
