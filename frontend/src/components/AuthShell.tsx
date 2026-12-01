import Link from "next/link";

export function Logo({ size = 28, light = false }: { size?: number; light?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2.5">
      <svg width={size} height={size} viewBox="0 0 36 36" aria-hidden="true">
        <rect width="36" height="36" rx="8" fill="#0B6B5D" />
        <path d="M10 26 L18 9 L26 26 M13.5 19.5 H22.5" stroke="#fff" strokeWidth="2.6" fill="none" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <span className={`font-display font-bold ${light ? "text-white" : "text-ink"}`} style={{ fontSize: size * 0.68 }}>
        Apex
      </span>
    </span>
  );
}

const STEPS = [
  ["Step 1", "Request"],
  ["Step 2", "Source & approve"],
  ["Step 3", "Receive & pay"],
];

/** Two-panel layout for the signed-out pages: brand story on the left, the form on the right. */
export function AuthShell({ title, subtitle, children, footer }: { title: string; subtitle?: React.ReactNode; children: React.ReactNode; footer?: React.ReactNode }) {
  return (
    <div className="flex min-h-screen flex-wrap bg-canvas">
      <section className="flex flex-[1_1_480px] flex-col justify-between gap-12 bg-ink px-8 py-10 text-slate-200 sm:px-16 sm:py-14">
        <Link href="/login" aria-label="Apex sign in">
          <Logo size={34} light />
        </Link>
        <div className="max-w-xl space-y-5">
          <h1 className="font-display text-4xl font-semibold leading-[1.08] text-white sm:text-5xl">From shop-floor shortage to paid invoice, in one place.</h1>
          <p className="text-[17px] leading-relaxed text-slate-400">
            Requisitions, stock reservations, RFQs, AI-read quotations, approvals, receiving, quality checks and 3-way invoice matching for every plant.
          </p>
        </div>
        <ol className="grid max-w-xl grid-cols-3 gap-4">
          {STEPS.map(([n, label]) => (
            <li key={n} className="space-y-1 border-t border-slate-700 pt-3.5">
              <span className="block text-[13px] text-slate-400">{n}</span>
              <span className="block text-[15px] font-semibold text-white">{label}</span>
            </li>
          ))}
        </ol>
      </section>
      <section className="flex flex-[1_1_440px] items-center justify-center px-6 py-14">
        <div className="w-full max-w-[400px] space-y-6">
          <div className="space-y-2">
            <h2 className="font-display text-[30px] font-semibold text-ink">{title}</h2>
            {subtitle && <p className="text-[15px] leading-relaxed text-slate-600">{subtitle}</p>}
          </div>
          {children}
          {footer}
        </div>
      </section>
    </div>
  );
}

export function InfoNote({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3.5 text-sm leading-relaxed text-slate-600">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true" className="mt-px flex-none">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 11v6M12 7.5v.01" />
      </svg>
      <p>{children}</p>
    </div>
  );
}

export const bigInput = "!h-12 !rounded-[10px] !px-3.5 !text-[15px]";
export const bigButton = "!h-12 w-full !rounded-[10px] !text-[15px]";
