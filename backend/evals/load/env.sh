# Source this to point the backend at the disposable load-test database (local embedded Postgres).
# Every value is set explicitly so a repo-root .env (Supabase, Gemini) can never leak in.
PG_SOCKET="${PG_SOCKET:-/run/user/1000/python_PostgresServer/2e704e8af4}"
export DATABASE_URL="${LOAD_DATABASE_URL:-postgresql+psycopg://postgres@/apex_load?host=$PG_SOCKET}"
export MIGRATION_DATABASE_URL="$DATABASE_URL"
export JWT_SECRET="load-test-secret-0123456789abcdef-0123456789"
export BOOTSTRAP_ADMIN_PASSWORD='ChangeMe!12345'
export CELERY_EAGER=true
export EMAIL_BACKEND=log
export STORAGE_BACKEND=local
export STORAGE_DIR="${STORAGE_DIR:-/tmp/apex-load-uploads}"
export GEMINI_API_KEY=""
export REDIS_URL=redis://localhost:6379/15
