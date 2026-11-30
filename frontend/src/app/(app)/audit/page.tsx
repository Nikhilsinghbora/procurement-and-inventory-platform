"use client";

import { useState } from "react";
import { AuditTrail } from "@/components/AuditTrail";
import { Alert, Button, Card, Input, PageHeader, Pager, Select, useAction } from "@/components/ui";
import { api, AuditEntry, Page } from "@/lib/api";
import { useApi } from "@/lib/hooks";

const ENTITIES = ["material", "inventory_transaction", "opening_stock_entry", "requisition", "shortage_ticket", "procurement_requirement", "supplier", "rfq", "supplier_communication", "setting", "user", "role", "warehouse", "facility"];
const LIMIT = 50;

export default function AuditPage() {
  const [entity, setEntity] = useState("");
  const [action, setAction] = useState("");
  const [offset, setOffset] = useState(0);
  const logs = useApi<Page<AuditEntry>>("/audit-logs", { entity_type: entity, action, limit: LIMIT, offset });
  const [rec, setRec] = useState<{ consistent: boolean; mismatches: unknown[] } | null>(null);
  const check = useAction();

  return (
    <>
      <PageHeader title="Audit log" subtitle="Append-only record of every controlled change, approval and correction." />
      <Card className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div className="text-sm">
          <div className="font-medium">Ledger integrity check</div>
          <div className="text-slate-500">Recomputes every stock balance from the immutable ledger and compares.</div>
        </div>
        <div className="flex items-center gap-3">
          {rec && (rec.consistent ? <span className="text-sm text-emerald-700">✓ All balances match the ledger</span> : <span className="text-sm text-red-700">✗ {rec.mismatches.length} mismatches</span>)}
          <Button variant="secondary" disabled={check.busy} onClick={async () => setRec((await check.run(() => api<typeof rec>("/inventory/reconcile"))) ?? null)}>Run check</Button>
        </div>
      </Card>
      <div className="mb-4 flex flex-wrap gap-3">
        <Select value={entity} onChange={(e) => { setEntity(e.target.value); setOffset(0); }} className="max-w-xs">
          <option value="">All entities</option>
          {ENTITIES.map((e) => <option key={e}>{e}</option>)}
        </Select>
        <Input placeholder="Action prefix, e.g. inventory." value={action} onChange={(e) => { setAction(e.target.value); setOffset(0); }} className="max-w-xs" />
      </div>
      <Alert>{logs.error || check.error}</Alert>
      <AuditTrail entries={(logs.data?.items ?? []).map((e) => ({ ...e, action: `${e.action} · ${e.entity_type} #${e.entity_id}` }))} />
      {logs.data && <Pager total={logs.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />}
    </>
  );
}
