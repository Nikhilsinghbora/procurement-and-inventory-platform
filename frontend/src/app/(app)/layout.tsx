"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Logo } from "@/components/AuthShell";
import { NotificationBell } from "@/components/NotificationBell";
import { useAuth } from "@/lib/auth";

const NAV: { href: string; label: string; perm: string; section: string }[] = [
  { href: "/", label: "Dashboard", perm: "inventory.read", section: "Overview" },
  { href: "/reports", label: "Reports", perm: "inventory.read|procurement.read|suppliers.read|invoices.read", section: "Overview" },
  { href: "/inventory", label: "Stock", perm: "inventory.read", section: "Inventory" },
  { href: "/inventory/ledger", label: "Ledger", perm: "inventory.read", section: "Inventory" },
  { href: "/inventory/movements", label: "Movements", perm: "inventory.read", section: "Inventory" },
  { href: "/opening-stock", label: "Opening stock", perm: "inventory.read", section: "Inventory" },
  { href: "/requisitions", label: "Requisitions", perm: "requisitions.create|requisitions.read_all", section: "Demand" },
  { href: "/procurement", label: "Requirements & shortages", perm: "procurement.read", section: "Procurement" },
  { href: "/rfqs", label: "RFQs", perm: "procurement.read", section: "Procurement" },
  { href: "/inbox", label: "Supplier inbox", perm: "suppliers.read", section: "Procurement" },
  { href: "/quotations", label: "Quotations", perm: "procurement.read", section: "Purchasing" },
  { href: "/approvals", label: "Approvals", perm: "purchase.approve_l1|purchase.approve_l2|purchase.propose", section: "Purchasing" },
  { href: "/purchase-orders", label: "Purchase orders", perm: "po.read", section: "Purchasing" },
  { href: "/receipts", label: "Goods receipts & QC", perm: "po.read", section: "Receiving" },
  { href: "/replacements", label: "Replacements & refunds", perm: "po.read", section: "Receiving" },
  { href: "/invoices", label: "Invoices", perm: "invoices.read", section: "Finance" },
  { href: "/credit-notes", label: "Credit notes", perm: "invoices.read", section: "Finance" },
  { href: "/suppliers", label: "Suppliers", perm: "suppliers.read", section: "Master data" },
  { href: "/materials", label: "Materials", perm: "materials.read", section: "Master data" },
  { href: "/admin/org", label: "Facilities & warehouses", perm: "org.read", section: "Master data" },
  { href: "/admin/users", label: "Users & roles", perm: "users.read", section: "Administration" },
  { href: "/admin/settings", label: "Settings", perm: "users.read", section: "Administration" },
  { href: "/audit", label: "Audit log", perm: "audit.read", section: "Administration" },
];

const initials = (name: string) => name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("");

function UserMenu() {
  const { me, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const close = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  if (!me) return null;
  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen(!open)} aria-expanded={open} aria-haspopup="menu" className="flex items-center gap-2.5 rounded-lg px-1.5 py-1 text-left hover:bg-slate-50">
        <span aria-hidden="true" className="flex h-9 w-9 items-center justify-center rounded-full bg-brand-100 text-[13px] font-bold text-brand-700">{initials(me.full_name)}</span>
        <span className="hidden flex-col sm:flex">
          <span className="text-sm font-semibold leading-tight text-ink">{me.full_name}</span>
          <span className="text-xs leading-tight text-slate-500">{me.roles.map((r) => r.name).join(", ")}</span>
        </span>
      </button>
      {open && (
        <div role="menu" className="absolute right-0 z-40 mt-2 w-56 overflow-hidden rounded-xl border border-slate-200 bg-white py-1 shadow-xl">
          <div className="border-b border-slate-100 px-4 py-2.5 text-xs text-slate-500">{me.email}</div>
          <Link role="menuitem" href="/change-password" onClick={() => setOpen(false)} className="block px-4 py-2.5 text-sm text-ink hover:bg-slate-50">Change password</Link>
          <button role="menuitem" onClick={logout} className="block w-full px-4 py-2.5 text-left text-sm text-ink hover:bg-slate-50">Sign out</button>
        </div>
      )}
    </div>
  );
}

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const { me, loading, can } = useAuth();
  const router = useRouter();
  const path = usePathname();
  const [navOpen, setNavOpen] = useState(false);

  useEffect(() => {
    if (!loading && !me) router.replace("/login");
    else if (me?.must_change_password) router.replace("/change-password");
  }, [loading, me, router]);
  useEffect(() => setNavOpen(false), [path]);

  if (loading || !me || me.must_change_password) return <div className="p-8 text-slate-500">Loading…</div>;

  const items = NAV.filter((n) => n.perm.split("|").some((p) => can(p)));
  const sections = [...new Set(items.map((i) => i.section))];
  const active = (href: string) => (href === "/" ? path === "/" : path === href || (path.startsWith(href + "/") && !items.some((i) => i.href !== href && path.startsWith(i.href) && i.href.length > href.length)));

  return (
    <div className="flex min-h-screen">
      <aside className={`${navOpen ? "fixed inset-y-0 left-0 z-50 flex" : "hidden"} w-64 shrink-0 flex-col overflow-y-auto bg-ink lg:sticky lg:top-0 lg:flex lg:h-screen print:hidden`}>
        <div className="flex items-center justify-between px-5 py-5">
          <Link href="/" aria-label="Apex home"><Logo light /></Link>
          <button onClick={() => setNavOpen(false)} className="rounded-md p-1.5 text-slate-400 hover:text-white lg:hidden" aria-label="Close menu">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
          </button>
        </div>
        <nav aria-label="Main" className="space-y-5 px-3 pb-6">
          {sections.map((s) => (
            <div key={s}>
              <div className="px-2.5 pb-1.5 text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-400">{s}</div>
              {items.filter((i) => i.section === s).map((i) => (
                <Link
                  key={i.href}
                  href={i.href}
                  aria-current={active(i.href) ? "page" : undefined}
                  className={`flex min-h-9 items-center rounded-lg px-2.5 text-sm ${active(i.href) ? "bg-[#23423D] font-semibold text-white" : "text-slate-300 hover:bg-white/5 hover:text-white"}`}
                >
                  {i.label}
                </Link>
              ))}
            </div>
          ))}
        </nav>
      </aside>
      {navOpen && <div className="fixed inset-0 z-40 bg-slate-900/50 lg:hidden" onClick={() => setNavOpen(false)} aria-hidden="true" />}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex items-center justify-between gap-4 border-b border-slate-200 bg-white px-4 py-3 sm:px-8 print:hidden">
          <button onClick={() => setNavOpen(true)} className="flex h-10 w-10 items-center justify-center rounded-lg border border-slate-200 lg:hidden" aria-label="Open menu">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16" /></svg>
          </button>
          <div className="ml-auto flex items-center gap-3">
            <NotificationBell />
            <UserMenu />
          </div>
        </header>
        <main className="mx-auto w-full max-w-[1320px] flex-1 px-4 py-7 sm:px-8">{children}</main>
      </div>
    </div>
  );
}
