"use client";

import { useState } from "react";
import { api, Material, Page } from "@/lib/api";
import { Input } from "./ui";

/**
 * Pick a material by scanning a barcode (scanner = keyboard wedge, ends with Enter) or by search.
 * A scan only IDENTIFIES the material — quantity is always typed by the operator (FR-02).
 */
export function MaterialPicker({ value, onChange }: { value: Material | null; onChange: (m: Material | null) => void }) {
  const [text, setText] = useState("");
  const [results, setResults] = useState<Material[]>([]);
  const [msg, setMsg] = useState<string | null>(null);

  const search = async (q: string) => {
    setText(q);
    setMsg(null);
    if (q.trim().length < 2) return setResults([]);
    const r = await api<Page<Material>>("/materials", { params: { q, limit: 8 } }).catch(() => null);
    setResults(r?.items ?? []);
  };

  const scan = async () => {
    if (!text.trim()) return;
    try {
      const m = await api<Material>("/barcodes/lookup", { params: { code: text.trim() } });
      onChange(m);
      setText("");
      setResults([]);
      setMsg(null);
    } catch {
      setMsg(results.length ? null : "No material for this barcode — pick from search results");
    }
  };

  if (value) {
    return (
      <div className="flex items-center justify-between rounded-md border border-indigo-200 bg-indigo-50 px-2.5 py-1.5 text-sm">
        <span><span className="font-mono text-xs">{value.code}</span> {value.name} <span className="text-slate-500">({value.uom})</span></span>
        <button type="button" className="text-xs text-indigo-600" onClick={() => onChange(null)}>change</button>
      </div>
    );
  }
  return (
    <div className="relative">
      <Input
        placeholder="Scan barcode or type code/name…"
        value={text}
        onChange={(e) => search(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); scan(); } }}
      />
      {msg && <div className="mt-1 text-xs text-amber-700">{msg}</div>}
      {results.length > 0 && (
        <ul className="absolute z-10 mt-1 max-h-60 w-full overflow-y-auto rounded-md border border-slate-200 bg-white shadow-lg">
          {results.map((m) => (
            <li key={m.id}>
              <button type="button" className="w-full px-3 py-1.5 text-left text-sm hover:bg-slate-50" onClick={() => { onChange(m); setText(""); setResults([]); }}>
                <span className="font-mono text-xs">{m.code}</span> {m.name}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
