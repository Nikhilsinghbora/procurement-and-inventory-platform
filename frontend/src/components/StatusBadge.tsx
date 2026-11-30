import { Badge } from "./ui";

type Tone = "slate" | "green" | "amber" | "red" | "indigo";
const TONES: Record<string, Tone> = {
  // requisitions
  PENDING_APPROVAL: "amber", APPROVED: "indigo", PARTIALLY_ISSUED: "amber", ISSUED: "green", CLOSED: "slate", REJECTED: "red", CANCELLED: "slate",
  // shortages / requirements
  OPEN: "red", RESOLVED: "green", COLLECTING: "amber", FINALISED: "indigo", RFQ_IN_PROGRESS: "indigo", ORDERED: "green",
  // RFQ
  DRAFT: "slate", SENT: "indigo", SUPERSEDED: "slate", QUEUED: "amber", PENDING: "slate", MANUAL: "amber", FAILED: "red",
  AWAITING: "amber", RESPONDED: "green", DECLINED: "red", NO_RESPONSE: "slate",
  // suppliers / identity
  ACTIVE: "green", INACTIVE: "slate", BLOCKED: "red", VERIFIED: "green", UNVERIFIED: "amber",
  MATCHED: "green", HUMAN_VERIFIED: "green", UNVERIFIED_CONTACT: "amber", UNKNOWN: "red", INTERNAL: "slate",
  // quotations / proposals / POs
  EXTRACTING: "amber", NEEDS_REVIEW: "amber", VALIDATED: "green", WITHDRAWN: "slate",
  // receiving / cases / invoices
  PENDING_INSPECTION: "amber", INSPECTED: "green", PARTIALLY_RECEIVED: "amber", RECEIVED: "indigo", FULFILLED: "green",
  PARTIALLY_ACCEPTED: "amber", ACCEPTED: "green", AWAITING_SUPPLIER: "red", REPLACEMENT_PENDING: "amber", REFUND_PENDING: "amber",
  PARTIALLY_APPROVED: "amber", UNPAID: "slate", PARTIALLY_PAID: "amber", PAID: "green", REQUESTED: "amber",
  // priority
  URGENT: "red", HIGH: "amber", NORMAL: "slate", LOW: "slate",
};

export function StatusBadge({ s }: { s: string }) {
  return <Badge tone={TONES[s] ?? "slate"}>{s.replaceAll("_", " ").toLowerCase()}</Badge>;
}
