"use client";

import Link from "next/link";
import { Card, PageHeader } from "@/components/ui";
import { Communication, OpeningEntry, Page, Po, Quotation, Requirement, Requisition, Shortage, SummaryRow } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtQty, useApi } from "@/lib/hooks";

export default function Dashboard() {
  const { me, can } = useAuth();
  const myReqs = useApi<Page<Requisition>>(can("requisitions.create") ? "/requisitions" : null, { scope: "mine", status: ["PENDING_APPROVAL", "APPROVED", "PARTIALLY_ISSUED"], limit: 1 });
  const toIssue = useApi<Page<Requisition>>(can("requisitions.issue") ? "/requisitions" : null, { to_issue: true, limit: 1 });
  const approvals = useApi<Page<Requisition>>(can("requisitions.approve") ? "/requisitions" : null, { status: "PENDING_APPROVAL", limit: 1 });
  const shortages = useApi<Page<Shortage>>(can("procurement.read") ? "/shortages" : null, { status: "OPEN", limit: 1 });
  const reqs = useApi<Page<Requirement>>(can("procurement.read") ? "/requirements" : null, { status: ["FINALISED"], limit: 1 });
  const inbox = useApi<Page<Communication>>(can("suppliers.verify_contacts") ? "/communications" : null, { needs_verification: true, limit: 1 });
  const toReview = useApi<Page<Quotation>>(can("quotations.manage") ? "/quotations" : null, { status: ["NEEDS_REVIEW"], limit: 1 });
  const canApprove = can("purchase.approve_l1") || can("purchase.approve_l2");
  const myApprovals = useApi<{ proposals: unknown[]; amendments: unknown[] }>(canApprove ? "/approvals/pending" : null);
  const poToSend = useApi<Page<Po>>(can("po.manage") ? "/purchase-orders" : null, { status: ["ISSUED"], limit: 1 });
  const openPos = useApi<Page<Po>>(can("po.read") && !can("po.manage") ? "/purchase-orders" : null, { status: ["ISSUED", "SENT"], limit: 1 });
  const toInspect = useApi<Page<unknown>>(can("quality.inspect") ? "/receipts" : null, { status: ["PENDING_INSPECTION"], limit: 1 });
  const toReceive = useApi<Page<Po>>(can("receipts.create") ? "/purchase-orders" : null, { status: ["SENT", "PARTIALLY_RECEIVED"], limit: 1 });
  const cases = useApi<Page<unknown>>(can("replacement.manage") ? "/replacement-cases" : null, { status: ["AWAITING_SUPPLIER", "REPLACEMENT_PENDING", "REFUND_PENDING"], limit: 1 });
  const invPending = useApi<Page<unknown>>(can("invoices.approve") ? "/invoices" : null, { status: ["RECEIVED", "PARTIALLY_APPROVED"], limit: 1 });
  const cnPending = useApi<Page<unknown>>(can("invoices.manage") ? "/credit-notes" : null, { status: ["REQUESTED", "RECEIVED"], limit: 1 });
  const summary = useApi<SummaryRow[]>("/inventory/summary");
  const progress = useApi<Record<string, Record<string, number>>>("/opening-stock/progress");
  const pending = useApi<Page<OpeningEntry>>("/opening-stock", { status: "PENDING_VERIFICATION", limit: 1 });

  const rows = summary.data ?? [];
  const sum = (k: "usable" | "quarantine" | "rejected" | "damaged") => rows.filter((r) => Number(r[k]) > 0).length;

  return (
    <>
      <PageHeader title={`Welcome, ${me?.full_name.split(" ")[0]}`} subtitle="What needs your attention" />
      <div className="mb-4 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {myReqs.data && <Stat label="My open requisitions" value={myReqs.data.total} href="/requisitions" />}
        {toIssue.data && <Stat label="Requisitions ready to issue" value={toIssue.data.total} href="/requisitions" tone={toIssue.data.total ? "amber" : undefined} />}
        {approvals.data && <Stat label="Requisitions awaiting approval" value={approvals.data.total} href="/requisitions" tone={approvals.data.total ? "amber" : undefined} />}
        {shortages.data && <Stat label="Open shortage tickets" value={shortages.data.total} href="/procurement" tone={shortages.data.total ? "amber" : undefined} />}
        {reqs.data && <Stat label="Requirements ready for RFQ" value={reqs.data.total} href="/procurement" tone={reqs.data.total ? "amber" : undefined} />}
        {inbox.data && <Stat label="Supplier messages to verify" value={inbox.data.total} href="/inbox" tone={inbox.data.total ? "amber" : undefined} />}
        {toReview.data && <Stat label="Quotations to review" value={toReview.data.total} href="/quotations" tone={toReview.data.total ? "amber" : undefined} />}
        {myApprovals.data && <Stat label="Purchases awaiting your approval" value={myApprovals.data.proposals.length + myApprovals.data.amendments.length} href="/approvals" tone={myApprovals.data.proposals.length + myApprovals.data.amendments.length ? "amber" : undefined} />}
        {poToSend.data && <Stat label="Approved POs to send" value={poToSend.data.total} href="/purchase-orders" tone={poToSend.data.total ? "amber" : undefined} />}
        {openPos.data && <Stat label="Open purchase orders" value={openPos.data.total} href="/purchase-orders" />}
        {toReceive.data && <Stat label="POs awaiting delivery" value={toReceive.data.total} href="/purchase-orders" />}
        {toInspect.data && <Stat label="Deliveries awaiting inspection" value={toInspect.data.total} href="/receipts" tone={toInspect.data.total ? "amber" : undefined} />}
        {cases.data && <Stat label="Open replacement/refund cases" value={cases.data.total} href="/replacements" tone={cases.data.total ? "amber" : undefined} />}
        {invPending.data && <Stat label="Invoices to approve / disputed" value={invPending.data.total} href="/invoices" tone={invPending.data.total ? "amber" : undefined} />}
        {cnPending.data && <Stat label="Credit notes pending" value={cnPending.data.total} href="/credit-notes" tone={cnPending.data.total ? "amber" : undefined} />}
      </div>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Stock lines with usable qty" value={sum("usable")} href="/inventory" />
        <Stat label="Lines in quarantine" value={sum("quarantine")} href="/inventory" />
        <Stat label="Lines with rejected/damaged qty" value={sum("rejected") + sum("damaged")} href="/inventory" />
        <Stat label="Opening counts pending verification" value={pending.data?.total ?? "—"} href="/opening-stock" tone={pending.data?.total ? "amber" : undefined} />
      </div>

      <h2 className="mb-2 mt-8 text-sm font-semibold uppercase tracking-wide text-slate-500">Opening-stock verification by warehouse</h2>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {Object.entries(progress.data ?? {}).map(([wh, s]) => {
          const posted = s.POSTED ?? 0, pend = s.PENDING_VERIFICATION ?? 0, total = posted + pend;
          return (
            <Card key={wh}>
              <div className="flex justify-between text-sm"><span className="font-medium">{wh}</span><span className="text-slate-500">{posted}/{total} verified</span></div>
              <div className="mt-2 h-2 rounded bg-slate-100"><div className="h-2 rounded bg-emerald-500" style={{ width: `${total ? (posted / total) * 100 : 0}%` }} /></div>
            </Card>
          );
        })}
        {progress.data && Object.keys(progress.data).length === 0 && <p className="text-sm text-slate-400">No opening-stock entries yet.</p>}
      </div>

      <h2 className="mb-2 mt-8 text-sm font-semibold uppercase tracking-wide text-slate-500">Top usable stock</h2>
      <Card>
        <ul className="divide-y divide-slate-100 text-sm">
          {rows.slice(0, 8).map((r) => (
            <li key={`${r.material.id}-${r.warehouse.id}`} className="flex justify-between py-1.5">
              <span><span className="font-mono text-xs text-slate-500">{r.material.code}</span> {r.material.name} <span className="text-slate-400">· {r.warehouse.code}</span></span>
              <span className="font-medium">{fmtQty(r.usable)} {r.material.uom}</span>
            </li>
          ))}
          {rows.length === 0 && <li className="py-4 text-center text-slate-400">No stock posted yet — start with opening-stock verification.</li>}
        </ul>
      </Card>
    </>
  );
}

function Stat({ label, value, href, tone }: { label: string; value: number | string; href: string; tone?: "amber" }) {
  return (
    <Link href={href}>
      <Card className={`hover:border-indigo-300 ${tone === "amber" ? "border-amber-300 bg-amber-50" : ""}`}>
        <div className="text-xs text-slate-500">{label}</div>
        <div className="mt-1 text-2xl font-semibold">{value}</div>
      </Card>
    </Link>
  );
}
