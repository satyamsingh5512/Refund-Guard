import { label } from "@/lib/format";

const GO = new Set(["refunded", "approved", "auto_approve", "full_refund", "partial_refund"]);
const STOP = new Set(["blocked", "block", "rejected", "failed", "start_failed", "timed_out"]);
const WAIT = new Set(["awaiting_approval", "needs_human", "running", "received", "escalate", "escalated"]);

export function Status({ value }: { value: string | null | undefined }) {
  const v = value ?? "";
  const tone = GO.has(v) ? "go" : STOP.has(v) ? "stop" : WAIT.has(v) ? "wait" : "plain";
  return <span className={`status status-${tone}`}>{label(v)}</span>;
}
