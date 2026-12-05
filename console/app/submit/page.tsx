import { api } from "@/lib/api";
import { label, money, when } from "@/lib/format";
import type { DemoCustomer } from "@/lib/types";
import { submitTicketAction } from "../actions";
import { Examples } from "@/components/Examples";

export const dynamic = "force-dynamic";

const ERRORS: Record<string, string> = {
  missing: "Pick a customer and write the ticket text.",
  workflow_unavailable: "The ticket was saved but the workflow engine is not reachable. Try again in a moment.",
  not_found: "That customer does not exist.",
};

export default async function SubmitPage({ searchParams }: { searchParams: Promise<Record<string, string>> }) {
  const query = await searchParams;
  const customers = await api<DemoCustomer[]>("/demo/customers");
  return (
    <>
      <h1>Submit a ticket</h1>
      <p className="sub">Write as the customer. The agent reads the real (synthetic) payment records before it proposes anything.</p>
      {query.error && <p className="notice notice-error" role="alert">{ERRORS[query.error] ?? "Could not submit the ticket."}</p>}
      <div className="grid">
        <form action={submitTicketAction} className="panel">
          <p className="hint">Start from an example, or write your own.</p>
          <Examples />
          <div className="field">
            <label htmlFor="customer_id">Customer</label>
            <select id="customer_id" name="customer_id" required defaultValue="cus_001">
              {customers.map((c) => <option key={c.id} value={c.id}>{c.id}: {c.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="text">Ticket</label>
            <textarea id="text" name="text" required maxLength={4000} />
            <p className="hint">Up to 4,000 characters.</p>
          </div>
          <button type="submit" className="primary">Submit ticket</button>
        </form>
        <section className="panel" aria-labelledby="pay-h">
          <h2 id="pay-h">Recent payments of the first customers</h2>
          {customers.slice(0, 3).map((c) => (
            <div key={c.id} style={{ marginBottom: 12 }}>
              <strong>{c.id}</strong> {c.name}
              <ul className="plain">
                {c.recent_payments.slice(0, 4).map((p) => (
                  <li key={p.id}>
                    <span className="mono">{p.id}</span> {money(p.amount_paise)} at <span className="mono">{p.merchant_id}</span>,{" "}
                    {label(p.status)}, {when(p.captured_at)}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </section>
      </div>
    </>
  );
}
