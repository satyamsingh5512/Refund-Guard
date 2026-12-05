import { label, money } from "@/lib/format";
import type { Proposal, RuleHit } from "@/lib/types";
import { Status } from "./Status";

export function ProposalPanel({ proposal, ruleHits, policyResult }: {
  proposal: Proposal;
  ruleHits?: RuleHit[];
  policyResult?: string | null;
}) {
  return (
    <section className="panel" aria-labelledby="proposal-h">
      <h2 id="proposal-h">Agent proposal</h2>
      <dl className="facts">
        <dt>Action</dt><dd><Status value={proposal.action} /></dd>
        <dt>Amount</dt><dd>{money(proposal.amount_paise)}</dd>
        <dt>Payment</dt><dd className="mono">{proposal.payment_id ?? "-"}</dd>
        <dt>Category</dt><dd>{label(proposal.category)}</dd>
        <dt>Confidence</dt><dd>{proposal.confidence}</dd>
        {policyResult && (<><dt>Policy result</dt><dd><Status value={policyResult} /></dd></>)}
        <dt>Model</dt><dd className="mono">{proposal.model} / prompt {proposal.prompt_version}</dd>
        <dt>Usage</dt>
        <dd>
          {proposal.tokens_in + proposal.tokens_out} tokens
          {proposal.cost_usd != null ? `, $${Number(proposal.cost_usd).toFixed(5)}` : ", cost unknown"}
          {proposal.latency_ms != null ? `, ${(proposal.latency_ms / 1000).toFixed(1)} s` : ""}
        </dd>
        <dt>Trace</dt>
        <dd>{proposal.trace_url
          ? <a href={proposal.trace_url} target="_blank" rel="noopener noreferrer">Open in Langfuse</a>
          : "Tracing not configured"}</dd>
      </dl>

      <h2 style={{ marginTop: 16 }}>Evidence the agent cited</h2>
      {proposal.evidence.length ? (
        <ul className="plain">{proposal.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>
      ) : <p className="hint">None.</p>}

      {proposal.policy_refs.length > 0 && (
        <>
          <h2 style={{ marginTop: 16 }}>Policy sections</h2>
          <ul className="plain">{proposal.policy_refs.map((r) => <li key={r} className="mono">{r}</li>)}</ul>
        </>
      )}

      {ruleHits && ruleHits.length > 0 && (
        <>
          <h2 style={{ marginTop: 16 }}>Policy rules that fired</h2>
          <ul className="plain">
            {ruleHits.map((h) => (
              <li key={h.rule}><Status value={h.result} /> {label(h.rule)}: {h.detail}</li>
            ))}
          </ul>
        </>
      )}

      <h2 style={{ marginTop: 16 }}>Reply the customer would get</h2>
      <p className="ticket-text">{proposal.customer_reply}</p>

      {proposal.reasoning && (
        <details style={{ marginTop: 12 }}>
          <summary>Agent notes</summary>
          <p className="hint">{proposal.reasoning}</p>
        </details>
      )}
    </section>
  );
}
