package com.refundguard.payments.ticket;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.api.Ids;
import com.refundguard.payments.audit.AuditLog;
import com.refundguard.payments.config.RefundGuardProperties;
import com.refundguard.payments.payment.PaymentQueries;
import com.refundguard.payments.workflow.WorkflowGateway;
import com.refundguard.payments.workflow.WorkflowGateway.WorkflowUnavailableException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;

@Service
public class TicketService {

    public static final Set<String> STATUSES = Set.of(
            "received", "running", "awaiting_approval", "refunded", "rejected", "escalated",
            "replied", "blocked", "failed", "start_failed");
    private static final Set<String> CHANNELS = Set.of("web", "email", "chat", "phone");

    private final JdbcClient jdbc;
    private final PaymentQueries payments;
    private final WorkflowGateway workflows;
    private final AuditLog audit;
    private final int maxTextLength;

    public TicketService(JdbcClient jdbc, PaymentQueries payments, WorkflowGateway workflows, AuditLog audit,
                         RefundGuardProperties props) {
        this.jdbc = jdbc;
        this.payments = payments;
        this.workflows = workflows;
        this.audit = audit;
        this.maxTextLength = props.ticket().maxTextLength();
    }

    public record TicketView(String id, String customerId, String text, String channel, String status,
                             String source, String workflowId, Instant createdAt, Instant updatedAt) {
    }

    public record CreateResult(TicketView ticket, boolean workflowStarted) {
    }

    /**
     * Stores the ticket and starts its workflow with id refund-&lt;ticket_id&gt;.
     * If the caller passes a client reference, the ticket id is derived from it, so resubmitting the
     * same ticket returns the existing one and Temporal refuses to start a second workflow.
     */
    public CreateResult create(String customerId, String text, String channel, String clientRef, String source,
                               String actor) {
        if (text == null || text.isBlank() || text.length() > maxTextLength) {
            throw new IllegalArgumentException("text must be 1-" + maxTextLength + " characters");
        }
        String ch = channel == null ? "web" : channel;
        if (!CHANNELS.contains(ch)) {
            throw new IllegalArgumentException("unknown channel");
        }
        if (!payments.customerExists(customerId)) {
            throw ApiException.notFound("customer");
        }
        String ticketId = clientRef == null || clientRef.isBlank()
                ? Ids.newId("tkt")
                : "tkt_" + sha256(customerId + ":" + clientRef).substring(0, 16);
        String workflowId = "refund-" + ticketId;

        jdbc.sql("""
                        INSERT INTO tickets (id, customer_id, text, channel, status, source, workflow_id)
                        VALUES (:id, :customerId, :text, :channel, 'received', :source, :workflowId)
                        ON CONFLICT (id) DO NOTHING
                        """)
                .param("id", ticketId)
                .param("customerId", customerId)
                .param("text", text)
                .param("channel", ch)
                .param("source", source)
                .param("workflowId", workflowId)
                .update();

        TicketView ticket = get(ticketId).orElseThrow();
        if (!ticket.customerId().equals(customerId)) {
            throw new ApiException(HttpStatus.CONFLICT, "ticket_conflict", "client_ref already used");
        }
        boolean started;
        try {
            started = workflows.startRefundWorkflow(workflowId, ticketId);
        } catch (WorkflowUnavailableException e) {
            setStatus(ticketId, "start_failed", "system", Map.of("error", "temporal_unavailable"));
            throw new ApiException(HttpStatus.SERVICE_UNAVAILABLE, "workflow_unavailable",
                    "Ticket saved but the workflow could not start. Retry with the same client_ref.");
        }
        if (started && "start_failed".equals(ticket.status())) {
            setStatus(ticketId, "received", "system", Map.of());
        }
        audit.record(actor, "ticket_submitted", "ticket", ticketId,
                Map.of("workflow_id", workflowId, "workflow_started", started));
        return new CreateResult(get(ticketId).orElseThrow(), started);
    }

    public Optional<TicketView> get(String id) {
        return jdbc.sql("""
                        SELECT id, customer_id, text, channel, status, source, workflow_id, created_at, updated_at
                          FROM tickets WHERE id = :id
                        """)
                .param("id", id)
                .query(TicketService::map)
                .optional();
    }

    public List<TicketView> list(String status, int limit) {
        String where = status == null ? "" : " WHERE status = :status";
        var spec = jdbc.sql("""
                SELECT id, customer_id, text, channel, status, source, workflow_id, created_at, updated_at
                  FROM tickets""" + where + " ORDER BY created_at DESC LIMIT :limit")
                .param("limit", limit);
        if (status != null) {
            spec = spec.param("status", status);
        }
        return spec.query(TicketService::map).list();
    }

    public void setStatus(String ticketId, String status, String actor, Map<String, ?> details) {
        if (!STATUSES.contains(status)) {
            throw new IllegalArgumentException("unknown status " + status);
        }
        int updated = jdbc.sql("UPDATE tickets SET status = :status, updated_at = now() WHERE id = :id")
                .param("status", status)
                .param("id", ticketId)
                .update();
        if (updated == 0) {
            throw ApiException.notFound("ticket");
        }
        audit.record(actor, "ticket_status", "ticket", ticketId, Map.of("status", status, "details", details));
    }

    private static TicketView map(ResultSet rs, int n) throws SQLException {
        return new TicketView(rs.getString("id"), rs.getString("customer_id"), rs.getString("text"),
                rs.getString("channel"), rs.getString("status"), rs.getString("source"),
                rs.getString("workflow_id"), ts(rs, "created_at"), ts(rs, "updated_at"));
    }

    private static Instant ts(ResultSet rs, String col) throws SQLException {
        OffsetDateTime t = rs.getObject(col, OffsetDateTime.class);
        return t == null ? null : t.toInstant();
    }

    private static String sha256(String s) {
        try {
            return HexFormat.of().formatHex(
                    MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
