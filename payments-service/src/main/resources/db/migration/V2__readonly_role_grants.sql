-- The MCP server reads policy chunks directly from pgvector with a read-only role.
-- The role itself is created by infra/postgres/init-roles.sh (roles are cluster-wide,
-- and the password comes from the environment, so it does not belong in a migration).
DO
$$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'policy_reader') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA public TO policy_reader';
        EXECUTE 'GRANT SELECT ON policy_chunks TO policy_reader';
    END IF;
END;
$$;
