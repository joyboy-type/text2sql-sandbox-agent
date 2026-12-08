-- Create dedicated read-only role for Text2SQL Agent execution.
-- Enforces least-privilege access at the database engine layer
-- (defense-in-depth alongside SQLGlot AST static validation).

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'text2sql_readonly') THEN
        CREATE ROLE text2sql_readonly LOGIN PASSWORD 'text2sql_ro_pwd';
    END IF;
END
$$;

-- Hard database-level guardrails: read-only transactions + 10s statement timeout
ALTER ROLE text2sql_readonly SET default_transaction_read_only = on;
ALTER ROLE text2sql_readonly SET statement_timeout = '10s';

-- Revoke any write/DDL privileges on public schema
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM text2sql_readonly;

-- Grant strictly read-only privileges
GRANT CONNECT ON DATABASE analytics_bi TO text2sql_readonly;
GRANT USAGE ON SCHEMA public TO text2sql_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO text2sql_readonly;

-- Ensure any future tables created by analytics_admin are also readable
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT ON TABLES TO text2sql_readonly;
