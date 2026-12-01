"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api, NotificationItem } from "@/lib/api";
import { fmtDate } from "@/lib/hooks";

type Resp = { unread: number; items: NotificationItem[] };

export function NotificationBell() {
  const [data, setData] = useState<Resp | null>(null);
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  const load = () => api<Resp>("/notifications", { params: { limit: 20 } }).then(setData).catch(() => {});
  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    const close = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => { clearInterval(t); document.removeEventListener("mousedown", close); };
  }, []);

  const markAll = async () => { await api("/notifications/read", { method: "POST" }); load(); };

  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen(!open)} className="relative flex h-10 w-10 items-center justify-center rounded-lg border border-slate-200 bg-white text-ink hover:bg-slate-50" aria-label={data && data.unread > 0 ? `Notifications, ${data.unread} unread` : "Notifications"} aria-expanded={open}>
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 1 1 12 0c0 7 3 8 3 8H3s3-1 3-8" /><path d="M10 20a2 2 0 0 0 4 0" /></svg>
        {data && data.unread > 0 && <span className="absolute -right-1.5 -top-1.5 min-w-5 rounded-full bg-red-700 px-1.5 text-center text-[11px] font-semibold leading-5 text-white">{data.unread}</span>}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-96 max-w-[calc(100vw-2rem)] rounded-xl border border-slate-200 bg-white shadow-xl">
          <div className="flex items-center justify-between border-b border-slate-100 px-3 py-2">
            <span className="text-sm font-medium">Notifications</span>
            <button className="text-xs text-brand-600" onClick={markAll}>Mark all read</button>
          </div>
          <ul className="max-h-96 divide-y divide-slate-100 overflow-y-auto">
            {data?.items.map((n) => (
              <li key={n.id} className={n.read_at ? "" : "bg-brand-50/50"}>
                <Link href={n.link ?? "#"} onClick={() => { setOpen(false); api("/notifications/read", { method: "POST", params: { ids: n.id } }).catch(() => {}); }} className="block px-3 py-2 hover:bg-slate-50">
                  <div className="text-sm">{n.title}</div>
                  {n.body && <div className="mt-0.5 line-clamp-2 text-xs text-slate-500">{n.body}</div>}
                  <div className="mt-0.5 text-[11px] text-slate-400">{fmtDate(n.created_at)}</div>
                </Link>
              </li>
            ))}
            {data?.items.length === 0 && <li className="px-3 py-6 text-center text-sm text-slate-400">Nothing yet</li>}
          </ul>
        </div>
      )}
    </div>
  );
}
