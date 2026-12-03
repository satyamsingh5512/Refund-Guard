package com.refundguard.payments.payment;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

@Repository
public class PaymentQueries {

    private final JdbcClient jdbc;
    private final ObjectMapper json;

    public PaymentQueries(JdbcClient jdbc, ObjectMapper json) {
        this.jdbc = jdbc;
        this.json = json;
    }

    public record RefundView(String id, String paymentId, long amountPaise, String reason, String status,
                             String approvedBy, String ticketId, Instant createdAt) {
    }

    public record PaymentView(String id, String customerId, String merchantId, long amountPaise,
                              long refundedPaise, long refundablePaise, String currency, String status,
                              Instant capturedAt, String method, String description, JsonNode items,
                              List<RefundView> refunds) {
    }

    public record CustomerView(String id, String name, boolean riskFlag, Instant createdAt) {
    }

    private static final String PAYMENT_COLUMNS = """
            id, customer_id, merchant_id, amount_paise, refunded_paise, currency, status,
            captured_at, method, description, items_json::text AS items_json
            """;

    public Optional<PaymentView> payment(String id) {
        return jdbc.sql("SELECT " + PAYMENT_COLUMNS + " FROM payments WHERE id = :id")
                .param("id", id)
                .query((rs, n) -> mapPayment(rs, refundsForPayment(rs.getString("id"))))
                .optional();
    }

    public List<PaymentView> customerPayments(String customerId, int days) {
        return jdbc.sql("SELECT " + PAYMENT_COLUMNS + """
                         FROM payments
                        WHERE customer_id = :customerId
                          AND (captured_at IS NULL OR captured_at >= now() - make_interval(days => :days))
                        ORDER BY captured_at DESC NULLS LAST
                        LIMIT 50
                        """)
                .param("customerId", customerId)
                .param("days", days)
                .query((rs, n) -> mapPayment(rs, List.of()))
                .list()
                .stream()
                .map(p -> withRefunds(p, refundsForPayment(p.id())))
                .toList();
    }

    public List<RefundView> customerRefunds(String customerId) {
        return jdbc.sql("""
                        SELECT r.id, r.payment_id, r.amount_paise, r.reason, r.status, r.approved_by,
                               r.ticket_id, r.created_at
                          FROM refunds r
                          JOIN payments p ON p.id = r.payment_id
                         WHERE p.customer_id = :customerId
                         ORDER BY r.created_at DESC
                         LIMIT 50
                        """)
                .param("customerId", customerId)
                .query(PaymentQueries::mapRefund)
                .list();
    }

    public Optional<RefundView> refund(String id) {
        return jdbc.sql("""
                        SELECT id, payment_id, amount_paise, reason, status, approved_by, ticket_id, created_at
                          FROM refunds WHERE id = :id
                        """)
                .param("id", id)
                .query(PaymentQueries::mapRefund)
                .optional();
    }

    public Optional<CustomerView> customer(String id) {
        return jdbc.sql("SELECT id, name, risk_flag, created_at FROM customers WHERE id = :id")
                .param("id", id)
                .query((rs, n) -> new CustomerView(rs.getString("id"), rs.getString("name"),
                        rs.getBoolean("risk_flag"), instant(rs, "created_at")))
                .optional();
    }

    public boolean customerExists(String id) {
        return jdbc.sql("SELECT count(*) FROM customers WHERE id = :id").param("id", id)
                .query(Long.class).single() > 0;
    }

    private List<RefundView> refundsForPayment(String paymentId) {
        return jdbc.sql("""
                        SELECT id, payment_id, amount_paise, reason, status, approved_by, ticket_id, created_at
                          FROM refunds WHERE payment_id = :paymentId ORDER BY created_at
                        """)
                .param("paymentId", paymentId)
                .query(PaymentQueries::mapRefund)
                .list();
    }

    private PaymentView mapPayment(ResultSet rs, List<RefundView> refunds) throws SQLException {
        long amount = rs.getLong("amount_paise");
        long refunded = rs.getLong("refunded_paise");
        return new PaymentView(
                rs.getString("id"), rs.getString("customer_id"), rs.getString("merchant_id"),
                amount, refunded, amount - refunded, rs.getString("currency"), rs.getString("status"),
                instant(rs, "captured_at"), rs.getString("method"), rs.getString("description"),
                json.readTree(rs.getString("items_json")), refunds);
    }

    private static PaymentView withRefunds(PaymentView p, List<RefundView> refunds) {
        return new PaymentView(p.id(), p.customerId(), p.merchantId(), p.amountPaise(), p.refundedPaise(),
                p.refundablePaise(), p.currency(), p.status(), p.capturedAt(), p.method(), p.description(),
                p.items(), refunds);
    }

    private static RefundView mapRefund(ResultSet rs, int n) throws SQLException {
        return new RefundView(rs.getString("id"), rs.getString("payment_id"), rs.getLong("amount_paise"),
                rs.getString("reason"), rs.getString("status"), rs.getString("approved_by"),
                rs.getString("ticket_id"), instant(rs, "created_at"));
    }

    static Instant instant(ResultSet rs, String column) throws SQLException {
        OffsetDateTime t = rs.getObject(column, OffsetDateTime.class);
        return t == null ? null : t.toInstant();
    }
}
