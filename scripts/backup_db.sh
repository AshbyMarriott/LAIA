#!/bin/bash
# Back up LAIA's Postgres database from the running Compose stack.
#
#   scripts/backup_db.sh            write local/backups/laia-<timestamp>.dump
#   scripts/backup_db.sh --keep 14  also delete all but the 14 newest dumps
#
# The dump is pg_dump's custom format: compressed, and restored with pg_restore. It holds
# every table, chat history included, so treat it as private. local/ is gitignored.
# Run from anywhere; paths are relative to the repo root.
set -euo pipefail

cd "$(dirname "$0")/.."

DB_NAME=laia
DB_USER=laia
BACKUP_DIR=local/backups
keep=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --keep)
            keep="${2:-}"
            if ! [[ "$keep" =~ ^[1-9][0-9]*$ ]]; then
                echo "--keep needs a positive number" >&2
                exit 2
            fi
            shift 2
            ;;
        -h|--help)
            sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "Unknown argument: $1 (see --help)" >&2
            exit 2
            ;;
    esac
done

if ! docker compose ps --status running --services 2>/dev/null | grep -qx postgres; then
    echo "The Compose postgres service isn't running. Start it with: docker compose up -d postgres" >&2
    exit 1
fi

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
target="$BACKUP_DIR/$DB_NAME-$(date +%Y%m%d-%H%M%S).dump"
partial="$target.partial"
trap 'rm -f "$partial"' EXIT

# Write to a .partial file first, so a failed dump never looks like a good backup.
(umask 077 && docker compose exec -T postgres pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc >"$partial")
if [[ ! -s "$partial" ]]; then
    echo "pg_dump produced an empty file; no backup written" >&2
    exit 1
fi
mv "$partial" "$target"
echo "Backed up $DB_NAME to $target ($(du -h "$target" | cut -f1))"

if [[ -n "$keep" ]]; then
    # Timestamped names sort by age, oldest first.
    mapfile -t dumps < <(ls -1 "$BACKUP_DIR"/"$DB_NAME"-*.dump 2>/dev/null | sort)
    excess=$(( ${#dumps[@]} - keep ))
    for (( i = 0; i < excess; i++ )); do
        rm -f -- "${dumps[$i]}"
        echo "Removed old backup ${dumps[$i]}"
    done
fi

cat <<EOF

To restore it (this REPLACES the current contents of $DB_NAME):
  docker compose stop api
  docker compose exec -T postgres pg_restore -U $DB_USER -d $DB_NAME --clean --if-exists --no-owner <$target
  docker compose start api
EOF
