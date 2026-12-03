package com.refundguard.payments.approval;

import com.refundguard.payments.approval.ApprovalService.ApprovalDetail;
import com.refundguard.payments.approval.ApprovalService.ApprovalItem;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;
import java.security.Principal;
import java.util.List;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class ApprovalController {

    private final ApprovalService approvals;

    public ApprovalController(ApprovalService approvals) {
        this.approvals = approvals;
    }

    @GetMapping("/approvals")
    public List<ApprovalItem> list(@RequestParam(defaultValue = "pending") String status,
                                   @RequestParam(defaultValue = "100") int limit) {
        return approvals.list(status, Math.clamp(limit, 1, 200));
    }

    @GetMapping("/approvals/{id}")
    public ApprovalDetail detail(@PathVariable long id) {
        return approvals.detail(id);
    }

    public record DecisionBody(@NotNull Boolean approved, @Size(max = 1000) String note) {
    }

    @PostMapping("/approvals/{id}/decision")
    public ApprovalItem decide(@PathVariable long id, @Valid @RequestBody DecisionBody body, Principal principal) {
        return approvals.decide(id, body.approved(), body.note(), principal.getName());
    }
}
