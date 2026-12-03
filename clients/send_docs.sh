#!/usr/bin/env bash
# send_docs.sh - Ubuntu client: upload every corpus file to the repository
# THROUGH SSLO, and show allow/block for each.
#
#   ./send_docs.sh https://repo.lab.local corpus 2
#      $1 = repository URL   $2 = folder of documents   $3 = seconds between files
#
# The client must trust the SSLO CA certificate (import it into
# /usr/local/share/ca-certificates and run update-ca-certificates).
# For a first smoke test you can add -k to curl to skip verification.
set -uo pipefail
REPO="${1:-https://repo.lab.local}"
DIR="${2:-corpus}"
PAUSE="${3:-1}"

for f in "$DIR"/*; do
  [[ "$f" == *manifest.csv ]] && continue
  code=$(curl -s -o /tmp/resp.html -w "%{http_code}" -F "file=@${f}" "${REPO}/upload")
  if [[ "$code" == "403" ]]; then
    printf "%-34s BLOCKED (403)\n" "$(basename "$f")"
  else
    tag=$(grep -o '"x_data_class":"[^"]*"' /tmp/resp.html | cut -d'"' -f4)
    printf "%-34s %s  tag: %s\n" "$(basename "$f")" "$code" "${tag:-?}"
  fi
  sleep "$PAUSE"
done
