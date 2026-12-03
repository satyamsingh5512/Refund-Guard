package com.refundguard.payments.ticket;

import com.refundguard.payments.api.ApiException;
import com.refundguard.payments.payment.PaymentQueries;
import com.refundguard.payments.payment.PaymentQueries.RefundView;
import com.refundguard.payments.ticket.DecisionService.DecisionView;
import com.refundguard.payments.ticket.ProposalService.NewProposal;
import com.refundguard.payments.ticket.ProposalService.ProposalView;
import com.refundguard.payments.ticket.TicketService.CreateResult;
import com.refundguard.payments.ticket.TicketService.TicketView;
import jakarta.validation.Valid;
import jakarta.validation.constraints.DecimalMax;
import jakarta.validation.constraints.DecimalMin;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.PositiveOrZero;
import jakarta.validation.constraints.Size;
import java.math.BigDecimal;
import java.security.Principal;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import tools.jackson.databind.JsonNode;

@RestController
public class TicketController {

    private static final Set<String> SUBMIT_SOURCES = Set.of("api", "demo", "chaos");

    private final TicketService tickets;
    private final ProposalService proposals;
    private final DecisionService decisions;
    private final PaymentQueries payments;
    private final JdbcClient jdbc;

    public TicketController(TicketService tickets, ProposalService proposals, DecisionService decisions,
                            PaymentQueries payments, JdbcClient jdbc) {
        this.tickets = tickets;
        this.proposals = proposals;
        this.decisions = decisions;
        this.payments = payments;
        this.jdbc = jdbc;
    }

    // ---- Ticket API -------------------------------------------------------------------------

    public record CreateTicketBody(@NotBlank @Size(max = 64) String customerId,
                                   @NotBlank String text,
                                   @Size(max = 16) String channel,
                                   @Size(max = 128) String clientRef,
                                   @Size(max = 16) String source) {
    }

    @PostMapping("/tickets")
    public ResponseEntity<CreateResult> create(@Valid @RequestBody CreateTicketBody body, Principal principal) {
        String source = body.source() == null ? "api" : body.source();
        if (!SUBMIT_SOURCES.contains(source)) {
            throw new IllegalArgumentException("unknown source");
        }
        CreateResult result = tickets.create(body.customerId(), body.text(), body.channel(), body.clientRef(),
                source, principal.getName());
        return ResponseEntity.status(HttpStatus.ACCEPTED).body(result);
    }

    @GetMapping("/tickets")
    public List<TicketView> list(@RequestParam(required = false) String status,
                                 @RequestParam(defaultValue = "50") int limit) {
        if (status != null && !TicketService.STATUSES.contains(status)) {
            throw new IllegalArgumentException("unknown status");
        }
        return tickets.list(status, Math.clamp(limit, 1, 200));
    }

    @GetMapping("/tickets/{id}")
    public TicketView get(@PathVariable String id) {
        return tickets.get(id).orElseThrow(() -> ApiException.notFound("ticket"));
    }

    @GetMapping("/tickets/{id}/proposal")
    public ProposalView proposal(@PathVariable String id) {
        return proposals.byTicket(id).orElseThrow(() -> ApiException.notFound("proposal"));
    }

    public record TicketDetail(TicketView ticket, ProposalView proposal, DecisionView decision,
                               List<RefundView> refunds) {
    }

    @GetMapping("/tickets/{id}/detail")
    public TicketDetail detail(@PathVariable String id) {
        TicketView ticket = get(id);
        ProposalView proposal = proposals.byTicket(id).orElse(null);
        DecisionView decision = proposal == null ? null : decisions.byProposal(proposal.id()).orElse(null);
        List<RefundView> refunds = jdbc.sql("SELECT id FROM refunds WHERE ticket_id = :id ORDER BY created_at")
                .param("id", id).query(String.class).list().stream()
                .map(rid -> payments.refund(rid).orElseThrow())
                .toList();
        return new TicketDetail(ticket, proposal, decision, refunds);
    }

    public record StatusBody(@NotBlank String status, Map<String, Object> details) {
    }

    @PostMapping("/tickets/{id}/status")
    public TicketView setStatus(@PathVariable String id, @Valid @RequestBody StatusBody body, Principal principal) {
        tickets.setStatus(id, body.status(), principal.getName(), body.details() == null ? Map.of() : body.details());
        return get(id);
    }

    // ---- Agent proposals (MCP server / worker) -----------------------------------------------

    public record ProposalBody(@NotBlank @Size(max = 64) String ticketId,
                               @NotBlank String action,
                               @PositiveOrZero Long amountPaise,
                               @Size(max = 64) String paymentId,
                               @NotBlank String category,
                               @Size(max = 4000) String reasoning,
                               @Size(max = 20) List<@Size(max = 500) String> evidence,
                               @Size(max = 10) List<@Size(max = 200) String> policyRefs,
                               @NotNull @DecimalMin("0.0") @DecimalMax("1.0") Double confidence,
                               @Size(max = 2000) String customerReply,
                               @NotBlank @Size(max = 100) String model,
                               @NotBlank @Size(max = 40) String promptVersion,
                               @PositiveOrZero Integer tokensIn,
                               @PositiveOrZero Integer tokensOut,
                               BigDecimal costUsd,
                               Integer latencyMs,
                               @Size(max = 500) String traceUrl) {
    }

    @PostMapping("/proposals")
    public ResponseEntity<ProposalView> storeProposal(@Valid @RequestBody ProposalBody b, Principal principal) {
        var result = proposals.store(new NewProposal(b.ticketId(), b.action(),
                b.amountPaise() == null ? 0 : b.amountPaise(), b.paymentId(),
                b.category(), b.reasoning(), b.evidence(), b.policyRefs(), b.confidence(), b.customerReply(),
                b.model(), b.promptVersion(), b.tokensIn() == null ? 0 : b.tokensIn(),
                b.tokensOut() == null ? 0 : b.tokensOut(), b.costUsd(), b.latencyMs(),
                b.traceUrl()), principal.getName());
        return ResponseEntity.status(result.created() ? HttpStatus.CREATED : HttpStatus.OK).body(result.proposal());
    }

    // ---- Policy decisions (worker) ------------------------------------------------------------

    public record DecisionBody(@NotNull Long proposalId, @NotBlank String policyResult, JsonNode ruleHits) {
    }

    @PostMapping("/decisions")
    public DecisionView recordDecision(@Valid @RequestBody DecisionBody body, Principal principal) {
        return decisions.record(body.proposalId(), body.policyResult(), body.ruleHits(), principal.getName());
    }

    @PostMapping("/decisions/{id}/expire")
    public DecisionView expire(@PathVariable long id, Principal principal) {
        return decisions.expire(id, principal.getName());
    }
}
