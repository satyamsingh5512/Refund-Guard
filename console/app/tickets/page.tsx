import Link from "next/link";
import { api } from "@/lib/api";
import { ago, label } from "@/lib/format";
import type { Ticket } from "@/lib/types";
import { resetDemoAction } from "../actions";
import { Status } from "@/components/Status";

export const dynamic = "force-dynamic";

const FILTERS = ["all", "awaiting_approval", "refunded", "escalated", "replied", "blocked", "rejected"];

export default async function TicketsPage({ searchParams }: { searchParams: Promise<Record<string, string>> }) {
  const query = await searchParams;
  const status = FILTERS.includes(query.status ?? "") && query.status !== "all" ? query.status : undefined;
  const [tickets, demo] = await Promise.all([
    api<Ticket[]>(`/tickets?limit=100${status ? `&status=${status}` : ""}`),
    api<{ demo_enabled: boolean }>("/demo/config"),
  ]);
  const visible = tickets.filter((t) => t.source !== "eval");
  return (
    <>
      <h1>Tickets</h1>
      <p className="sub">Every ticket and where its workflow ended. Escalated tickets need a person to follow up.</p>
      {query.reset === "done" && <p className="notice notice-ok" role="status">Demo data reset to the seed.</p>}
      {query.reset === "failed" && <p className="notice notice-error" role="alert">Reset failed.</p>}

      <nav aria-label="Filter by status" style={{ marginBottom: 12 }}>
        {FILTERS.map((f) => (
          <Link key={f} href={f === "all" ? "/tickets" : `/tickets?status=${f}`}
                aria-current={(status ?? "all") === f ? "page" : undefined}
                style={{ fontWeight: (status ?? "all") === f ? 700 : 400 }}>
            {label(f)}
          </Link>
        ))}
      </nav>

      <div className="table-scroll">
        {visible.length === 0 ? <p className="empty">No tickets yet. <Link href="/submit">Submit one.</Link></p> : (
          <table>
            <thead><tr><th>Ticket</th><th>Customer</th><th>Text</th><th>Status</th><th>Source</th><th>Created</th></tr></thead>
            <tbody>
              {visible.map((t) => (
                <tr key={t.id}>
                  <td><Link href={`/tickets/${t.id}`} className="mono">{t.id}</Link></td>
                  <td className="mono">{t.customer_id}</td>
                  <td className="clip" title={t.text}>{t.text}</td>
                  <td><Status value={t.status} /></td>
                  <td>{t.source}</td>
                  <td>{ago(t.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {demo.demo_enabled && (
        <form action={resetDemoAction} className="panel" style={{ marginTop: 24 }}>
          <h2>Demo reset</h2>
          <p className="hint">Deletes all tickets, proposals and refunds and reloads the synthetic seed data.</p>
          <button type="submit" className="danger">Reset demo data</button>
        </form>
      )}
    </>
  );
}
