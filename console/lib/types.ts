export type RuleHit = { rule: string; result: string; detail: string };

export type Proposal = {
  id: number;
  ticket_id: string;
  action: "full_refund" | "partial_refund" | "no_refund" | "escalate";
  amount_paise: number;
  payment_id: string | null;
  category: string;
  reasoning: string | null;
  evidence: string[];
  policy_refs: string[];
  confidence: number;
  customer_reply: string;
  model: string;
  prompt_version: string;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number | null;
  latency_ms: number | null;
  trace_url: string | null;
  created_at: string;
};

export type Approval = {
  decision_id: number;
  ticket_id: string;
  ticket_text: string;
  ticket_status: string;
  customer_id: string;
  customer_name: string;
  policy_result: string;
  rule_hits: RuleHit[];
  human_decision: string | null;
  decision_note: string | null;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string;
  proposal: Proposal;
};

export type Refund = {
  id: string;
  payment_id: string;
  amount_paise: number;
  reason: string;
  status: string;
  approved_by: string;
  ticket_id: string | null;
  created_at: string;
};

export type Item = { sku: string; name: string; amount_paise: number };

export type Payment = {
  id: string;
  customer_id: string;
  merchant_id: string;
  amount_paise: number;
  refunded_paise: number;
  refundable_paise: number;
  status: string;
  captured_at: string | null;
  method: string;
  description: string | null;
  items: Item[];
  refunds: Refund[];
};

export type ApprovalDetail = { approval: Approval; payment: Payment | null; customer_refunds: Refund[] };

export type Ticket = {
  id: string;
  customer_id: string;
  text: string;
  channel: string;
  status: string;
  source: string;
  workflow_id: string;
  created_at: string;
  updated_at: string;
};

export type Decision = {
  id: number;
  proposal_id: number;
  policy_result: string;
  rule_hits: RuleHit[];
  human_decision: string | null;
  decision_note: string | null;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string;
};

export type TicketDetail = { ticket: Ticket; proposal: Proposal | null; decision: Decision | null; refunds: Refund[] };

export type DemoCustomer = { id: string; name: string; recent_payments: Payment[] };
