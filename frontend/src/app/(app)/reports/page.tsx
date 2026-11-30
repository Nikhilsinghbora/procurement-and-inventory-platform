"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { GradeBadge } from "@/components/GradeBadge";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Button, Card, PageHeader, Table, td } from "@/components/ui";
import { downloadFile, inr, Report, ReportColumn } from "@/lib/api";
import { fmtDate, fmtQty, useApi } from "@/lib/hooks";

export default function ReportsPage() {
  return <Suspense><Reports /></Suspense>;
}

function Reports() {
  const router = useRouter();
  const params = useSearchParams();
  const list = useApi<{ name: string; title: string }[]>("/reports");
  const names = list.data ?? [];
  const current = params.get("r") && names.some((n) => n.name === params.get("r")) ? params.get("r")! : names[0]?.name;
  const report = useApi<Report>(current ? `/reports/${current}` : null);
  const [dlError, setDlError] = useState<string | null>(null);
  const r = report.data;
  return (
    <>
      <PageHeader
        title="Reports"
        subtitle="Live operational dashboards read straight from the transaction records. Export any of them to Excel."
        actions={current && (
          <>
            <Button variant="secondary" onClick={() => report.reload()}>Refresh</Button>
            <Button variant="secondary" onClick={() => downloadFile(`/reports/${current}.xlsx`, `${current}-report.xlsx`).catch((e) => setDlError(String(e.message ?? e)))}>Export Excel</Button>
          </>
        )}
      />
      <div className="mb-4 flex flex-wrap gap-1 text-sm">
        {names.map((n) => (
          <button key={n.name} onClick={() => router.replace(`/reports?r=${n.name}`)} className={`rounded-md px-3 py-1.5 ${current === n.name ? "bg-indigo-600 text-white" : "bg-white text-slate-700 hover:bg-slate-100"}`}>{n.title}</button>
        ))}
      </div>
      <Alert>{list.error || report.error || dlError}</Alert>
      {list.data && names.length === 0 && <p className="text-sm text-slate-500">No reports are available for your role.</p>}
      {r && r.name === current && (
        <>
          <div className="mb-6 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {r.kpis.map((k) => <Kpi key={k.key} k={k} />)}
          </div>
          {r.tables.map((t) => (
            <section key={t.key} className="mb-8">
              <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-slate-500">{t.title} <span className="font-normal normal-case text-slate-400">({t.rows.length})</span></h2>
              <Table head={t.columns.map((c) => <span key={c.key} className={isNum(c) ? "block text-right" : ""}>{c.label}</span>)} empty={t.rows.length === 0}>
                {t.rows.slice(0, 200).map((row, i) => (
                  <tr key={i}>
                    {t.columns.map((c) => <td key={c.key} className={`${td} ${isNum(c) ? "text-right tabular-nums" : ""}`}><Cell c={c} row={row} /></td>)}
                  </tr>
                ))}
              </Table>
              {t.rows.length > 200 && <p className="mt-1 text-xs text-slate-400">Showing 200 of {t.rows.length} rows — export to Excel for all.</p>}
              {t.note && <p className="mt-1 text-xs text-slate-400">{t.note}</p>}
            </section>
          ))}
          <p className="text-xs text-slate-400">Generated {fmtDate(r.generated_at)}.</p>
        </>
      )}
    </>
  );
}

const isNum = (c: ReportColumn) => ["qty", "money", "int", "score"].includes(c.type);

function Kpi({ k }: { k: Report["kpis"][number] }) {
  const tones: Record<string, string> = { amber: "border-amber-300 bg-amber-50", red: "border-red-300 bg-red-50", green: "border-emerald-300 bg-emerald-50" };
  const tone = k.tone ? tones[k.tone] : "";
  const value = k.unit === "INR" ? inr(k.value) : k.value;
  const body = (
    <Card className={`h-full ${k.href ? "hover:border-indigo-300" : ""} ${tone}`}>
      <div className="text-xs text-slate-500">{k.label}</div>
      <div className="mt-1 text-2xl font-semibold tabular-nums">{value}</div>
    </Card>
  );
  return k.href ? <Link href={k.href}>{body}</Link> : body;
}

function Cell({ c, row }: { c: ReportColumn; row: Report["tables"][number]["rows"][number] }) {
  const v = row[c.key];
  if (c.type.startsWith("link:")) {
    const href = c.type.slice(5).replace(/\{(\w+)\}/g, (_, f) => String(row[f] ?? ""));
    return <Link className="text-indigo-700" href={href}>{String(v ?? "—")}</Link>;
  }
  if (v === null || v === undefined || v === "") return <span className="text-slate-300">—</span>;
  switch (c.type) {
    case "qty": return <>{fmtQty(String(v))}</>;
    case "money": return <>{inr(v as string)}</>;
    case "grade": return v === "cleared" ? <span className="text-xs text-slate-500">cleared</span> : <GradeBadge g={String(v)} overridden={c.key === "grade" && Boolean(row.overridden)} />;
    case "status": return <StatusBadge s={String(v)} />;
    case "bool": return <>{v ? "Yes" : ""}</>;
    case "datetime": return <span className="text-xs">{fmtDate(String(v))}</span>;
    case "int": return <>{Number(v) === 0 ? <span className="text-slate-400">0</span> : String(v)}</>;
    default: return <>{String(v)}</>;
  }
}
