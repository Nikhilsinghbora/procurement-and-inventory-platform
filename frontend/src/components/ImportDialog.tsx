"use client";

import { useState } from "react";
import { api, ImportReport } from "@/lib/api";
import { Alert, Button, Modal, useAction } from "./ui";

export function ImportDialog({ open, onClose, onDone, endpoint, title, help }: {
  open: boolean; onClose: () => void; onDone: () => void; endpoint: string; title: string; help: React.ReactNode;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [report, setReport] = useState<ImportReport | null>(null);
  const { busy, error, run } = useAction();

  const send = async (dryRun: boolean) => {
    if (!file) return;
    const form = new FormData();
    form.set("file", file);
    const r = await run(() => api<ImportReport>(endpoint, { form, params: { dry_run: dryRun } }));
    if (r) {
      setReport(r);
      if (r.committed) onDone();
    }
  };

  const close = () => { setFile(null); setReport(null); onClose(); };

  return (
    <Modal open={open} onClose={close} title={title}>
      <div className="space-y-3 text-sm">
        <p className="text-slate-600">{help}</p>
        <input type="file" accept=".csv,.xlsx" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setReport(null); }} />
        <Alert>{error}</Alert>
        {report && (
          <div className="rounded-md border border-slate-200 p-3">
            <div className="font-medium">{report.committed ? "Imported" : report.dry_run ? "Validation result (nothing saved)" : "Not imported"}</div>
            <div className="mt-1 text-slate-600">Rows: {report.total_rows} · {report.committed ? "created" : "would create"}: {report.created} · skipped: {report.skipped.length} · errors: {report.errors.length}</div>
            {report.errors.length > 0 && (
              <ul className="mt-2 max-h-40 list-disc overflow-y-auto pl-5 text-red-700">
                {report.errors.map((e, i) => <li key={i}>Row {e.row}: {e.error}</li>)}
              </ul>
            )}
            {report.skipped.length > 0 && (
              <details className="mt-2 text-slate-500"><summary>Skipped rows</summary>
                <ul className="list-disc pl-5">{report.skipped.map((s, i) => <li key={i}>{JSON.stringify(s)}</li>)}</ul>
              </details>
            )}
          </div>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={close}>Close</Button>
          <Button variant="secondary" disabled={!file || busy} onClick={() => send(true)}>Validate</Button>
          <Button disabled={!file || busy || !report || !report.dry_run || report.errors.length > 0} onClick={() => send(false)}>Import</Button>
        </div>
      </div>
    </Modal>
  );
}
