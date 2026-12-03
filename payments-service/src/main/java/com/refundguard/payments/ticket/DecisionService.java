package com.refundguard.payments.ticket;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.audit.AuditLog;
import io.micrometer.core.instrument.MeterRegistry;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

/** The policy verdict for a proposal, and later the human decision on it. One decision per proposal. */
@Service
public class DecisionService {

    public static final Set<String> RESULTS = Set.of("auto_approve", "needs_human", "block", "no_action");

    private final JdbcClient jdbc;
    private final ObjectMapper json;
    private final AuditLog audit;
    private final MeterRegistry metrics;

    public DecisionService(JdbcClient jdbc, ObjectMapper json, AuditLog audit, MeterRegistry metrics) {
        this.jdbc = jdbc;
        this.json = json;
        this.audit = audit;
        this.metrics = metrics;
    }

    public record DecisionView(long id, long proposalId, String policyResult, JsonNode ruleHits,
                               String humanDecision, String decisionNote, String decidedBy, Instant decidedAt,
                               Instant createdAt) {
    }

    public DecisionView record(long proposalId, String policyResult, JsonNode ruleHits, String actor) {
        if (!RESULTS.contains(policyResult)) {
            throw new IllegalArgumentException("unknown policy_result");
        }
        jdbc.sql("SELECT 1 FROM proposals WHERE id = :id").param("id", proposalId).query(Integer.class)
                .optional().orElseThrow(() -> ApiException.notFound("proposal"));
        int inserted = jdbc.sql("""
                        INSERT INTO decisions (proposal_id, policy_result, rule_hits_json)
                        VALUES (:proposalId, :result, CAST(:hits AS jsonb))
                        ON CONFLICT (proposal_id) DO NOTHING
                        """)
                .param("proposalId", proposalId)
                .param("result", policyResult)
                .param("hits", json.writeValueAsString(ruleHits == null ? json.createArrayNode() : ruleHits))
                .update();
        DecisionView view = byProposal(proposalId).orElseThrow();
        if (inserted == 1) {
            audit.record(actor, "policy_decision", "decision", Long.toString(view.id()),
                    Map.of("proposal_id", proposalId, "policy_result", policyResult));
            metrics.counter("refundguard_policy_decisions_total", "result", policyResult).increment();
        }
        return view;
    }

    /** Called by the workflow's 24-hour timer. Only changes a decision nobody has made yet. */
    public DecisionView expire(long decisionId, String actor) {
        int updated = jdbc.sql("""
                        UPDATE decisions
                           SET human_decision = 'timed_out', decided_by = 'system:approval-timer', decided_at = now()
                         WHERE id = :id AND human_decision IS NULL AND policy_result = 'needs_human'
                        """)
                .param("id", decisionId)
                .update();
        if (updated == 1) {
            audit.record(actor, "approval_timed_out", "decision", Long.toString(decisionId), Map.of());
        }
        return byId(decisionId).orElseThrow(() -> ApiException.notFound("decision"));
    }

    public Optional<DecisionView> byProposal(long proposalId) {
        return jdbc.sql(SELECT + " WHERE proposal_id = :id").param("id", proposalId).query(this::map).optional();
    }

    public Optional<DecisionView> byId(long id) {
        return jdbc.sql(SELECT + " WHERE id = :id").param("id", id).query(this::map).optional();
    }

    private static final String SELECT = """
            SELECT id, proposal_id, policy_result, rule_hits_json::text AS rule_hits, human_decision,
                   decision_note, decided_by, decided_at, created_at
              FROM decisions""";

    DecisionView map(ResultSet rs, int n) throws SQLException {
        return new DecisionView(rs.getLong("id"), rs.getLong("proposal_id"), rs.getString("policy_result"),
                json.readTree(rs.getString("rule_hits")), rs.getString("human_decision"),
                rs.getString("decision_note"), rs.getString("decided_by"), ts(rs, "decided_at"),
                ts(rs, "created_at"));
    }

    private static Instant ts(ResultSet rs, String col) throws SQLException {
        OffsetDateTime t = rs.getObject(col, OffsetDateTime.class);
        return t == null ? null : t.toInstant();
    }
}
