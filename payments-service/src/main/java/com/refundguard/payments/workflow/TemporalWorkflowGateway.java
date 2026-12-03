package com.refundguard.payments.workflow;

import com.refundguard.payments.config.RefundGuardProperties;
import io.temporal.api.enums.v1.WorkflowIdReusePolicy;
import io.temporal.client.WorkflowClient;
import io.temporal.client.WorkflowClientOptions;
import io.temporal.client.WorkflowExecutionAlreadyStarted;
import io.temporal.client.WorkflowOptions;
import io.temporal.client.WorkflowStub;
import io.temporal.serviceclient.WorkflowServiceStubs;
import io.temporal.serviceclient.WorkflowServiceStubsOptions;
import jakarta.annotation.PreDestroy;
import java.util.LinkedHashMap;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

/**
 * Starts and signals the Python RefundWorkflow by name (untyped stubs), so the Java service needs no
 * workflow interface shared with the Python worker. Payloads use Temporal's default JSON converter,
 * which both SDKs understand.
 */
@Component
@ConditionalOnProperty(name = "refundguard.temporal.enabled", havingValue = "true", matchIfMissing = true)
public class TemporalWorkflowGateway implements WorkflowGateway {

    private static final Logger log = LoggerFactory.getLogger(TemporalWorkflowGateway.class);
    static final String WORKFLOW_TYPE = "RefundWorkflow";
    static final String DECISION_SIGNAL = "decision";

    private final RefundGuardProperties.Temporal config;
    private volatile WorkflowServiceStubs stubs;
    private volatile WorkflowClient client;

    public TemporalWorkflowGateway(RefundGuardProperties props) {
        this.config = props.temporal();
    }

    /** Connects lazily so the payments API still serves reads while Temporal is starting up. */
    private WorkflowClient client() {
        WorkflowClient c = client;
        if (c == null) {
            synchronized (this) {
                if (client == null) {
                    stubs = WorkflowServiceStubs.newServiceStubs(
                            WorkflowServiceStubsOptions.newBuilder().setTarget(config.target()).build());
                    client = WorkflowClient.newInstance(stubs,
                            WorkflowClientOptions.newBuilder().setNamespace(config.namespace()).build());
                }
                c = client;
            }
        }
        return c;
    }

    @Override
    public boolean startRefundWorkflow(String workflowId, String ticketId) {
        WorkflowOptions options = WorkflowOptions.newBuilder()
                .setWorkflowId(workflowId)
                .setTaskQueue(config.taskQueue())
                // A finished workflow id can never be reused: one ticket, one run, ever.
                .setWorkflowIdReusePolicy(WorkflowIdReusePolicy.WORKFLOW_ID_REUSE_POLICY_REJECT_DUPLICATE)
                .build();
        try {
            WorkflowStub stub = client().newUntypedWorkflowStub(WORKFLOW_TYPE, options);
            stub.start(ticketId);
            log.info("started workflow {} for ticket {}", workflowId, ticketId);
            return true;
        } catch (WorkflowExecutionAlreadyStarted e) {
            log.info("workflow {} already exists, not starting a second run", workflowId);
            return false;
        } catch (RuntimeException e) {
            throw new WorkflowUnavailableException("could not start workflow " + workflowId, e);
        }
    }

    @Override
    public void signalDecision(String workflowId, boolean approved, String approver) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("approved", approved);
        payload.put("approver", approver);
        try {
            client().newUntypedWorkflowStub(workflowId).signal(DECISION_SIGNAL, payload);
        } catch (RuntimeException e) {
            throw new WorkflowUnavailableException("could not signal workflow " + workflowId, e);
        }
    }

    @PreDestroy
    void close() {
        if (stubs != null) {
            stubs.shutdown();
        }
    }
}
