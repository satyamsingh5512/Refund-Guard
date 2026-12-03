package com.refundguard.payments.security;

import com.refundguard.payments.config.RefundGuardProperties;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.List;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.filter.OncePerRequestFilter;

/**
 * Maps a bearer token to one of three identities:
 * the MCP server's service token, the worker's service token, or an approver JWT.
 * Each identity gets exactly one role; SecurityConfig decides what each role may call.
 */
public class TokenAuthenticationFilter extends OncePerRequestFilter {

    private final byte[] mcpToken;
    private final byte[] workerToken;
    private final JwtService jwtService;

    public TokenAuthenticationFilter(RefundGuardProperties props, JwtService jwtService) {
        this.mcpToken = requireToken(props.mcpToken(), "MCP_SERVICE_TOKEN");
        this.workerToken = requireToken(props.workerToken(), "WORKER_SERVICE_TOKEN");
        if (MessageDigest.isEqual(mcpToken, workerToken)) {
            throw new IllegalStateException("MCP_SERVICE_TOKEN and WORKER_SERVICE_TOKEN must be different");
        }
        this.jwtService = jwtService;
    }

    private static byte[] requireToken(String value, String name) {
        if (value == null || value.length() < 24) {
            throw new IllegalStateException(name + " must be set and at least 24 characters long");
        }
        return value.getBytes(StandardCharsets.UTF_8);
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        String header = request.getHeader("Authorization");
        if (header != null && header.startsWith("Bearer ")) {
            String token = header.substring("Bearer ".length()).trim();
            byte[] presented = token.getBytes(StandardCharsets.UTF_8);
            if (MessageDigest.isEqual(presented, mcpToken)) {
                authenticate("svc:mcp-server", Roles.MCP);
            } else if (MessageDigest.isEqual(presented, workerToken)) {
                authenticate("svc:worker", Roles.WORKER);
            } else {
                jwtService.verify(token)
                        .filter(p -> Roles.APPROVER.equals(p.role()))
                        .ifPresent(p -> authenticate(p.username(), Roles.APPROVER));
            }
        }
        chain.doFilter(request, response);
    }

    private static void authenticate(String name, String role) {
        var auth = new UsernamePasswordAuthenticationToken(
                name, null, List.of(new SimpleGrantedAuthority("ROLE_" + role)));
        SecurityContextHolder.getContext().setAuthentication(auth);
    }
}
