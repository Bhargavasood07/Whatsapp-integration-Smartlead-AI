#!/usr/bin/env bash
# Nightly encrypted backup for Supabase PostgreSQL + n8n workflows.
# Supabase Free has a 500 MB DB limit — schedule this via cron:
#   0 2 * * * /opt/wa-smartlead-ai/scripts/backup.sh >> /var/log/wa_backup.log 2>&1

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
BACKUP_DIR="${BACKUP_DIR:-$PROJECT_DIR/backups}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

if [[ -f "$PROJECT_DIR/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "$PROJECT_DIR/.env"
    set +a
fi

: "${DATABASE_URL:?DATABASE_URL must be set}"
: "${BACKUP_ENCRYPTION_PASSPHRASE:?BACKUP_ENCRYPTION_PASSPHRASE must be set}"

mkdir -p "$BACKUP_DIR"

DB_DUMP="$BACKUP_DIR/supabase_${TIMESTAMP}.sql.gz"
N8N_ARCHIVE="$BACKUP_DIR/n8n_workflows_${TIMESTAMP}.tar.gz"

echo "[$TIMESTAMP] Dumping Supabase database..."
pg_dump "$DATABASE_URL" --no-owner --no-privileges | gzip > "$DB_DUMP"
gpg --batch --yes --symmetric --cipher-algo AES256 \
    --passphrase "$BACKUP_ENCRYPTION_PASSPHRASE" \
    -o "${DB_DUMP}.gpg" "$DB_DUMP"
rm -f "$DB_DUMP"

echo "[$TIMESTAMP] Archiving n8n automation workflows..."
tar -czf "$N8N_ARCHIVE" -C "$PROJECT_DIR" automation
gpg --batch --yes --symmetric --cipher-algo AES256 \
    --passphrase "$BACKUP_ENCRYPTION_PASSPHRASE" \
    -o "${N8N_ARCHIVE}.gpg" "$N8N_ARCHIVE"
rm -f "$N8N_ARCHIVE"

# Retain last N days of encrypted backups
find "$BACKUP_DIR" -name "*.gpg" -type f -mtime +"$RETENTION_DAYS" -delete

echo "[$TIMESTAMP] Backup complete: ${DB_DUMP}.gpg and ${N8N_ARCHIVE}.gpg"
