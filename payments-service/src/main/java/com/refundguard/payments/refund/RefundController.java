package com.refundguard.payments.refund;

import com.refundguard.payments.refund.RefundService.RefundOutcome;
import com.refundguard.payments.refund.RefundService.RefundRequest;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Positive;
import jakarta.validation.constraints.Size;
import java.security.Principal;
import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class RefundController {

    private final RefundService refunds;

    public RefundController(RefundService refunds) {
        this.refunds = refunds;
    }

    public record CreateRefundBody(
            @NotBlank @Size(max = 64) String paymentId,
            @NotBlank @Size(max = 64) String customerId,
            @Positive long amountPaise,
            @NotBlank @Size(max = 500) String reason,
            @NotBlank @Size(max = 100) String approvedBy,
            @Size(max = 64) String ticketId) {
    }

    @PostMapping("/refunds")
    public ResponseEntity<Map<String, Object>> create(@RequestHeader("Idempotency-Key") String key,
                                                      @Valid @RequestBody CreateRefundBody body,
                                                      Principal principal) {
        RefundOutcome outcome = refunds.createRefund(key,
                new RefundRequest(body.paymentId(), body.customerId(), body.amountPaise(), body.reason(),
                        body.approvedBy(), body.ticketId()),
                principal.getName());
        Map<String, Object> response = new LinkedHashMap<>(outcome.body());
        response.put("idempotent_replay", outcome.replayed());
        return ResponseEntity.status(outcome.statusCode())
                .header("Idempotent-Replayed", Boolean.toString(outcome.replayed()))
                .body(response);
    }
}
