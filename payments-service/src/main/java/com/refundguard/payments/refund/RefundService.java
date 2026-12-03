package com.refundguard.payments.refund;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.api.Ids;
import com.refundguard.payments.audit.AuditLog;
import com.refundguard.payments.config.RefundGuardProperties;
import io.micrometer.core.instrument.MeterRegistry;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import java.util.regex.Pattern;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import tools.jackson.core.type.TypeReference;
import tools.jackson.databind.ObjectMapper;

/**
 * Creates refunds exactly once per idempotency key.
 *
 * <p>Everything happens in one database transaction: claim the idempotency key, lock the payment row,
 * check the hard limits, insert the refund, bump payments.refunded_paise, write both ledger legs,
 * write the audit row, and store the response against the key. A concurrent request with the same key
 * blocks on the key's primary-key index until the first transaction commits, then reads its stored
 * response. Business rejections are stored too, so a retry always gets the first answer.
 */
@Service
public class RefundService {

    private static final Pattern KEY_PATTERN = Pattern.compile("[A-Za-z0-9_\\-:.]{8,200}");

    private final JdbcClient jdbc;
    private final TransactionTemplate tx;
    private final ObjectMapper json;
    private final AuditLog audit;
    private final RefundGuardProperties props;
    private final MeterRegistry metrics;

    public RefundService(JdbcClient jdbc, TransactionTemplate tx, ObjectMapper json, AuditLog audit,
                         RefundGuardProperties props, MeterRegistry metrics) {
        this.jdbc = jdbc;
        this.tx = tx;
        this.json = json;
        this.audit = audit;
        this.props = props;
        this.metrics = metrics;
    }

    public record RefundRequest(String paymentId, String customerId, long amountPaise, String reason,
                                String approvedBy, String ticketId) {
    }

    /** The HTTP status and body to return, plus whether this was a replay of an earlier request. */
    public record RefundOutcome(int statusCode, Map<String, Object> body, boolean replayed) {
    }

    private record LockedPayment(String id, String customerId, String merchantId, long amountPaise,
                                 long refundedPaise, String status) {
    }

    public RefundOutcome createRefund(String idempotencyKey, RefundRequest req, String actor) {
        if (idempotencyKey == null || !KEY_PATTERN.matcher(idempotencyKey).matches()) {
            throw new ApiException(HttpStatus.BAD_REQUEST, "invalid_idempotency_key",
                    "Idempotency-Key must be 8-200 characters of [A-Za-z0-9_-:.]");
        }
        String requestHash = hash(req);
        RefundOutcome outcome = tx.execute(status -> createInTransaction(idempotencyKey, requestHash, req, actor));
        metrics.counter("refundguard_refund_requests_total",
                "outcome", outcome.replayed() ? "replayed" : (outcome.statusCode() == 201 ? "created" : "rejected"))
                .increment();
        return outcome;
    }

    private RefundOutcome createInTransaction(String key, String requestHash, RefundRequest req, String actor) {
        int claimed = jdbc.sql("""
                        INSERT INTO idempotency_keys (key, request_hash) VALUES (:key, :hash)
                        ON CONFLICT (key) DO NOTHING
                        """)
                .param("key", key)
                .param("hash", requestHash)
                .update();
        if (claimed == 0) {
            return replay(key, requestHash);
        }

        Optional<LockedPayment> locked = jdbc.sql("""
                        SELECT id, customer_id, merchant_id, amount_paise, refunded_paise, status
                          FROM payments WHERE id = :id FOR UPDATE
                        """)
                .param("id", req.paymentId())
                .query((rs, n) -> new LockedPayment(rs.getString("id"), rs.getString("customer_id"),
                        rs.getString("merchant_id"), rs.getLong("amount_paise"), rs.getLong("refunded_paise"),
                        rs.getString("status")))
                .optional();

        Optional<String> violation = checkHardLimits(req, locked);
        if (violation.isPresent()) {
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("error", violation.get());
            body.put("message", "Refund rejected by payments hard limit: " + violation.get());
            store(key, 422, body);
            audit.record(actor, "refund_rejected", "payment", req.paymentId(),
                    Map.of("reason", violation.get(), "amount_paise", req.amountPaise(),
                            "idempotency_key", key, "approved_by", req.approvedBy()));
            return new RefundOutcome(422, body, false);
        }

        LockedPayment payment = locked.orElseThrow();
        String refundId = Ids.newId("rfd");
        String txnId = "txn_" + refundId;

        jdbc.sql("""
                        INSERT INTO refunds (id, payment_id, amount_paise, reason, status, idempotency_key,
                                             approved_by, ticket_id)
                        VALUES (:id, :paymentId, :amount, :reason, 'succeeded', :key, :approvedBy, :ticketId)
                        """)
                .param("id", refundId)
                .param("paymentId", payment.id())
                .param("amount", req.amountPaise())
                .param("reason", req.reason())
                .param("key", key)
                .param("approvedBy", req.approvedBy())
                .param("ticketId", req.ticketId())
                .update();

        // The CHECK constraint refunds_within_amount backs up the check above at the database level.
        jdbc.sql("UPDATE payments SET refunded_paise = refunded_paise + :amount WHERE id = :id")
                .param("amount", req.amountPaise())
                .param("id", payment.id())
                .update();

        insertLedger(txnId, "merchant:" + payment.merchantId(), req.amountPaise(), 0);
        insertLedger(txnId, "refunds_payable:" + payment.customerId(), 0, req.amountPaise());

        audit.record(actor, "refund_created", "refund", refundId,
                Map.of("payment_id", payment.id(), "amount_paise", req.amountPaise(),
                        "approved_by", req.approvedBy(), "ticket_id", String.valueOf(req.ticketId()),
                        "idempotency_key", key));

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("refund_id", refundId);
        body.put("payment_id", payment.id());
        body.put("amount_paise", req.amountPaise());
        body.put("status", "succeeded");
        body.put("approved_by", req.approvedBy());
        body.put("ledger_txn_id", txnId);
        body.put("refundable_paise_after", payment.amountPaise() - payment.refundedPaise() - req.amountPaise());
        store(key, 201, body);
        metrics.summary("refundguard_refund_amount_paise").record(req.amountPaise());
        return new RefundOutcome(201, body, false);
    }

    private Optional<String> checkHardLimits(RefundRequest req, Optional<LockedPayment> locked) {
        if (locked.isEmpty()) {
            return Optional.of("payment_not_found");
        }
        LockedPayment p = locked.get();
        if (!p.customerId().equals(req.customerId())) {
            return Optional.of("payment_not_owned_by_customer");
        }
        if (!"captured".equals(p.status())) {
            return Optional.of("payment_not_captured");
        }
        if (req.amountPaise() <= 0) {
            return Optional.of("non_positive_amount");
        }
        if (req.amountPaise() > props.hardLimits().maxSingleRefundPaise()) {
            return Optional.of("above_hard_max_refund");
        }
        if (req.amountPaise() > p.amountPaise() - p.refundedPaise()) {
            return Optional.of("exceeds_refundable_amount");
        }
        if (req.approvedBy() == null || req.approvedBy().isBlank()) {
            return Optional.of("missing_approver");
        }
        return Optional.empty();
    }

    private RefundOutcome replay(String key, String requestHash) {
        record Stored(String requestHash, Integer statusCode, String response) {
        }
        Stored stored = jdbc.sql("SELECT request_hash, status_code, response_json::text AS response "
                        + "FROM idempotency_keys WHERE key = :key")
                .param("key", key)
                .query((rs, n) -> new Stored(rs.getString("request_hash"),
                        (Integer) rs.getObject("status_code"), rs.getString("response")))
                .single();
        if (!stored.requestHash().equals(requestHash)) {
            throw new ApiException(HttpStatus.UNPROCESSABLE_CONTENT, "idempotency_key_reused",
                    "This Idempotency-Key was already used with a different request body");
        }
        if (stored.statusCode() == null) {
            throw new ApiException(HttpStatus.CONFLICT, "request_in_progress",
                    "A request with this Idempotency-Key is still in progress");
        }
        Map<String, Object> body = json.readValue(stored.response(), new TypeReference<Map<String, Object>>() {
        });
        return new RefundOutcome(stored.statusCode(), body, true);
    }

    private void store(String key, int status, Map<String, Object> body) {
        jdbc.sql("UPDATE idempotency_keys SET status_code = :status, response_json = CAST(:body AS jsonb) "
                        + "WHERE key = :key")
                .param("status", status)
                .param("body", json.writeValueAsString(body))
                .param("key", key)
                .update();
    }

    private void insertLedger(String txnId, String account, long debit, long credit) {
        jdbc.sql("""
                        INSERT INTO ledger_entries (txn_id, account, debit_paise, credit_paise)
                        VALUES (:txnId, :account, :debit, :credit)
                        """)
                .param("txnId", txnId)
                .param("account", account)
                .param("debit", debit)
                .param("credit", credit)
                .update();
    }

    static String hash(RefundRequest req) {
        String canonical = String.join("\u001f", req.paymentId(), req.customerId(),
                Long.toString(req.amountPaise()), req.reason(), req.approvedBy(),
                req.ticketId() == null ? "" : req.ticketId());
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(canonical.getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
