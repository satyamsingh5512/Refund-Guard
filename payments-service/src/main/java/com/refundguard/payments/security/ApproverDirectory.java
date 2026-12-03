package com.refundguard.payments.security;

import com.refundguard.payments.config.RefundGuardProperties;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Component;

/**
 * Approver accounts from configuration (APPROVER_USERS="name:{bcrypt}hash,other:{bcrypt}hash").
 * A user table is not worth it for a one-team console; this keeps credentials out of the database dump.
 */
@Component
public class ApproverDirectory {

    private final Map<String, String> encodedPasswords = new LinkedHashMap<>();
    private final PasswordEncoder encoder;
    private final String dummyHash;

    public ApproverDirectory(RefundGuardProperties props, PasswordEncoder encoder) {
        this.encoder = encoder;
        this.dummyHash = encoder.encode("timing-equaliser-not-a-password");
        String raw = props.approvers() == null ? "" : props.approvers().trim();
        if (!raw.isEmpty()) {
            for (String pair : raw.split(",")) {
                int sep = pair.indexOf(':');
                if (sep <= 0 || sep == pair.length() - 1) {
                    throw new IllegalStateException("APPROVER_USERS entries must look like name:{encoder}password");
                }
                encodedPasswords.put(pair.substring(0, sep).trim(), pair.substring(sep + 1).trim());
            }
        }
    }

    public Optional<String> authenticate(String username, String password) {
        if (username == null || password == null) {
            return Optional.empty();
        }
        String encoded = encodedPasswords.get(username);
        if (encoded == null) {
            // Spend comparable time for unknown users so the response time does not reveal valid names.
            encoder.matches(password, dummyHash);
            return Optional.empty();
        }
        return encoder.matches(password, encoded) ? Optional.of(username) : Optional.empty();
    }
}
