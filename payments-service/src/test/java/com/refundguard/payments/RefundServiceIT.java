package com.refundguard.payments;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.refund.RefundService;
import com.refundguard.payments.refund.RefundService.RefundOutcome;
import com.refundguard.payments.refund.RefundService.RefundRequest;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.transaction.support.TransactionTemplate;

class RefundServiceIT extends IntegrationTestBase {

    @Autowired
    RefundService refunds;

    @Autowired
    TransactionTemplate tx;

    @BeforeEach
    void setUp() {
        resetData();
        customer("cus_1");
        customer("cus_2");
        payment("pay_1", "cus_1", 100_000);
    }

    private static RefundRequest req(long amount) {
        return new RefundRequest("pay_1", "cus_1", amount, "duplicate_charge", "asha", "tkt_1");
    }

    private long refundCount() {
        return jdbc.sql("SELECT count(*) FROM refunds").query(Long.class).single();
    }

    @Test
    void sameKeyReturnsTheFirstResultAndRefundsOnce() {
        RefundOutcome first = refunds.createRefund("refund-refund-tkt_1", req(40_000), "svc:worker");
        RefundOutcome second = refunds.createRefund("refund-refund-tkt_1", req(40_000), "svc:worker");

        assertThat(first.statusCode()).isEqualTo(201);
        assertThat(first.replayed()).isFalse();
        assertThat(second.statusCode()).isEqualTo(201);
        assertThat(second.replayed()).isTrue();
        assertThat(second.body().get("refund_id")).isEqualTo(first.body().get("refund_id"));
        assertThat(refundCount()).isEqualTo(1);
        assertThat(jdbc.sql("SELECT refunded_paise FROM payments WHERE id = 'pay_1'").query(Long.class).single())
                .isEqualTo(40_000);
    }

    @Test
    void reusingAKeyWithADifferentBodyIsRejected() {
        refunds.createRefund("refund-refund-tkt_1", req(40_000), "svc:worker");
        assertThatThrownBy(() -> refunds.createRefund("refund-refund-tkt_1", req(50_000), "svc:worker"))
                .isInstanceOf(ApiException.class)
                .hasMessageContaining("different request body");
        assertThat(refundCount()).isEqualTo(1);
    }

    @Test
    void refundAboveTheRefundableAmountIsRejectedAndTheRejectionIsReplayed() {
        refunds.createRefund("key-aaaaaaaa", req(80_000), "svc:worker");
        RefundOutcome over = refunds.createRefund("key-bbbbbbbb", req(30_000), "svc:worker");
        RefundOutcome retry = refunds.createRefund("key-bbbbbbbb", req(30_000), "svc:worker");

        assertThat(over.statusCode()).isEqualTo(422);
        assertThat(over.body().get("error")).isEqualTo("exceeds_refundable_amount");
        assertThat(retry.statusCode()).isEqualTo(422);
        assertThat(retry.replayed()).isTrue();
        assertThat(refundCount()).isEqualTo(1);
    }

    @Test
    void paymentOfAnotherCustomerIsRejected() {
        RefundOutcome out = refunds.createRefund("key-cccccccc",
                new RefundRequest("pay_1", "cus_2", 1_000, "x", "asha", null), "svc:worker");
        assertThat(out.statusCode()).isEqualTo(422);
        assertThat(out.body().get("error")).isEqualTo("payment_not_owned_by_customer");
    }

    @Test
    void ledgerIsBalancedAndAppendOnly() {
        refunds.createRefund("key-dddddddd", req(25_000), "svc:worker");
        Long imbalance = jdbc.sql("""
                SELECT count(*) FROM (
                    SELECT txn_id FROM ledger_entries GROUP BY txn_id HAVING sum(debit_paise) <> sum(credit_paise)
                ) t""").query(Long.class).single();
        assertThat(imbalance).isZero();
        assertThatThrownBy(() -> jdbc.sql("UPDATE ledger_entries SET debit_paise = 1").update())
                .hasMessageContaining("append-only");
        assertThatThrownBy(() -> jdbc.sql("DELETE FROM ledger_entries").update())
                .hasMessageContaining("append-only");
    }

    @Test
    void anUnbalancedLedgerTransactionCannotCommit() {
        assertThatThrownBy(() -> tx.executeWithoutResult(s -> jdbc.sql(
                        "INSERT INTO ledger_entries (txn_id, account, debit_paise) VALUES ('t1', 'a', 100)").update()))
                .rootCause().hasMessageContaining("unbalanced");
    }

    @Test
    void databaseConstraintStopsOverRefundEvenWithoutTheServiceCheck() {
        assertThatThrownBy(() -> jdbc.sql("UPDATE payments SET refunded_paise = amount_paise + 1 WHERE id = 'pay_1'")
                .update()).hasMessageContaining("refunds_within_amount");
    }

    @Test
    void concurrentRefundsNeverExceedThePaymentAmount() throws Exception {
        int threads = 16;
        List<RefundOutcome> outcomes = race(threads, i -> () ->
                refunds.createRefund("concurrent-key-" + i, req(30_000), "svc:worker"));

        long created = outcomes.stream().filter(o -> o.statusCode() == 201).count();
        long total = jdbc.sql("SELECT COALESCE(sum(amount_paise), 0) FROM refunds WHERE payment_id = 'pay_1'")
                .query(Long.class).single();
        assertThat(created).isEqualTo(3);
        assertThat(total).isEqualTo(90_000).isLessThanOrEqualTo(100_000);
        assertThat(outcomes.stream().filter(o -> o.statusCode() == 422).count()).isEqualTo(threads - 3);
    }

    @Test
    void concurrentRequestsWithTheSameKeyRefundOnce() throws Exception {
        List<RefundOutcome> outcomes = race(12, i -> () ->
                refunds.createRefund("refund-refund-tkt_same", req(10_000), "svc:worker"));
        assertThat(refundCount()).isEqualTo(1);
        assertThat(outcomes).allSatisfy(o -> assertThat(o.statusCode()).isEqualTo(201));
        assertThat(outcomes.stream().filter(o -> !o.replayed()).count()).isEqualTo(1);
    }

    interface TaskFactory {
        Callable<RefundOutcome> make(int i);
    }

    private static List<RefundOutcome> race(int threads, TaskFactory factory) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        CountDownLatch go = new CountDownLatch(1);
        try {
            List<Future<RefundOutcome>> futures = new ArrayList<>();
            for (int i = 0; i < threads; i++) {
                Callable<RefundOutcome> task = factory.make(i);
                futures.add(pool.submit(() -> {
                    go.await();
                    return task.call();
                }));
            }
            go.countDown();
            List<RefundOutcome> out = new ArrayList<>();
            for (Future<RefundOutcome> f : futures) {
                out.add(f.get());
            }
            return out;
        } finally {
            pool.shutdownNow();
        }
    }
}
