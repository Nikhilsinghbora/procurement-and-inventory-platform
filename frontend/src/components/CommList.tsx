"use client";

import { useState } from "react";
import { Communication, downloadAttachment } from "@/lib/api";
import { fmtDate } from "@/lib/hooks";
import { StatusBadge } from "./StatusBadge";

export function CommList({ items, actions }: { items: Communication[]; actions?: (c: Communication) => React.ReactNode }) {
  const [open, setOpen] = useState<number | null>(null);
  if (items.length === 0) return <p className="text-sm text-slate-400">No messages yet.</p>;
  return (
    <ol className="space-y-2">
      {items.map((c) => (
        <li key={c.id} className={`rounded-md border bg-white p-3 text-sm ${c.direction === "INBOUND" ? "border-l-4 border-l-emerald-400" : "border-l-4 border-l-indigo-300"} border-slate-200`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-semibold uppercase text-slate-500">{c.direction === "INBOUND" ? "⬅ in" : "➡ out"} · {c.channel} · {c.kind.replaceAll("_", " ").toLowerCase()}</span>
              {c.direction === "INBOUND" && <StatusBadge s={c.identity_status} />}
              <span>{c.supplier ? c.supplier.legal_name : <i className="text-slate-500">unattributed</i>}</span>
              <span className="text-xs text-slate-400">{c.direction === "INBOUND" ? c.sender : c.recipient}</span>
            </span>
            <span className="text-xs text-slate-400">{fmtDate(c.occurred_at)}</span>
          </div>
          {c.subject && <div className="mt-1 font-medium">{c.subject}</div>}
          {c.body && (
            <pre className={`mt-1 whitespace-pre-wrap font-sans text-slate-700 ${open === c.id ? "" : "line-clamp-3"}`} onClick={() => setOpen(open === c.id ? null : c.id)}>{c.body}</pre>
          )}
          {c.identity_note && c.direction === "INBOUND" && <div className="mt-1 text-xs text-slate-500">Identity: {c.identity_note}</div>}
          {c.attachments.length > 0 && (
            <div className="mt-1 flex flex-wrap gap-2">
              {c.attachments.map((a) => <button key={a.id} onClick={() => downloadAttachment(a)} className="rounded bg-slate-100 px-2 py-0.5 text-xs text-indigo-700">📎 {a.filename} ({Math.ceil(a.size_bytes / 1024)} KB)</button>)}
            </div>
          )}
          {actions && <div className="mt-2">{actions(c)}</div>}
        </li>
      ))}
    </ol>
  );
}
