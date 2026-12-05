import { label, money, when } from "@/lib/format";
import type { Payment, Refund } from "@/lib/types";
import { Status } from "./Status";

export function PaymentPanel({ payment }: { payment: Payment | null }) {
  if (!payment) {
    return (
      <section className="panel" aria-labelledby="payment-h">
        <h2 id="payment-h">Payment</h2>
        <p className="hint">The proposal does not point at a payment.</p>
      </section>
    );
  }
  return (
    <section className="panel" aria-labelledby="payment-h">
      <h2 id="payment-h">Payment <span className="mono">{payment.id}</span></h2>
      <dl className="facts">
        <dt>Merchant</dt><dd className="mono">{payment.merchant_id}</dd>
        <dt>Amount</dt><dd>{money(payment.amount_paise)}</dd>
        <dt>Already refunded</dt><dd>{money(payment.refunded_paise)}</dd>
        <dt>Refundable</dt><dd>{money(payment.refundable_paise)}</dd>
        <dt>Status</dt><dd><Status value={payment.status} /></dd>
        <dt>Captured</dt><dd>{when(payment.captured_at)}</dd>
        <dt>Method</dt><dd>{label(payment.method)}</dd>
      </dl>
      {payment.items.length > 0 && (
        <>
          <h2 style={{ marginTop: 16 }}>Items</h2>
          <ul className="plain">
            {payment.items.map((i) => <li key={i.sku}>{i.name}: {money(i.amount_paise)}</li>)}
          </ul>
        </>
      )}
    </section>
  );
}

export function RefundList({ refunds, title }: { refunds: Refund[]; title: string }) {
  return (
    <section className="panel" aria-label={title}>
      <h2>{title}</h2>
      {refunds.length === 0 ? <p className="hint">None.</p> : (
        <ul className="plain">
          {refunds.map((r) => (
            <li key={r.id}>
              <span className="mono">{r.id}</span>: {money(r.amount_paise)} on <span className="mono">{r.payment_id}</span>,{" "}
              <Status value={r.status} /> {when(r.created_at)}, approved by {r.approved_by}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
