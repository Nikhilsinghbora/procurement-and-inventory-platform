"use client";

import Link from "next/link";
import { useState } from "react";
import { StatusBadge } from "@/components/StatusBadge";
import { PageHeader, Pager, Table, td } from "@/components/ui";
import { CreditNoteT, inr, Page } from "@/lib/api";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

export default function CreditNotesPage() {
  const [pending, setPending] = useState(true);
  const [offset, setOffset] = useState(0);
  const list = useApi<Page<CreditNoteT>>("/credit-notes", { status: pending ? ["REQUESTED", "RECEIVED"] : [], limit: 50, offset });
  return (
    <>
      <PageHeader title="Credit notes" subtitle="Requested for rejected quantity the supplier will not replace; verified when the supplier's credit note matches." />
      <div className="mb-3 flex gap-1 text-sm">
        {[["Pending", true], ["All", false]].map(([l, v]) => (
          <button key={String(l)} onClick={() => { setPending(v as boolean); setOffset(0); }} className={`rounded-md px-3 py-1.5 ${pending === v ? "bg-indigo-600 text-white" : "bg-white text-slate-700 hover:bg-slate-100"}`}>{l}</button>
        ))}
      </div>
      <Table head={["Credit note", "Supplier", "Invoice", "Line", "Qty", "Requested", "Received", "Supplier no.", "Status", "Requested at"]} empty={list.data?.items.length === 0}>
        {list.data?.items.map((c) => (
          <tr key={c.id}>
            <td className={`${td} font-mono text-xs`}>{c.number}</td>
            <td className={td}>{c.supplier.legal_name}</td>
            <td className={td}><Link className="text-xs text-indigo-700" href={`/invoices/${c.invoice_id}`}>open invoice</Link></td>
            <td className={td}>{c.po_line_no}</td>
            <td className={td}>{fmtQty(c.quantity)}</td>
            <td className={td}>{inr(c.amount_requested)}</td>
            <td className={td}>{inr(c.amount_received)}</td>
            <td className={td}>{c.supplier_credit_note_no ?? "—"}</td>
            <td className={td}><StatusBadge s={c.status} /></td>
            <td className={`${td} text-xs text-slate-500`}>{fmtDate(c.requested_at)}</td>
          </tr>
        ))}
      </Table>
      {list.data && <Pager total={list.data.total} limit={list.data.limit} offset={list.data.offset} onChange={setOffset} />}
    </>
  );
}
