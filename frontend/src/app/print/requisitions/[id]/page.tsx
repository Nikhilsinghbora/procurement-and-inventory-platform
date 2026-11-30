"use client";

import { useParams } from "next/navigation";
import { useEffect } from "react";
import { Requisition } from "@/lib/api";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

/** Material Requisition / Issue Slip (FR-03) — printable, for warehouse picking. */
export default function IssueSlip() {
  const { id } = useParams<{ id: string }>();
  const { data: r, error } = useApi<Requisition>(`/requisitions/${id}`);
  useEffect(() => { if (r) setTimeout(() => window.print(), 300); }, [r]);
  if (error) return <p className="p-8 text-red-700">{error}</p>;
  if (!r) return <p className="p-8 text-slate-400">Loading…</p>;
  const row = (k: string, v: React.ReactNode) => (
    <tr><td className="w-48 border border-slate-400 px-2 py-1 font-medium">{k}</td><td className="border border-slate-400 px-2 py-1">{v}</td></tr>
  );
  return (
    <div className="mx-auto max-w-2xl bg-white p-8 text-sm text-black">
      <div className="flex items-start justify-between border-b-2 border-black pb-2">
        <div><div className="text-lg font-bold">APEX INDUSTRIAL COMPONENTS</div><div>Material Requisition / Issue Slip</div></div>
        <div className="text-right"><div className="font-mono text-lg font-bold">{r.number}</div><div>{fmtDate(r.created_at)}</div></div>
      </div>
      <table className="mt-4 w-full border-collapse">
        <tbody>
          {row("Facility / Store", `${r.facility.name} / ${r.warehouse.code} — ${r.warehouse.name}`)}
          {row("Material", <><span className="font-mono">{r.material.code}</span> — {r.material.name}</>)}
          {r.specification && row("Specification", r.specification)}
          {row("Requested", `${fmtQty(r.quantity_requested)} ${r.material.uom}`)}
          {row("Already issued", `${fmtQty(r.quantity_issued)} ${r.material.uom}`)}
          {row("Reserved — to pick now", <b>{fmtQty(r.quantity_reserved)} {r.material.uom}</b>)}
          {Number(r.quantity_short) > 0 && row("Short (with procurement)", `${fmtQty(r.quantity_short)} ${r.material.uom}`)}
          {row("Required by / priority", `${r.required_by} · ${r.priority}`)}
          {row("Requested by", r.requested_by.full_name)}
          {r.remarks && row("Remarks", r.remarks)}
        </tbody>
      </table>
      <table className="mt-6 w-full border-collapse">
        <thead><tr>{["Batch", "Bin / location", "Qty issued", "Issued by", "Received by"].map((h) => <th key={h} className="border border-slate-400 px-2 py-1 text-left">{h}</th>)}</tr></thead>
        <tbody>{[0, 1, 2].map((i) => <tr key={i}>{[0, 1, 2, 3, 4].map((j) => <td key={j} className="h-9 border border-slate-400" />)}</tr>)}</tbody>
      </table>
      <p className="mt-4 text-xs">Scan the material barcode and record the counted quantity in the system against {r.number}. A barcode scan does not verify quantity.</p>
    </div>
  );
}
