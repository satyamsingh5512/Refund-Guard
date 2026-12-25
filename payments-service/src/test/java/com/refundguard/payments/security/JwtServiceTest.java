package com.refundguard.payments.security;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.refundguard.payments.config.RefundGuardProperties;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import org.junit.jupiter.api.Test;

class JwtServiceTest {

    private static RefundGuardProperties props(String secret) {
        return new RefundGuardProperties("m".repeat(30), "w".repeat(30), secret, 60, "",
                new RefundGuardProperties.HardLimits(1), null, null, null);
    }

    private static final String SECRET = "0123456789abcdef0123456789abcdef";

    @Test
    void issuedTokenVerifies() {
        JwtService jwt = new JwtService(props(SECRET), Clock.systemUTC());
        var principal = jwt.verify(jwt.issue("asha", Roles.APPROVER)).orElseThrow();
        assertThat(principal.username()).isEqualTo("asha");
        assertThat(principal.role()).isEqualTo(Roles.APPROVER);
    }

    @Test
    void expiredTokenIsRejected() {
        Instant t0 = Instant.parse("2026-11-29T10:00:00Z");
        String token = new JwtService(props(SECRET), Clock.fixed(t0, ZoneOffset.UTC)).issue("asha", Roles.APPROVER);
        JwtService later = new JwtService(props(SECRET), Clock.fixed(t0.plus(Duration.ofMinutes(61)), ZoneOffset.UTC));
        assertThat(later.verify(token)).isEmpty();
    }

    @Test
    void tokenSignedWithAnotherSecretIsRejected() {
        String token = new JwtService(props("ffffffffffffffffffffffffffffffff"), Clock.systemUTC())
                .issue("asha", Roles.APPROVER);
        assertThat(new JwtService(props(SECRET), Clock.systemUTC()).verify(token)).isEmpty();
        assertThat(new JwtService(props(SECRET), Clock.systemUTC()).verify("garbage")).isEmpty();
    }

    @Test
    void shortSecretIsRefusedAtStartup() {
        assertThatThrownBy(() -> new JwtService(props("short"), Clock.systemUTC()))
                .isInstanceOf(IllegalStateException.class);
    }
}
