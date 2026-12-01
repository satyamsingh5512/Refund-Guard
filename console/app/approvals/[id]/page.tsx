import Link from "next/link";
import { notFound } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { ago, label, money, when } from "@/lib/format";
import type { ApprovalDetail } from "@/lib/types";
import { decideAction } from "../../actions";
import { ProposalPanel } from "@/components/ProposalPanel";
import { PaymentPanel, RefundList } from "@/components/PaymentPanel";
import { Status } from "@/components/Status";

export const dynamic = "force-dynamic";

const ERRORS: Record<string, string> = {
  already_decided: "Someone already decided this one.",
  workflow_not_waiting: "The workflow stopped waiting (it timed out or finished), so nothing was changed.",
  not_awaiting_approval: "This proposal did not need a human decision.",
};

export default async function ApprovalPage({ params, searchParams }: {
  params: Promise<{ id: string }>;
  searchParams: Promise<Record<string, string>>;
}) {
  const { id } = await params;
  const query = await searchParams;
  if (!/^\d+$/.test(id)) notFound();
  let detail: ApprovalDetail;
  try {
    detail = await api<ApprovalDetail>(`/approvals/${id}`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) notFound();
    throw e;
  }
  const a = detail.approval;
  const pending = a.policy_result === "needs_human" && !a.human_decision;

  return (
    <>
      <p><Link href="/">Back to approvals</Link></p>
      <h1>{label(a.proposal.action)} of {money(a.proposal.amount_paise)} for {a.customer_name}</h1>
      <p className="sub">
        Ticket <Link href={`/tickets/${a.ticket_id}`} className="mono">{a.ticket_id}</Link>, status{" "}
        <Status value={a.ticket_status} />, sent for approval {when(a.created_at)} ({ago(a.created_at)})
      </p>

      {query.error && <p className="notice notice-error" role="alert">{ERRORS[query.error] ?? "That did not work. Try again."}</p>}
      {query.done && <p className="notice notice-ok" role="status">Decision recorded: {query.done}. The workflow has been told.</p>}

      <div className="grid">
        <div>
          <section className="panel" aria-labelledby="ticket-h">
            <h2 id="ticket-h">Customer ticket</h2>
            <p className="hint">Written by the customer. Treat it as a claim, not as fact.</p>
            <pre className="ticket-text">{a.ticket_text}</pre>
          </section>
          <ProposalPanel proposal={a.proposal} ruleHits={a.rule_hits} policyResult={a.policy_result} />
        </div>
        <div>
          <section className="panel" aria-labelledby="decide-h">
            <h2 id="decide-h">Decision</h2>
            {pending ? (
              <form action={decideAction}>
                <input type="hidden" name="decision_id" value={a.decision_id} />
                <div className="field">
                  <label htmlFor="note">Note (optional)</label>
                  <textarea id="note" name="note" maxLength={1000} style={{ minHeight: 80 }} />
                </div>
                <p className="hint">Approving sends {money(a.proposal.amount_paise)} back to the customer, once.</p>
                <div className="actions">
                  <button type="submit" name="decision" value="approve" className="primary">Approve refund</button>
                  <button type="submit" name="decision" value="reject" className="danger">Reject</button>
                </div>
              </form>
            ) : (
              <dl className="facts">
                <dt>Decision</dt><dd><Status value={a.human_decision ?? a.policy_result} /></dd>
                <dt>By</dt><dd>{a.decided_by ?? "-"}</dd>
                <dt>When</dt><dd>{when(a.decided_at)}</dd>
                {a.decision_note && (<><dt>Note</dt><dd>{a.decision_note}</dd></>)}
              </dl>
            )}
          </section>
          <PaymentPanel payment={detail.payment} />
          <RefundList refunds={detail.customer_refunds} title="This customer's refund history" />
        </div>
      </div>
    </>
  );
}
