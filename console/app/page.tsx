import Link from "next/link";
import { api } from "@/lib/api";
import { ago, label, money } from "@/lib/format";
import type { Approval } from "@/lib/types";
import { Status } from "@/components/Status";

export const dynamic = "force-dynamic";

export default async function ApprovalsPage() {
  const [pending, decided] = await Promise.all([
    api<Approval[]>("/approvals?status=pending"),
    api<Approval[]>("/approvals?status=decided&limit=20"),
  ]);
  return (
    <>
      <h1>Waiting for approval</h1>
      <p className="sub">
        Refunds the policy rules would not auto-approve. Oldest first. A workflow escalates on its own after 24 hours.
      </p>
      <div className="table-scroll">
        {pending.length === 0 ? (
          <p className="empty">Nothing is waiting. New tickets that need a human show up here.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Ticket</th><th>Customer</th><th>Proposal</th><th className="num">Amount</th>
                <th>Why a human</th><th className="num">Confidence</th><th>Waiting</th>
              </tr>
            </thead>
            <tbody>
              {pending.map((a) => (
                <tr key={a.decision_id}>
                  <td><Link href={`/approvals/${a.decision_id}`} className="mono">{a.ticket_id}</Link></td>
                  <td>{a.customer_name}</td>
                  <td><Status value={a.proposal.action} /> <span className="hint">{label(a.proposal.category)}</span></td>
                  <td className="num">{money(a.proposal.amount_paise)}</td>
                  <td>{a.rule_hits.filter((h) => h.result === "needs_human").map((h) => label(h.rule)).join(", ")}</td>
                  <td className="num">{a.proposal.confidence}</td>
                  <td>{ago(a.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <h2 style={{ marginTop: 32 }}>Recently decided</h2>
      <div className="table-scroll">
        {decided.length === 0 ? (
          <p className="empty">No decisions yet.</p>
        ) : (
          <table>
            <thead>
              <tr><th>Ticket</th><th>Proposal</th><th className="num">Amount</th><th>Decision</th><th>By</th><th>When</th></tr>
            </thead>
            <tbody>
              {decided.map((a) => (
                <tr key={a.decision_id}>
                  <td><Link href={`/approvals/${a.decision_id}`} className="mono">{a.ticket_id}</Link></td>
                  <td>{label(a.proposal.action)}</td>
                  <td className="num">{money(a.proposal.amount_paise)}</td>
                  <td><Status value={a.human_decision} /></td>
                  <td>{a.decided_by}</td>
                  <td>{ago(a.decided_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}
