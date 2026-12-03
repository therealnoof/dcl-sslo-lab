#!/usr/bin/env bash
# make_certs.sh - self-signed TLS certificate for the lab repository server.
# SSLO re-signs traffic toward the client with its own CA, so this cert only
# needs to be accepted by SSLO (set server cert validation to "ignore" in the
# lab, or import certs/repo.crt into SSLO's trusted CA bundle).
set -euo pipefail
NAME="${1:-repo.lab.local}"
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
  -keyout certs/repo.key -out certs/repo.crt \
  -subj "/CN=${NAME}" -addext "subjectAltName=DNS:${NAME}"
echo "Created certs/repo.crt and certs/repo.key for ${NAME}"
