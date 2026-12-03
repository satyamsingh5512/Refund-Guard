package com.refundguard.payments.workflow;

/** The two things the Java side asks of Temporal. An interface so tests can run without a Temporal server. */
public interface WorkflowGateway {

    /**
     * Starts RefundWorkflow with the given id. Returns false if a workflow with this id already exists,
     * which is how a duplicate ticket submission is turned away.
     */
    boolean startRefundWorkflow(String workflowId, String ticketId);

    /** Sends the approver's decision to a waiting workflow. Throws if the workflow is no longer running. */
    void signalDecision(String workflowId, boolean approved, String approver);

    class WorkflowUnavailableException extends RuntimeException {
        public WorkflowUnavailableException(String message, Throwable cause) {
            super(message, cause);
        }
    }
}
