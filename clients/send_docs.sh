#!/usr/bin/env bash
# send_docs.sh - Ubuntu client: upload every corpus file to the repository
# THROUGH SSLO, and show allow/block for each.
#
#   ./send_docs.sh https://repo.lab.local sample_corpus 2
#   INSECURE=1 ./send_docs.sh https://repo.lab.local sample_corpus 2   # skip cert checks
#      $1 = repository URL   $2 = folder of documents   $3 = seconds between files
#
# INSECURE=1 adds curl -k, for when the client doesn't trust the certificate
# SSLO presents. Classification, tagging and blocking work the same either way.
set -uo pipefail
REPO="${1:-https://repo.lab.local}"
DIR="${2:-sample_corpus}"
PAUSE="${3:-1}"
OPTS=(-s -m 30)
[[ "${INSECURE:-0}" == "1" ]] && OPTS+=(-k)

for f in "$DIR"/*; do
  [[ "$f" == *manifest.csv ]] && continue
  code=$(curl "${OPTS[@]}" -o /tmp/resp.html -w "%{http_code}" -F "file=@${f}" "${REPO}/upload")
  if [[ "$code" == "403" ]]; then
    printf "%-34s BLOCKED (403)\n" "$(basename "$f")"
  elif [[ "$code" == "000" ]]; then
    printf "%-34s FAILED (no HTTP response - TLS or network; try INSECURE=1)\n" "$(basename "$f")"
  else
    tag=$(grep -o '"x_data_class":"[^"]*"' /tmp/resp.html | cut -d'"' -f4)
    printf "%-34s %s  tag: %s\n" "$(basename "$f")" "$code" "${tag:-?}"
  fi
  sleep "$PAUSE"
done
