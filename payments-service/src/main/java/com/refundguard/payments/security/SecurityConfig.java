package com.refundguard.payments.security;

import static com.refundguard.payments.security.Roles.APPROVER;
import static com.refundguard.payments.security.Roles.MCP;
import static com.refundguard.payments.security.Roles.WORKER;

import com.refundguard.payments.config.RefundGuardProperties;
import jakarta.servlet.DispatcherType;
import java.time.Clock;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.crypto.factory.PasswordEncoderFactories;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.HttpStatusEntryPoint;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;

/**
 * Least privilege, written down in one place.
 *
 * <ul>
 *   <li>MCP server token: read endpoints, plus POST /proposals (stores a proposal, moves no money).</li>
 *   <li>Worker token: read endpoints, proposals, decisions, ticket status, and POST /refunds.
 *       It is the only identity that can move money.</li>
 *   <li>Approver JWT: the console. Approvals, ticket views, demo tools. Cannot call POST /refunds.</li>
 * </ul>
 */
@Configuration
public class SecurityConfig {

    @Bean
    Clock clock() {
        return Clock.systemUTC();
    }

    @Bean
    PasswordEncoder passwordEncoder() {
        return PasswordEncoderFactories.createDelegatingPasswordEncoder();
    }

    @Bean
    SecurityFilterChain filterChain(HttpSecurity http, RefundGuardProperties props, JwtService jwtService)
            throws Exception {
        http
                .csrf(csrf -> csrf.disable()) // bearer tokens only, no cookies are read by this service
                .sessionManagement(s -> s.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
                .httpBasic(b -> b.disable())
                .formLogin(f -> f.disable())
                .exceptionHandling(e -> e.authenticationEntryPoint(new HttpStatusEntryPoint(HttpStatus.UNAUTHORIZED)))
                .addFilterBefore(new TokenAuthenticationFilter(props, jwtService),
                        UsernamePasswordAuthenticationFilter.class)
                .authorizeHttpRequests(auth -> auth
                        // Error dispatches carry no bearer token; let them render the original status.
                        .dispatcherTypeMatchers(DispatcherType.ERROR).permitAll()
                        .requestMatchers("/actuator/health/**", "/actuator/prometheus").permitAll()
                        .requestMatchers(HttpMethod.POST, "/auth/login").permitAll()

                        // Money movement: worker only.
                        .requestMatchers(HttpMethod.POST, "/refunds").hasRole(WORKER)

                        // Workflow bookkeeping: worker only.
                        .requestMatchers(HttpMethod.POST, "/decisions", "/decisions/*/expire").hasRole(WORKER)
                        .requestMatchers(HttpMethod.POST, "/tickets/*/status").hasRole(WORKER)

                        // The agent's only write: store a proposal.
                        .requestMatchers(HttpMethod.POST, "/proposals").hasAnyRole(MCP, WORKER)

                        // Read endpoints used by tools, the worker and the console.
                        .requestMatchers(HttpMethod.GET, "/payments/**", "/customers/**", "/refunds/**")
                        .hasAnyRole(MCP, WORKER, APPROVER)
                        .requestMatchers(HttpMethod.GET, "/tickets/*", "/tickets/*/proposal")
                        .hasAnyRole(MCP, WORKER, APPROVER)

                        // Console.
                        .requestMatchers(HttpMethod.POST, "/tickets").hasRole(APPROVER)
                        .requestMatchers(HttpMethod.GET, "/tickets", "/tickets/*/detail").hasRole(APPROVER)
                        .requestMatchers("/approvals/**", "/approvals").hasRole(APPROVER)
                        .requestMatchers("/demo/**").hasRole(APPROVER)

                        .anyRequest().denyAll());
        return http.build();
    }
}
