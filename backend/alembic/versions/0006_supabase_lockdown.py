"""supabase lockdown: no Data API access to application tables

Supabase exposes the public schema through PostgREST to the `anon` and `authenticated`
roles, whose keys ship to browsers. This app talks to Postgres only through the API server,
so those roles get nothing: privileges are revoked and RLS is enabled with no policies.
The app's own role owns the tables and is unaffected. On plain Postgres (no such roles)
the function is a no-op. alembic/env.py re-runs it after every upgrade so tables added by
later migrations are covered too.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-30 16:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION apex_supabase_lockdown() RETURNS void
        LANGUAGE plpgsql AS $$
        DECLARE
            r record;
            roles text;
        BEGIN
            SELECT string_agg(quote_ident(rolname), ', ') INTO roles
            FROM pg_roles WHERE rolname IN ('anon', 'authenticated');
            IF roles IS NULL THEN
                RETURN;  -- not Supabase
            END IF;
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %s', roles);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %s', roles);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM %s', roles);
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %s', roles);
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %s', roles);
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM %s', roles);
            FOR r IN
                SELECT c.relname FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                  AND NOT c.relrowsecurity
                  AND pg_get_userbyid(c.relowner) = current_user
            LOOP
                EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', r.relname);
            END LOOP;
        END $$;
    """)
    op.execute("SELECT apex_supabase_lockdown()")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS apex_supabase_lockdown()")
