"use client";

import { useState } from "react";
import { GradeBadge } from "./GradeBadge";
import { Alert, Button, Card, Field, Input, Modal, Select, Table, td, useAction } from "./ui";
import { api, PerfDetail, PerfSnapshot } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate, useApi } from "@/lib/hooks";

const METRICS: { key: "delivery" | "quality" | "price" | "responsiveness"; label: string; detail: (m: Record<string, string | number | null>) => string }[] = [
  { key: "delivery", label: "Delivery reliability", detail: (m) => `${m.pos_fully_on_time} of ${m.pos_evaluated} POs fully on time${m.avg_days_late ? ` · late ones avg ${m.avg_days_late} days` : ""}${Number(m.pos_not_yet_due) ? ` · ${m.pos_not_yet_due} not yet due` : ""}` },
  { key: "quality", label: "Quality acceptance", detail: (m) => `${m.lots_with_rejection} of ${m.lots_inspected} inspected lots had rejections${Number(m.replacement_cases) ? ` · ${m.replacement_cases} replacement case(s)` : ""}` },
  { key: "price", label: "Price competitiveness", detail: (m) => `lowest in ${m.times_lowest} of ${m.quotes_compared} competitive quotes${Number(m.quotes_without_competition) ? ` · ${m.quotes_without_competition} without competition` : ""}` },
  { key: "responsiveness", label: "Responsiveness", detail: (m) => `${m.answered_on_time} of ${m.rfqs_evaluated} RFQs answered on time · ${m.no_response} unanswered${m.median_response_hours ? ` · median ${m.median_response_hours} h` : ""}` },
];

const scoreOf = (s: PerfSnapshot, k: string) => s[`${k}_score` as keyof PerfSnapshot] as string | null;

export function SupplierPerformance({ sid }: { sid: number }) {
  const { can } = useAuth();
  const perf = useApi<PerfDetail>(`/suppliers/${sid}/performance`);
  const act = useAction();
  const [modal, setModal] = useState(false);
  const [showHist, setShowHist] = useState(false);
  const p = perf.data;
  if (!p) return <Card><Alert>{perf.error}</Alert><p className="text-sm text-slate-400">Loading performance…</p></Card>;
  const s = p.summary;
  const l = p.latest;
  const post = (path: string) => act.run(async () => { await api(`/suppliers/${sid}/performance/${path}`, { method: "POST" }); perf.reload(); });

  return (
    <Card>
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="text-sm font-medium">Performance rating</div>
          <div className="mt-1 flex items-center gap-3">
            <span className="text-3xl font-semibold"><GradeBadge g={s.effective_grade} overridden={s.overridden} /></span>
            <span className="text-sm text-slate-600">{s.effective_score ? `score ${s.effective_score}` : "not enough verified history yet"}</span>
          </div>
          {s.overridden && s.override && (
            <p className="mt-1 text-xs text-amber-800">
              Manager override by {s.override.by ?? "a manager"} on {fmtDate(s.override.at)}{s.override.valid_until && ` (until ${s.override.valid_until})`}: “{s.override.reason}”. Calculated: <GradeBadge g={s.calculated_grade} /> {s.calculated_score ?? ""}
              {s.override.calculated_changed_since && <span className="ml-1 font-medium">— the calculated grade has changed since the override was set.</span>}
            </p>
          )}
        </div>
        <div className="flex gap-2">
          {can("suppliers.write") && <Button variant="secondary" disabled={act.busy} onClick={() => post("recalculate")}>Recalculate</Button>}
          {can("suppliers.write") && <Button variant="secondary" disabled={act.busy} onClick={() => post("explain")}>Explain</Button>}
          {can("suppliers.rating_override") && <Button variant="secondary" onClick={() => setModal(true)}>{s.overridden ? "Change override" : "Override rating"}</Button>}
        </div>
      </div>
      <Alert>{act.error}</Alert>
      {l ? (
        <>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {METRICS.map((m) => {
              const raw = (l.metrics?.[m.key] ?? {}) as Record<string, string | number | null>;
              const sc = scoreOf(l, m.key);
              const why = l.metrics?.not_scored?.[m.key];
              return (
                <div key={m.key} className="rounded-md border border-slate-100 bg-slate-50 px-3 py-2">
                  <div className="flex items-baseline justify-between text-sm">
                    <span className="text-slate-600">{m.label} <span className="text-xs text-slate-400">· weight {l.weights?.[m.key] ?? "—"}</span></span>
                    <span className="font-semibold">{sc ?? "—"}</span>
                  </div>
                  <div className="mt-0.5 text-xs text-slate-500">{m.detail(raw)}</div>
                  {why && <div className="mt-0.5 text-xs text-slate-400">Not scored: {why}</div>}
                </div>
              );
            })}
          </div>
          <p className="mt-2 text-xs text-slate-400">
            From verified receipts, inspections, quotations and RFQ responses, {l.window_start} to {l.window_end} (formula {l.formula_version}). Last recalculated {fmtDate(l.calculated_at)} ({l.trigger.split(":")[0].toLowerCase()}). Ratings never change the underlying records; a supplier without history is never penalised.
          </p>
        </>
      ) : (
        <p className="text-sm text-slate-400">No performance snapshot yet — it is created after the first delivery, inspection or validated quotation.</p>
      )}

      {p.explanation && (
        <div className="mt-3 rounded-md border border-indigo-100 bg-indigo-50/50 p-3 text-sm">
          <div className="mb-1 text-xs font-medium text-indigo-800">{p.explanation.source === "AI" ? `AI explanation (${p.explanation.ai_model})` : "Explanation"} · {fmtDate(p.explanation.created_at)}{p.explanation.performance_id !== l?.id && " · for an earlier snapshot"}</div>
          <p>{p.explanation.explanation.summary}</p>
          {p.explanation.explanation.strengths.length > 0 && <ul className="mt-1 list-disc pl-5 text-emerald-800">{p.explanation.explanation.strengths.map((x, i) => <li key={i}>{x}</li>)}</ul>}
          {p.explanation.explanation.concerns.length > 0 && <ul className="mt-1 list-disc pl-5 text-amber-800">{p.explanation.explanation.concerns.map((x, i) => <li key={i}>{x}</li>)}</ul>}
          {p.explanation.ai_note && <p className="mt-1 text-xs text-slate-500">{p.explanation.ai_note}</p>}
        </div>
      )}

      <div className="mt-3 flex gap-4 text-xs">
        <button className="text-indigo-600" onClick={() => setShowHist(!showHist)}>{showHist ? "Hide" : "Show"} rating history ({p.history.length} snapshots, {p.overrides.length} override entries)</button>
      </div>
      {showHist && (
        <div className="mt-2 space-y-3">
          <Table head={["When", "Trigger", "Grade", "Score", "Delivery", "Quality", "Price", "Responsiveness"]} empty={p.history.length === 0}>
            {p.history.map((h) => (
              <tr key={h.id}>
                <td className={`${td} text-xs`}>{fmtDate(h.calculated_at)}</td>
                <td className={`${td} text-xs text-slate-500`}>{h.trigger}</td>
                <td className={td}><GradeBadge g={h.grade} /></td>
                <td className={td}>{h.score ?? "—"}</td>
                {["delivery", "quality", "price", "responsiveness"].map((k) => <td key={k} className={td}>{scoreOf(h, k) ?? "—"}</td>)}
              </tr>
            ))}
          </Table>
          {p.overrides.length > 0 && (
            <Table head={["When", "By", "Calculated", "Override", "Reason", "Until"]}>
              {p.overrides.map((o) => (
                <tr key={o.id}>
                  <td className={`${td} text-xs`}>{fmtDate(o.created_at)}</td>
                  <td className={td}>{o.created_by}</td>
                  <td className={td}><GradeBadge g={o.calculated_grade} /> <span className="text-xs text-slate-400">{o.calculated_score}</span></td>
                  <td className={td}>{o.override_grade ? <GradeBadge g={o.override_grade} /> : <span className="text-xs text-slate-500">cleared</span>}</td>
                  <td className={`${td} text-xs`}>{o.reason}</td>
                  <td className={`${td} text-xs`}>{o.valid_until ?? "—"}</td>
                </tr>
              ))}
            </Table>
          )}
        </div>
      )}
      {modal && <OverrideModal sid={sid} detail={p} onClose={() => setModal(false)} onDone={() => { setModal(false); perf.reload(); }} />}
    </Card>
  );
}

function OverrideModal({ sid, detail, onClose, onDone }: { sid: number; detail: PerfDetail; onClose: () => void; onDone: () => void }) {
  const s = detail.summary;
  const [grade, setGrade] = useState<string>(s.overridden ? s.effective_grade : "B");
  const [reason, setReason] = useState("");
  const [until, setUntil] = useState("");
  const { busy, error, run } = useAction();
  const submit = (clear: boolean) => run(async () => {
    await api(`/suppliers/${sid}/rating-override`, { body: { grade: clear ? null : grade, reason, valid_until: clear || !until ? null : until } });
    onDone();
  });
  return (
    <Modal open onClose={onClose} title="Override supplier rating">
      <div className="space-y-3">
        <Alert>{error}</Alert>
        <p className="text-sm text-slate-600">Calculated grade: <GradeBadge g={s.calculated_grade} /> {s.calculated_score && `(score ${s.calculated_score})`}. The override is recorded with your name and reason; the calculated rating and all transaction records stay unchanged.</p>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Override grade"><Select value={grade} onChange={(e) => setGrade(e.target.value)}>{["A", "B", "C", "D"].map((g) => <option key={g}>{g}</option>)}</Select></Field>
          <Field label="Valid until (optional)" hint="Blank = until cleared"><Input type="date" value={until} onChange={(e) => setUntil(e.target.value)} /></Field>
        </div>
        <Field label="Reason (required)"><textarea className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-sm" rows={3} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Plant audit on 12-Nov found repeated documentation lapses" /></Field>
        <div className="flex justify-between gap-2">
          {s.overridden ? <Button variant="danger" disabled={busy || reason.trim().length < 10} onClick={() => submit(true)}>Clear override</Button> : <span />}
          <div className="flex gap-2"><Button variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={busy || reason.trim().length < 10} onClick={() => submit(false)}>Save override</Button></div>
        </div>
      </div>
    </Modal>
  );
}
