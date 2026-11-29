#!/bin/bash
# Write-once copy of MuleWatch's evidence, kept by root where the app cannot change or delete it.
#
# Runs as root (systemd timer, hourly). Each new file under evidence/ and media/ is copied once into
# $VAULT/files/ and made immutable (chattr +i): the app's own user, or anyone who takes over the app, cannot
# alter or remove it. A file that differs from its vaulted copy is reported (journal + changed-*.txt).
# Once a day: a consistent copy of the database (EvidenceFile hashes, hash-chained audit log) and a SHA-256
# list of the whole vault, both immutable too. Database copies older than DB_KEEP_DAYS are removed;
# evidence files are never removed.
#   Install:  see deploy/evidence-vault/README.md
set -euo pipefail
DATA=${MW_DATA:-/srv/apps/mulewatch/backend/data}
VAULT=${VAULT:-/srv/evidence-vault}
DB_KEEP_DAYS=${DB_KEEP_DAYS:-60}

umask 077
install -d -m 700 "$VAULT" "$VAULT/files" "$VAULT/db" "$VAULT/manifests"
now=$(date -u +%Y%m%dT%H%M%SZ); day=$(date -u +%Y%m%d)

seal() { chmod 400 "$1"; chattr +i "$1"; }

new=0; changed=0
cd "$DATA"
while IFS= read -r -d '' f; do
  dest="$VAULT/files/$f"
  if [ ! -e "$dest" ]; then
    mkdir -p "$(dirname "$dest")"
    cp --preserve=timestamps "$f" "$dest"
    seal "$dest"; new=$((new + 1))
  elif ! cmp -s "$f" "$dest"; then
    echo "$f" >> "$VAULT/manifests/changed-$now.txt"; changed=$((changed + 1))
  fi
done < <(find evidence media -type f -print0 2>/dev/null)

if [ ! -e "$VAULT/db/mulewatch-$day.db" ]; then
  python3 - "$DATA/mulewatch.db" "$VAULT/db/mulewatch-$day.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close()
PY
  seal "$VAULT/db/mulewatch-$day.db"
  (cd "$VAULT" && find files db -type f -print0 | sort -z | xargs -0 sha256sum) > "$VAULT/manifests/vault-$day.sha256"
  seal "$VAULT/manifests/vault-$day.sha256"
  find "$VAULT/db" -name 'mulewatch-*.db' -mtime +"$DB_KEEP_DAYS" -print0 |
    while IFS= read -r -d '' old; do chattr -i "$old"; rm -f "$old"; done
fi

if [ "$changed" -gt 0 ]; then
  [ -f "$VAULT/manifests/changed-$now.txt" ] && seal "$VAULT/manifests/changed-$now.txt"
  logger -p user.warning -t evidence-vault "$changed evidence file(s) differ from their vaulted copy: see $VAULT/manifests/changed-$now.txt"
fi
echo "evidence-vault: $new new file(s) sealed, $changed changed, vault $(du -sh "$VAULT" | cut -f1)"
