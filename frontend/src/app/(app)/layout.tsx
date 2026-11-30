"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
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

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const { me, loading, can, logout } = useAuth();
  const router = useRouter();
  const path = usePathname();

  useEffect(() => {
    if (!loading && !me) router.replace("/login");
  }, [loading, me, router]);

  if (loading || !me) return <div className="p-8 text-slate-400">Loading…</div>;

  const items = NAV.filter((n) => n.perm.split("|").some((p) => can(p)));
  const sections = [...new Set(items.map((i) => i.section))];
  const active = (href: string) => (href === "/" ? path === "/" : path === href || (path.startsWith(href + "/") && !items.some((i) => i.href !== href && path.startsWith(i.href) && i.href.length > href.length)));

  return (
    <div className="flex min-h-screen">
      <aside className="w-60 shrink-0 border-r border-slate-200 bg-white print:hidden">
        <div className="border-b border-slate-200 px-4 py-4">
          <div className="text-sm font-semibold text-indigo-700">APEX</div>
          <div className="text-xs text-slate-500">Procurement & Supply Chain</div>
        </div>
        <nav className="space-y-4 p-3">
          {sections.map((s) => (
            <div key={s}>
              <div className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">{s}</div>
              {items.filter((i) => i.section === s).map((i) => (
                <Link key={i.href} href={i.href} className={`block rounded-md px-2 py-1.5 text-sm ${active(i.href) ? "bg-indigo-50 font-medium text-indigo-700" : "text-slate-700 hover:bg-slate-50"}`}>
                  {i.label}
                </Link>
              ))}
            </div>
          ))}
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-end gap-4 border-b border-slate-200 bg-white px-6 py-2.5 text-sm print:hidden">
          <NotificationBell />
          <span className="text-slate-600">{me.full_name} · <span className="text-slate-400">{me.roles.map((r) => r.name).join(", ")}</span></span>
          <button onClick={logout} className="text-slate-500 hover:text-slate-800">Sign out</button>
        </header>
        <main className="flex-1 p-6">{children}</main>
      </div>
    </div>
  );
}
