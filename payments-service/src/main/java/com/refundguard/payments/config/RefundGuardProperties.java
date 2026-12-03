package com.refundguard.payments.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties(prefix = "refundguard")
public record RefundGuardProperties(
        String mcpToken,
        String workerToken,
        String jwtSecret,
        long jwtTtlMinutes,
        String approvers,
        HardLimits hardLimits,
        Temporal temporal,
        Demo demo,
        Ticket ticket) {

    public record HardLimits(long maxSingleRefundPaise) {
    }

    public record Temporal(String target, String namespace, String taskQueue) {
    }

    public record Demo(boolean enabled, boolean seedOnEmpty) {
    }

    public record Ticket(int maxTextLength) {
    }
}
