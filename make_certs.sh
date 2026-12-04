#!/usr/bin/env bash
# make_certs.sh - self-signed TLS certificate for the lab repository server.
#
# The certificate is a proper SERVER (leaf) certificate: CA:FALSE, server
# authentication only, with the host name in subjectAltName. A plain
# "openssl req -x509" on Ubuntu marks the cert as a CA (CA:TRUE), which modern
# clients reject for servers and which breaks SSLO certificate forging when SSLO
# is told to trust this cert.
#
# SSLO must trust this certificate: import certs/repo.crt on the BIG-IP and use
# it (or a bundle containing it) as the server-side CA bundle.
set -euo pipefail
NAME="${1:-repo.lab.local}"
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -sha256 \
  -keyout certs/repo.key -out certs/repo.crt \
  -subj "/CN=${NAME}" \
  -addext "subjectAltName=DNS:${NAME}" \
  -addext "basicConstraints=critical,CA:FALSE" \
  -addext "keyUsage=critical,digitalSignature,keyEncipherment" \
  -addext "extendedKeyUsage=serverAuth"
echo "Created certs/repo.crt and certs/repo.key for ${NAME}"
openssl x509 -in certs/repo.crt -noout -subject -ext basicConstraints,extendedKeyUsage 2>/dev/null || true
