import Link from "next/link";
import { notFound } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { TERMINAL, when } from "@/lib/format";
import type { TicketDetail } from "@/lib/types";
import { AutoRefresh } from "@/components/AutoRefresh";
import { ProposalPanel } from "@/components/ProposalPanel";
import { RefundList } from "@/components/PaymentPanel";
import { Status } from "@/components/Status";

export const dynamic = "force-dynamic";

const STEPS: Record<string, string> = {
  received: "Ticket stored, workflow starting.",
  running: "The agent is reading the payment records.",
  awaiting_approval: "Waiting for an approver.",
  refunded: "Refund executed.",
  replied: "Answered with no refund.",
  escalated: "Handed to a specialist.",
  blocked: "Stopped by a policy rule or a payments hard limit. No money moved.",
  rejected: "An approver rejected the refund. No money moved.",
  start_failed: "The workflow could not start. Resubmit the ticket.",
};

export default async function TicketPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^tkt_[A-Za-z0-9_]{1,60}$/.test(id)) notFound();
  let d: TicketDetail;
  try {
    d = await api<TicketDetail>(`/tickets/${id}/detail`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) notFound();
    throw e;
  }
  const t = d.ticket;
  const moving = !TERMINAL.has(t.status) && t.status !== "awaiting_approval";
  return (
    <>
      <p><Link href="/tickets">Back to tickets</Link></p>
      <h1>Ticket <span className="mono">{t.id}</span></h1>
      <p className="sub"><Status value={t.status} /> {STEPS[t.status] ?? ""}</p>
      <AutoRefresh active={moving} />
      {t.status === "awaiting_approval" && d.decision && (
        <p className="notice">This one needs a human. <Link href={`/approvals/${d.decision.id}`}>Review it</Link>.</p>
      )}
      <div className="grid">
        <div>
          <section className="panel" aria-labelledby="ticket-h">
            <h2 id="ticket-h">Customer ticket</h2>
            <pre className="ticket-text">{t.text}</pre>
            <p className="hint">Customer <span className="mono">{t.customer_id}</span>, {t.channel}, {when(t.created_at)}.
              Workflow <span className="mono">{t.workflow_id}</span>.</p>
          </section>
          {d.proposal ? (
            <ProposalPanel proposal={d.proposal} ruleHits={d.decision?.rule_hits}
                           policyResult={d.decision?.policy_result} />
          ) : <section className="panel"><h2>Agent proposal</h2><p className="hint">Not ready yet.</p></section>}
        </div>
        <div>
          {d.decision && (
            <section className="panel" aria-label="Decision">
              <h2>Decision</h2>
              <dl className="facts">
                <dt>Policy</dt><dd><Status value={d.decision.policy_result} /></dd>
                <dt>Human</dt><dd>{d.decision.human_decision ? <Status value={d.decision.human_decision} /> : "-"}</dd>
                <dt>By</dt><dd>{d.decision.decided_by ?? "-"}</dd>
              </dl>
            </section>
          )}
          <RefundList refunds={d.refunds} title="Refunds for this ticket" />
        </div>
      </div>
    </>
  );
}
