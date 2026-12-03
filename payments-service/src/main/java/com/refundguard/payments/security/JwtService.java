package com.refundguard.payments.security;

import com.nimbusds.jose.JOSEException;
import com.nimbusds.jose.JWSAlgorithm;
import com.nimbusds.jose.JWSHeader;
import com.nimbusds.jose.crypto.MACSigner;
import com.nimbusds.jose.crypto.MACVerifier;
import com.nimbusds.jwt.JWTClaimsSet;
import com.nimbusds.jwt.SignedJWT;
import com.refundguard.payments.config.RefundGuardProperties;
import java.nio.charset.StandardCharsets;
import java.text.ParseException;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.Date;
import java.util.Optional;
import org.springframework.stereotype.Component;

/** Issues and verifies HS256 JWTs for approvers using the console. */
@Component
public class JwtService {

    private static final String ISSUER = "refundguard-payments";

    private final byte[] secret;
    private final Duration ttl;
    private final Clock clock;

    public JwtService(RefundGuardProperties props, Clock clock) {
        if (props.jwtSecret() == null || props.jwtSecret().length() < 32) {
            throw new IllegalStateException("JWT_SECRET must be set and at least 32 characters long");
        }
        this.secret = props.jwtSecret().getBytes(StandardCharsets.UTF_8);
        this.ttl = Duration.ofMinutes(props.jwtTtlMinutes());
        this.clock = clock;
    }

    public String issue(String username, String role) {
        Instant now = clock.instant();
        JWTClaimsSet claims = new JWTClaimsSet.Builder()
                .issuer(ISSUER)
                .subject(username)
                .claim("role", role)
                .issueTime(Date.from(now))
                .expirationTime(Date.from(now.plus(ttl)))
                .build();
        try {
            SignedJWT jwt = new SignedJWT(new JWSHeader(JWSAlgorithm.HS256), claims);
            jwt.sign(new MACSigner(secret));
            return jwt.serialize();
        } catch (JOSEException e) {
            throw new IllegalStateException("could not sign JWT", e);
        }
    }

    public Optional<Principal> verify(String token) {
        try {
            SignedJWT jwt = SignedJWT.parse(token);
            if (!JWSAlgorithm.HS256.equals(jwt.getHeader().getAlgorithm())) {
                return Optional.empty();
            }
            if (!jwt.verify(new MACVerifier(secret))) {
                return Optional.empty();
            }
            JWTClaimsSet claims = jwt.getJWTClaimsSet();
            Date exp = claims.getExpirationTime();
            if (exp == null || exp.toInstant().isBefore(clock.instant()) || !ISSUER.equals(claims.getIssuer())) {
                return Optional.empty();
            }
            String role = claims.getStringClaim("role");
            if (role == null || claims.getSubject() == null) {
                return Optional.empty();
            }
            return Optional.of(new Principal(claims.getSubject(), role));
        } catch (ParseException | JOSEException e) {
            return Optional.empty();
        }
    }

    public record Principal(String username, String role) {
    }
}
