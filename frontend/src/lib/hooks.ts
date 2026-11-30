"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

/** Minimal data hook: fetch on mount / when deps change, expose reload. */
export function useApi<T>(path: string | null, params?: Record<string, unknown>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const key = JSON.stringify(params ?? {});

  const reload = useCallback(async () => {
    if (!path) return;
    setLoading(true);
    setError(null);
    try {
      setData(await api<T>(path, { params: JSON.parse(key) }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [path, key]);

  useEffect(() => {
    reload();
  }, [reload]);

  return { data, error, loading, reload, setData };
}

export function fmtQty(q: string | number | null | undefined): string {
  if (q === null || q === undefined || q === "") return "—";
  const n = Number(q);
  return n.toLocaleString("en-IN", { maximumFractionDigits: 4 });
}

export function fmtDate(s: string | null | undefined): string {
  if (!s) return "—";
  return new Date(s).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
}
