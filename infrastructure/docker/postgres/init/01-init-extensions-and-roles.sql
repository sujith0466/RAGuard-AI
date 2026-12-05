-- Fresh-cluster initialization for Veritas RAG PostgreSQL 15 + pgsodium 3.1.11.
-- Runs only on empty PGDATA via /docker-entrypoint-initdb.d/.

CREATE EXTENSION IF NOT EXISTS pgsodium;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auth_authority_role') THEN
        CREATE ROLE auth_authority_role NOLOGIN;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sec_admin') THEN
        CREATE ROLE sec_admin LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'raguard_auth_worker') THEN
        CREATE ROLE raguard_auth_worker LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'raguard_compliance') THEN
        CREATE ROLE raguard_compliance LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'raguard_app') THEN
        CREATE ROLE raguard_app LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;
