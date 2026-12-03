package com.refundguard.payments.demo;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.audit.AuditLog;
import com.refundguard.payments.config.RefundGuardProperties;
import com.refundguard.payments.payment.PaymentQueries;
import com.refundguard.payments.payment.PaymentQueries.PaymentView;
import java.security.Principal;
import java.util.List;
import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class DemoController {

    private final RefundGuardProperties props;
    private final SeedService seed;
    private final JdbcClient jdbc;
    private final PaymentQueries payments;
    private final AuditLog audit;

    public DemoController(RefundGuardProperties props, SeedService seed, JdbcClient jdbc, PaymentQueries payments,
                          AuditLog audit) {
        this.props = props;
        this.seed = seed;
        this.jdbc = jdbc;
        this.payments = payments;
        this.audit = audit;
    }

    public record DemoCustomer(String id, String name, List<PaymentView> recentPayments) {
    }

    @GetMapping("/demo/config")
    public Map<String, Object> config() {
        return Map.of("demo_enabled", props.demo().enabled());
    }

    /** Demo customers (not the eval fixtures) with their recent payments, for the console's submit form. */
    @GetMapping("/demo/customers")
    public List<DemoCustomer> customers() {
        record Row(String id, String name) {
        }
        return jdbc.sql("SELECT id, name FROM customers WHERE id LIKE 'cus\\_%' ORDER BY id LIMIT 50")
                .query((rs, n) -> new Row(rs.getString("id"), rs.getString("name")))
                .list()
                .stream()
                .map(r -> new DemoCustomer(r.id(), r.name(),
                        payments.customerPayments(r.id(), 90).stream().limit(6).toList()))
                .toList();
    }

    @PostMapping("/demo/reset")
    public Map<String, Object> reset(Principal principal) {
        if (!props.demo().enabled()) {
            throw new ApiException(HttpStatus.FORBIDDEN, "demo_disabled", "Demo mode is off");
        }
        seed.reset();
        audit.record(principal.getName(), "demo_reset", "system", "seed", Map.of());
        return Map.of("reset", true);
    }
}
