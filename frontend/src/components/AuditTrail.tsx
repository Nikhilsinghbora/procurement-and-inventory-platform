"use client";

import { AuditEntry } from "@/lib/api";
import { fmtDate } from "@/lib/hooks";

function diff(before: Record<string, unknown> | null, after: Record<string, unknown> | null) {
  if (!before) return after ? Object.entries(after).map(([k, v]) => ({ k, from: undefined, to: v })) : [];
  const keys = new Set([...Object.keys(before), ...Object.keys(after ?? {})]);
  return [...keys]
    .filter((k) => JSON.stringify(before[k]) !== JSON.stringify(after?.[k]))
    .map((k) => ({ k, from: before[k], to: after?.[k] }));
}

const show = (v: unknown) => (v === undefined ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

export function AuditTrail({ entries }: { entries: AuditEntry[] }) {
  if (entries.length === 0) return <p className="text-sm text-slate-400">No history.</p>;
  return (
    <ol className="space-y-2">
      {entries.map((e) => (
        <li key={e.id} className="rounded-md border border-slate-200 bg-white p-3 text-sm">
          <div className="flex flex-wrap justify-between gap-2">
            <span><span className="font-medium">{e.action}</span> <span className="text-slate-500">by {e.actor_name ?? "system"}</span></span>
            <span className="text-xs text-slate-400">{fmtDate(e.occurred_at)}</span>
          </div>
          {e.reason && <div className="mt-1 text-slate-600">Reason: {e.reason}</div>}
          <ul className="mt-1 space-y-0.5 font-mono text-xs text-slate-600">
            {diff(e.before, e.after).map((d) => (
              <li key={d.k}>
                {d.k}: {d.from !== undefined && <span className="text-red-600 line-through">{show(d.from)}</span>} <span className="text-emerald-700">{show(d.to)}</span>
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ol>
  );
}
