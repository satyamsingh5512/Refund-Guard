package com.refundguard.payments.audit;

import java.util.Map;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Component;
import tools.jackson.databind.ObjectMapper;

/** Append-only audit trail (a trigger blocks UPDATE and DELETE on audit_log). */
@Component
public class AuditLog {

    private final JdbcClient jdbc;
    private final ObjectMapper json;

    public AuditLog(JdbcClient jdbc, ObjectMapper json) {
        this.jdbc = jdbc;
        this.json = json;
    }

    public void record(String actor, String action, String entity, String entityId, Map<String, ?> details) {
        jdbc.sql("""
                        INSERT INTO audit_log (actor, action, entity, entity_id, details_json)
                        VALUES (:actor, :action, :entity, :entityId, CAST(:details AS jsonb))
                        """)
                .param("actor", actor)
                .param("action", action)
                .param("entity", entity)
                .param("entityId", entityId)
                .param("details", json.writeValueAsString(details))
                .update();
    }
}
