package com.refundguard.payments.approval;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.audit.AuditLog;
import com.refundguard.payments.payment.PaymentQueries;
import com.refundguard.payments.payment.PaymentQueries.PaymentView;
import com.refundguard.payments.payment.PaymentQueries.RefundView;
import com.refundguard.payments.ticket.ProposalService;
import com.refundguard.payments.ticket.ProposalService.ProposalView;
import com.refundguard.payments.workflow.WorkflowGateway;
import com.refundguard.payments.workflow.WorkflowGateway.WorkflowUnavailableException;
import io.micrometer.core.instrument.MeterRegistry;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

@Service
public class ApprovalService {

    private final JdbcClient jdbc;
    private final TransactionTemplate tx;
    private final ObjectMapper json;
    private final ProposalService proposals;
    private final PaymentQueries payments;
    private final WorkflowGateway workflows;
    private final AuditLog audit;
    private final MeterRegistry metrics;

    public ApprovalService(JdbcClient jdbc, TransactionTemplate tx, ObjectMapper json, ProposalService proposals,
                           PaymentQueries payments, WorkflowGateway workflows, AuditLog audit,
                           MeterRegistry metrics) {
        this.jdbc = jdbc;
        this.tx = tx;
        this.json = json;
        this.proposals = proposals;
        this.payments = payments;
        this.workflows = workflows;
        this.audit = audit;
        this.metrics = metrics;
    }

    public record ApprovalItem(long decisionId, String ticketId, String ticketText, String ticketStatus,
                               String customerId, String customerName, String policyResult, JsonNode ruleHits,
                               String humanDecision, String decisionNote, String decidedBy, Instant decidedAt,
                               Instant createdAt, ProposalView proposal) {
    }

    public record ApprovalDetail(ApprovalItem approval, PaymentView payment, List<RefundView> customerRefunds) {
    }

    private static final String SELECT = """
            SELECT d.id AS decision_id, d.proposal_id, d.policy_result, d.rule_hits_json::text AS rule_hits,
                   d.human_decision, d.decision_note, d.decided_by, d.decided_at, d.created_at,
                   t.id AS ticket_id, t.text AS ticket_text, t.status AS ticket_status, t.workflow_id,
                   c.id AS customer_id, c.name AS customer_name
              FROM decisions d
              JOIN proposals p ON p.id = d.proposal_id
              JOIN tickets t ON t.id = p.ticket_id
              JOIN customers c ON c.id = t.customer_id
            """;

    public List<ApprovalItem> list(String status, int limit) {
        String where = switch (status) {
            case "pending" -> "WHERE d.policy_result = 'needs_human' AND d.human_decision IS NULL";
            case "decided" -> "WHERE d.human_decision IS NOT NULL";
            case "all" -> "WHERE d.policy_result = 'needs_human'";
            default -> throw new IllegalArgumentException("status must be pending, decided or all");
        };
        String order = "pending".equals(status) ? "d.created_at ASC" : "COALESCE(d.decided_at, d.created_at) DESC";
        return jdbc.sql(SELECT + where + " ORDER BY " + order + " LIMIT :limit")
                .param("limit", limit)
                .query((rs, n) -> mapItem(rs))
                .list();
    }

    public ApprovalDetail detail(long decisionId) {
        ApprovalItem item = jdbc.sql(SELECT + "WHERE d.id = :id").param("id", decisionId)
                .query((rs, n) -> mapItem(rs)).optional()
                .orElseThrow(() -> ApiException.notFound("approval"));
        PaymentView payment = item.proposal().paymentId() == null ? null
                : payments.payment(item.proposal().paymentId()).orElse(null);
        return new ApprovalDetail(item, payment, payments.customerRefunds(item.customerId()));
    }

    /**
     * Records the approver's decision and signals the waiting workflow, in one database transaction.
     * If the signal fails (the workflow already timed out or finished), the transaction rolls back and the
     * approver gets a 409, so the database never says "approved" for a refund that will not run.
     */
    public ApprovalItem decide(long decisionId, boolean approved, String note, String approver) {
        tx.executeWithoutResult(status -> {
            record Row(String policyResult, String humanDecision, String workflowId, String ticketId,
                       Instant createdAt) {
            }
            Row row = jdbc.sql("""
                            SELECT d.policy_result, d.human_decision, t.workflow_id, t.id AS ticket_id, d.created_at
                              FROM decisions d
                              JOIN proposals p ON p.id = d.proposal_id
                              JOIN tickets t ON t.id = p.ticket_id
                             WHERE d.id = :id
                               FOR UPDATE OF d
                            """)
                    .param("id", decisionId)
                    .query((rs, n) -> new Row(rs.getString("policy_result"), rs.getString("human_decision"),
                            rs.getString("workflow_id"), rs.getString("ticket_id"),
                            rs.getObject("created_at", OffsetDateTime.class).toInstant()))
                    .optional()
                    .orElseThrow(() -> ApiException.notFound("approval"));
            if (!"needs_human".equals(row.policyResult())) {
                throw new ApiException(HttpStatus.CONFLICT, "not_awaiting_approval",
                        "This proposal did not need a human decision");
            }
            if (row.humanDecision() != null) {
                throw new ApiException(HttpStatus.CONFLICT, "already_decided",
                        "Already decided: " + row.humanDecision());
            }
            jdbc.sql("""
                            UPDATE decisions SET human_decision = :decision, decision_note = :note,
                                   decided_by = :approver, decided_at = now()
                             WHERE id = :id
                            """)
                    .param("decision", approved ? "approved" : "rejected")
                    .param("note", note)
                    .param("approver", approver)
                    .param("id", decisionId)
                    .update();
            audit.record(approver, approved ? "approval_approved" : "approval_rejected", "decision",
                    Long.toString(decisionId), Map.of("ticket_id", row.ticketId(), "note", String.valueOf(note)));
            try {
                workflows.signalDecision(row.workflowId(), approved, approver);
            } catch (WorkflowUnavailableException e) {
                throw new ApiException(HttpStatus.CONFLICT, "workflow_not_waiting",
                        "The workflow is no longer waiting for a decision");
            }
            metrics.timer("refundguard_approval_wait", "decision", approved ? "approved" : "rejected")
                    .record(Duration.between(row.createdAt(), Instant.now()));
        });
        return detail(decisionId).approval();
    }

    private ApprovalItem mapItem(java.sql.ResultSet rs) throws java.sql.SQLException {
        ProposalView proposal = proposals.byId(rs.getLong("proposal_id")).orElseThrow();
        OffsetDateTime decidedAt = rs.getObject("decided_at", OffsetDateTime.class);
        return new ApprovalItem(rs.getLong("decision_id"), rs.getString("ticket_id"), rs.getString("ticket_text"),
                rs.getString("ticket_status"), rs.getString("customer_id"), rs.getString("customer_name"),
                rs.getString("policy_result"), json.readTree(rs.getString("rule_hits")),
                rs.getString("human_decision"), rs.getString("decision_note"), rs.getString("decided_by"),
                decidedAt == null ? null : decidedAt.toInstant(),
                rs.getObject("created_at", OffsetDateTime.class).toInstant(), proposal);
    }
}
