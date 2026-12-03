package com.refundguard.payments.security;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.audit.AuditLog;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Size;
import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class AuthController {

    private final ApproverDirectory approvers;
    private final JwtService jwtService;
    private final AuditLog audit;

    public AuthController(ApproverDirectory approvers, JwtService jwtService, AuditLog audit) {
        this.approvers = approvers;
        this.jwtService = jwtService;
        this.audit = audit;
    }

    public record LoginRequest(@NotBlank @Size(max = 100) String username,
                               @NotBlank @Size(max = 200) String password) {
    }

    public record LoginResponse(String token, String username, String role) {
    }

    @PostMapping("/auth/login")
    public LoginResponse login(@Valid @RequestBody LoginRequest req) {
        String user = approvers.authenticate(req.username(), req.password())
                .orElseThrow(() -> new ApiException(HttpStatus.UNAUTHORIZED, "invalid_credentials",
                        "Invalid username or password"));
        audit.record(user, "login", "approver", user, Map.of());
        return new LoginResponse(jwtService.issue(user, Roles.APPROVER), user, Roles.APPROVER);
    }
}
