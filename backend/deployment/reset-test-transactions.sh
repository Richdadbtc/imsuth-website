#!/usr/bin/env bash
# Run only after the hospital confirms ALL live transactions are tests.
set -euo pipefail
cd "$(dirname "$0")/.."
paypoint() {
  docker compose --env-file deployment/staging.env -f deployment/compose.staging.yaml -f deployment/compose.vercel.yaml -p imsuth-paypoint "$@"
}
if [[ "${1:-}" != '--apply' ]]; then
  paypoint run --rm --no-deps web python manage.py reset_test_transactions
  echo 'Preview only. To reset after confirming all transactions are tests: bash deployment/reset-test-transactions.sh --apply'
  exit 0
fi
paypoint build web worker beat
# Pause only this project's writers before taking the recovery backup.
paypoint stop web worker beat
resume() {
  paypoint up -d --no-deps web worker beat
  for attempt in {1..60}; do
    if [[ "$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' imsuth-paypoint-web-1)" == healthy ]]; then
      docker exec imsuth-paypoint-nginx-1 nginx -t && docker exec imsuth-paypoint-nginx-1 nginx -s reload
      return
    fi
    sleep 2
  done
  echo 'PayPoint has not become healthy. Check web logs before retrying.' >&2
  return 1
}
trap resume EXIT
umask 077
mkdir -p ../backups
backup="$(cd ../backups && pwd)/paypoint-before-test-reset-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker exec imsuth-paypoint-db-1 sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner --no-acl' > "$backup"
test -s "$backup"
docker exec -i imsuth-paypoint-db-1 pg_restore --file=/dev/null < "$backup"
sha256sum "$backup" > "$backup.sha256"
echo "Verified recovery backup: $backup"
paypoint run --rm --no-deps web python manage.py reset_test_transactions
paypoint run --rm --no-deps web python manage.py reset_test_transactions --apply --confirm ALL_LIVE_TRANSACTIONS_ARE_TEST --backup-reference "$backup"
echo 'Reset completed. Restoring PayPoint services.'
