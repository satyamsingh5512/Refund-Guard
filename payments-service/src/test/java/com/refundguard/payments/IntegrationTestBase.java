package com.refundguard.payments;

import com.refundguard.payments.workflow.WorkflowGateway;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Primary;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.utility.DockerImageName;

/**
 * Runs against real PostgreSQL with pgvector: a Testcontainers container by default (CI), or an existing
 * database when TEST_DATABASE_URL / TEST_DATABASE_USER / TEST_DATABASE_PASSWORD are set (local runs
 * without Docker). Temporal is replaced by a recording fake.
 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT, properties = {
        "refundguard.temporal.enabled=false",
        "refundguard.demo.seed-on-empty=false",
        "refundguard.demo.enabled=true",
        "refundguard.mcp-token=test-mcp-token-0123456789abcdef",
        "refundguard.worker-token=test-worker-token-0123456789abcdef",
        "refundguard.jwt-secret=test-jwt-secret-0123456789abcdef0123456789",
        "refundguard.approvers=asha:{noop}asha-password",
})
public abstract class IntegrationTestBase {

    protected static final String MCP = "test-mcp-token-0123456789abcdef";
    protected static final String WORKER = "test-worker-token-0123456789abcdef";

    private static final String EXTERNAL_DB = System.getenv("TEST_DATABASE_URL");
    private static final PostgreSQLContainer POSTGRES = EXTERNAL_DB != null ? null
            : new PostgreSQLContainer(DockerImageName.parse("pgvector/pgvector:pg17")
                    .asCompatibleSubstituteFor("postgres"));

    static {
        if (POSTGRES != null) {
            POSTGRES.start();
        }
    }

    @DynamicPropertySource
    static void datasource(DynamicPropertyRegistry registry) {
        if (POSTGRES != null) {
            registry.add("spring.datasource.url", POSTGRES::getJdbcUrl);
            registry.add("spring.datasource.username", POSTGRES::getUsername);
            registry.add("spring.datasource.password", POSTGRES::getPassword);
        } else {
            registry.add("spring.datasource.url", () -> EXTERNAL_DB);
            registry.add("spring.datasource.username", () -> System.getenv().getOrDefault("TEST_DATABASE_USER", "refundguard"));
            registry.add("spring.datasource.password", () -> System.getenv().getOrDefault("TEST_DATABASE_PASSWORD", "refundguard"));
        }
    }

    @Autowired
    protected JdbcClient jdbc;

    @Autowired
    protected RecordingGateway gateway;

    protected void resetData() {
        jdbc.sql("""
                TRUNCATE decisions, proposals, refunds, ledger_entries, idempotency_keys, audit_log,
                         tickets, payments, customers, seed_meta RESTART IDENTITY CASCADE
                """).update();
        gateway.started.clear();
        gateway.signals.clear();
        gateway.failSignals = false;
    }

    protected void customer(String id) {
        jdbc.sql("INSERT INTO customers (id, name, email) VALUES (:id, :name, :email)")
                .param("id", id).param("name", "Test " + id).param("email", id + "@example.com").update();
    }

    protected void payment(String id, String customerId, long amountPaise) {
        jdbc.sql("""
                        INSERT INTO payments (id, customer_id, merchant_id, amount_paise, status, captured_at, method)
                        VALUES (:id, :customerId, 'm_test', :amount, 'captured', now() - interval '1 day', 'upi')
                        """)
                .param("id", id).param("customerId", customerId).param("amount", amountPaise).update();
    }

    /** Fake Temporal: records starts and signals, can be told to fail signals. */
    public static class RecordingGateway implements WorkflowGateway {
        public final List<String> started = new CopyOnWriteArrayList<>();
        public final List<String> signals = new CopyOnWriteArrayList<>();
        public volatile boolean failSignals;

        @Override
        public boolean startRefundWorkflow(String workflowId, String ticketId) {
            if (started.contains(workflowId)) {
                return false;
            }
            started.add(workflowId);
            return true;
        }

        @Override
        public void signalDecision(String workflowId, boolean approved, String approver) {
            if (failSignals) {
                throw new WorkflowUnavailableException("workflow finished", null);
            }
            signals.add(workflowId + ":" + approved + ":" + approver);
        }
    }

    @TestConfiguration
    static class FakeTemporal {
        @Bean
        @Primary
        RecordingGateway recordingGateway() {
            return new RecordingGateway();
        }
    }
}
