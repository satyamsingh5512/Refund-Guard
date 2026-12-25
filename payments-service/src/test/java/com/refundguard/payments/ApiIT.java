package com.refundguard.payments;

import static org.assertj.core.api.Assertions.assertThat;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;

/** HTTP-level tests: least-privilege tokens, ticket idempotency, first-proposal-wins, approvals. */
class ApiIT extends IntegrationTestBase {

    @Value("${local.server.port}")
    int port;

    @Autowired
    ObjectMapper json;

    private final HttpClient http = HttpClient.newHttpClient();

    record Res(int status, JsonNode body) {
    }

    private Res call(String method, String path, String token, Object body, Map<String, String> headers)
            throws Exception {
        HttpRequest.Builder b = HttpRequest.newBuilder(URI.create("http://localhost:" + port + path))
                .header("Content-Type", "application/json")
                .method(method, body == null ? HttpRequest.BodyPublishers.noBody()
                        : HttpRequest.BodyPublishers.ofString(json.writeValueAsString(body)));
        if (token != null) {
            b.header("Authorization", "Bearer " + token);
        }
        headers.forEach(b::header);
        HttpResponse<String> r = http.send(b.build(), HttpResponse.BodyHandlers.ofString());
        return new Res(r.statusCode(), r.body().isBlank() ? null : json.readTree(r.body()));
    }

    private Res get(String path, String token) throws Exception {
        return call("GET", path, token, null, Map.of());
    }

    private Res post(String path, String token, Object body) throws Exception {
        return call("POST", path, token, body, Map.of());
    }

    private String login() throws Exception {
        Res r = post("/auth/login", null, Map.of("username", "asha", "password", "asha-password"));
        assertThat(r.status()).isEqualTo(200);
        return r.body().get("token").asString();
    }

    private static Map<String, Object> refundBody() {
        return Map.of("payment_id", "pay_1", "customer_id", "cus_1", "amount_paise", 1_000,
                "reason", "test", "approved_by", "asha");
    }

    @BeforeEach
    void setUp() {
        resetData();
        customer("cus_1");
        payment("pay_1", "cus_1", 50_000);
    }

    @Test
    void readsNeedAToken() throws Exception {
        assertThat(get("/payments/pay_1", null).status()).isEqualTo(401);
        assertThat(get("/payments/pay_1", "not-a-real-token").status()).isEqualTo(401);
        Res ok = get("/payments/pay_1", MCP);
        assertThat(ok.status()).isEqualTo(200);
        assertThat(ok.body().get("refundable_paise").asLong()).isEqualTo(50_000);
    }

    @Test
    void onlyTheWorkerTokenCanCreateRefunds() throws Exception {
        Map<String, String> key = Map.of("Idempotency-Key", "refund-refund-tkt_api_1");
        assertThat(call("POST", "/refunds", MCP, refundBody(), key).status()).isEqualTo(403);
        assertThat(call("POST", "/refunds", login(), refundBody(), key).status()).isEqualTo(403);
        assertThat(call("POST", "/refunds", null, refundBody(), key).status()).isEqualTo(401);
        Res ok = call("POST", "/refunds", WORKER, refundBody(), key);
        assertThat(ok.status()).isEqualTo(201);
        Res again = call("POST", "/refunds", WORKER, refundBody(), key);
        assertThat(again.status()).isEqualTo(201);
        assertThat(again.body().get("idempotent_replay").asBoolean()).isTrue();
        assertThat(again.body().get("refund_id").asString()).isEqualTo(ok.body().get("refund_id").asString());
    }

    @Test
    void refundWithoutIdempotencyKeyIsABadRequest() throws Exception {
        assertThat(post("/refunds", WORKER, refundBody()).status()).isEqualTo(400);
    }

    @Test
    void badPasswordIsRejected() throws Exception {
        assertThat(post("/auth/login", null, Map.of("username", "asha", "password", "nope")).status())
                .isEqualTo(401);
        assertThat(post("/auth/login", null, Map.of("username", "eve", "password", "nope")).status())
                .isEqualTo(401);
    }

    @Test
    void duplicateTicketSubmissionStartsOneWorkflow() throws Exception {
        String jwt = login();
        Map<String, Object> body = Map.of("customer_id", "cus_1", "text", "charged twice", "client_ref", "email-42");
        Res first = post("/tickets", jwt, body);
        Res second = post("/tickets", jwt, body);
        assertThat(first.status()).isEqualTo(202);
        String id = first.body().get("ticket").get("id").asString();
        assertThat(second.body().get("ticket").get("id").asString()).isEqualTo(id);
        assertThat(first.body().get("workflow_started").asBoolean()).isTrue();
        assertThat(second.body().get("workflow_started").asBoolean()).isFalse();
        assertThat(gateway.started).containsExactly("refund-" + id);
    }

    @Test
    void firstProposalWinsAndApprovalSignalsTheWorkflow() throws Exception {
        String jwt = login();
        String ticketId = post("/tickets", jwt, Map.of("customer_id", "cus_1", "text", "item broken"))
                .body().get("ticket").get("id").asString();

        Res p1 = post("/proposals", MCP, proposal(ticketId, "partial_refund", 20_000));
        Res p2 = post("/proposals", MCP, proposal(ticketId, "full_refund", 50_000));
        assertThat(p1.status()).isEqualTo(201);
        assertThat(p2.status()).isEqualTo(200);
        assertThat(p2.body().get("action").asString()).isEqualTo("partial_refund");

        long proposalId = p1.body().get("id").asLong();
        assertThat(post("/decisions", MCP, Map.of("proposal_id", proposalId, "policy_result", "needs_human"))
                .status()).isEqualTo(403);
        Res decision = post("/decisions", WORKER, Map.of("proposal_id", proposalId, "policy_result", "needs_human",
                "rule_hits", new Object[] {Map.of("rule", "auto_approve_limit")}));
        long decisionId = decision.body().get("id").asLong();

        Res pending = get("/approvals?status=pending", jwt);
        assertThat(pending.body().size()).isEqualTo(1);

        gateway.failSignals = true;
        assertThat(post("/approvals/" + decisionId + "/decision", jwt, Map.of("approved", true)).status())
                .isEqualTo(409);
        assertThat(jdbc.sql("SELECT human_decision FROM decisions WHERE id = :id").param("id", decisionId)
                .query(String.class).optional()).isEmpty();

        gateway.failSignals = false;
        Res ok = post("/approvals/" + decisionId + "/decision", jwt, Map.of("approved", true, "note", "checked"));
        assertThat(ok.status()).isEqualTo(200);
        assertThat(ok.body().get("decided_by").asString()).isEqualTo("asha");
        assertThat(gateway.signals).containsExactly("refund-" + ticketId + ":true:asha");
        assertThat(post("/approvals/" + decisionId + "/decision", jwt, Map.of("approved", false)).status())
                .isEqualTo(409);
    }

    @Test
    void mcpTokenCannotUseTheConsoleEndpoints() throws Exception {
        assertThat(get("/approvals", MCP).status()).isEqualTo(403);
        assertThat(post("/demo/reset", MCP, Map.of()).status()).isEqualTo(403);
    }

    private static Map<String, Object> proposal(String ticketId, String action, long amount) {
        return Map.of("ticket_id", ticketId, "action", action, "amount_paise", amount, "payment_id", "pay_1",
                "category", "quality", "confidence", 0.9, "customer_reply", "ok", "model", "test",
                "prompt_version", "v1");
    }
}
