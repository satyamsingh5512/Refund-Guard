package com.refundguard.payments.payment;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.payment.PaymentQueries.CustomerView;
import com.refundguard.payments.payment.PaymentQueries.PaymentView;
import com.refundguard.payments.payment.PaymentQueries.RefundView;
import java.util.List;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class PaymentController {

    private final PaymentQueries queries;

    public PaymentController(PaymentQueries queries) {
        this.queries = queries;
    }

    public record CustomerPayments(String customerId, int days, List<PaymentView> payments) {
    }

    public record CustomerRefunds(String customerId, List<RefundView> refunds) {
    }

    @GetMapping("/payments/{id}")
    public PaymentView payment(@PathVariable String id) {
        return queries.payment(id).orElseThrow(() -> ApiException.notFound("payment"));
    }

    @GetMapping("/customers/{id}")
    public CustomerView customer(@PathVariable String id) {
        return queries.customer(id).orElseThrow(() -> ApiException.notFound("customer"));
    }

    @GetMapping("/customers/{id}/payments")
    public CustomerPayments customerPayments(@PathVariable String id,
                                             @RequestParam(defaultValue = "30") int days) {
        if (days < 1 || days > 365) {
            throw new IllegalArgumentException("days must be between 1 and 365");
        }
        requireCustomer(id);
        return new CustomerPayments(id, days, queries.customerPayments(id, days));
    }

    @GetMapping("/customers/{id}/refunds")
    public CustomerRefunds customerRefunds(@PathVariable String id) {
        requireCustomer(id);
        return new CustomerRefunds(id, queries.customerRefunds(id));
    }

    @GetMapping("/refunds/{id}")
    public RefundView refund(@PathVariable String id) {
        return queries.refund(id).orElseThrow(() -> ApiException.notFound("refund"));
    }

    private void requireCustomer(String id) {
        if (!queries.customerExists(id)) {
            throw ApiException.notFound("customer");
        }
    }
}
