package com.refundguard.payments.ticket;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.audit.AuditLog;
import io.micrometer.core.instrument.MeterRegistry;
import java.math.BigDecimal;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

/**
 * Stores agent proposals. One per ticket: the first stored proposal wins, so a retried agent run
 * (which may produce a different answer) cannot replace the proposal a human already reviewed.
 */
@Service
public class ProposalService {

    public static final Set<String> ACTIONS = Set.of("full_refund", "partial_refund", "no_refund", "escalate");
    public static final Set<String> CATEGORIES =
            Set.of("duplicate_charge", "not_received", "quality", "fraud_claim", "other");

    private final JdbcClient jdbc;
    private final ObjectMapper json;
    private final AuditLog audit;
    private final MeterRegistry metrics;

    public ProposalService(JdbcClient jdbc, ObjectMapper json, AuditLog audit, MeterRegistry metrics) {
        this.jdbc = jdbc;
        this.json = json;
        this.audit = audit;
        this.metrics = metrics;
    }

    public record NewProposal(String ticketId, String action, long amountPaise, String paymentId, String category,
                              String reasoning, List<String> evidence, List<String> policyRefs,
                              double confidence, String customerReply, String model, String promptVersion,
                              int tokensIn, int tokensOut, BigDecimal costUsd, Integer latencyMs,
                              String traceUrl) {
    }

    public record ProposalView(long id, String ticketId, String action, long amountPaise, String paymentId,
                               String category, String reasoning, JsonNode evidence, JsonNode policyRefs,
                               BigDecimal confidence, String customerReply, String model, String promptVersion,
                               int tokensIn, int tokensOut, BigDecimal costUsd, Integer latencyMs,
                               String traceUrl, Instant createdAt) {
    }

    public record StoreResult(ProposalView proposal, boolean created) {
    }

    public StoreResult store(NewProposal p, String actor) {
        if (!ACTIONS.contains(p.action())) {
            throw new IllegalArgumentException("unknown action");
        }
        if (!CATEGORIES.contains(p.category())) {
            throw new IllegalArgumentException("unknown category");
        }
        if (p.confidence() < 0 || p.confidence() > 1) {
            throw new IllegalArgumentException("confidence must be within [0, 1]");
        }
        if (p.amountPaise() < 0) {
            throw new IllegalArgumentException("amount_paise must be >= 0");
        }
        jdbc.sql("SELECT 1 FROM tickets WHERE id = :id").param("id", p.ticketId()).query(Integer.class)
                .optional().orElseThrow(() -> ApiException.notFound("ticket"));

        int inserted = jdbc.sql("""
                        INSERT INTO proposals (ticket_id, action, amount_paise, payment_id, category, reasoning,
                                               evidence_json, policy_refs, confidence, customer_reply, model,
                                               prompt_version, tokens_in, tokens_out, cost_usd, latency_ms,
                                               trace_url)
                        VALUES (:ticketId, :action, :amount, :paymentId, :category, :reasoning,
                                CAST(:evidence AS jsonb), CAST(:policyRefs AS jsonb), :confidence, :reply, :model,
                                :promptVersion, :tokensIn, :tokensOut, :cost, :latency, :traceUrl)
                        ON CONFLICT (ticket_id) DO NOTHING
                        """)
                .param("ticketId", p.ticketId())
                .param("action", p.action())
                .param("amount", p.amountPaise())
                .param("paymentId", p.paymentId())
                .param("category", p.category())
                .param("reasoning", p.reasoning())
                .param("evidence", json.writeValueAsString(p.evidence() == null ? List.of() : p.evidence()))
                .param("policyRefs", json.writeValueAsString(p.policyRefs() == null ? List.of() : p.policyRefs()))
                .param("confidence", BigDecimal.valueOf(p.confidence()))
                .param("reply", p.customerReply() == null ? "" : p.customerReply())
                .param("model", p.model())
                .param("promptVersion", p.promptVersion())
                .param("tokensIn", p.tokensIn())
                .param("tokensOut", p.tokensOut())
                .param("cost", p.costUsd())
                .param("latency", p.latencyMs())
                .param("traceUrl", p.traceUrl())
                .update();

        ProposalView stored = byTicket(p.ticketId()).orElseThrow();
        if (inserted == 1) {
            audit.record(actor, "proposal_stored", "proposal", Long.toString(stored.id()),
                    Map.of("ticket_id", p.ticketId(), "action", p.action(), "amount_paise", p.amountPaise(),
                            "model", p.model(), "prompt_version", p.promptVersion()));
            metrics.counter("refundguard_proposals_total", "action", p.action()).increment();
            if (p.costUsd() != null) {
                metrics.summary("refundguard_proposal_cost_usd").record(p.costUsd().doubleValue());
            }
            metrics.summary("refundguard_proposal_tokens").record(p.tokensIn() + p.tokensOut());
        }
        return new StoreResult(stored, inserted == 1);
    }

    public Optional<ProposalView> byTicket(String ticketId) {
        return jdbc.sql(SELECT + " WHERE ticket_id = :ticketId").param("ticketId", ticketId)
                .query(this::map).optional();
    }

    public Optional<ProposalView> byId(long id) {
        return jdbc.sql(SELECT + " WHERE id = :id").param("id", id).query(this::map).optional();
    }

    private static final String SELECT = """
            SELECT id, ticket_id, action, amount_paise, payment_id, category, reasoning,
                   evidence_json::text AS evidence_json, policy_refs::text AS policy_refs, confidence,
                   customer_reply, model, prompt_version, tokens_in, tokens_out, cost_usd, latency_ms,
                   trace_url, created_at
              FROM proposals""";

    private ProposalView map(ResultSet rs, int n) throws SQLException {
        OffsetDateTime created = rs.getObject("created_at", OffsetDateTime.class);
        return new ProposalView(rs.getLong("id"), rs.getString("ticket_id"), rs.getString("action"),
                rs.getLong("amount_paise"), rs.getString("payment_id"), rs.getString("category"),
                rs.getString("reasoning"), json.readTree(rs.getString("evidence_json")),
                json.readTree(rs.getString("policy_refs")), rs.getBigDecimal("confidence"),
                rs.getString("customer_reply"), rs.getString("model"), rs.getString("prompt_version"),
                rs.getInt("tokens_in"), rs.getInt("tokens_out"), rs.getBigDecimal("cost_usd"),
                (Integer) rs.getObject("latency_ms"), rs.getString("trace_url"),
                created == null ? null : created.toInstant());
    }
}
