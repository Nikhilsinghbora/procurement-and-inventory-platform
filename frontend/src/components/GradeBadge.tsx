import { Badge } from "./ui";

const TONE = { A: "green", B: "indigo", C: "amber", D: "red", NOT_RATED: "slate" } as const;

/** Supplier rating: the effective grade, marked when it is a manager override. */
export function GradeBadge({ g, overridden, title }: { g: string | null | undefined; overridden?: boolean; title?: string }) {
  if (!g) return <span className="text-slate-400">—</span>;
  const tone = TONE[g as keyof typeof TONE] ?? "slate";
  return (
    <span title={title} className="whitespace-nowrap">
      <Badge tone={tone}>{g === "NOT_RATED" ? "not rated" : g}</Badge>
      {overridden && <span className="ml-1 text-[10px] font-medium uppercase text-amber-700">override</span>}
    </span>
  );
}
