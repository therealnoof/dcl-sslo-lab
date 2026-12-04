#!/usr/bin/env bash
# make_certs.sh - TLS certificate for the lab repository server, issued by a
# small internal CA (the way an agency's internal PKI would do it).
#
# Creates (in certs/):
#   internal-ca.crt / internal-ca.key  - "DCL Lab Internal CA" (CA:TRUE). Created once, kept.
#   repo.key                           - the repo server's private key
#   repo.crt                           - server cert (CA:FALSE, serverAuth, SAN) + the CA, as a chain
#
# Why not a plain self-signed server cert?
#   * self-signed with CA:TRUE (what "openssl req -x509" gives on Ubuntu): SSLO trusts it,
#     but its client-side certificate forging stalls and resets.
#   * self-signed with CA:FALSE: SSLO refuses it ("unable to get local issuer certificate").
#   A CA-issued leaf avoids both. SSLO trusts certs/internal-ca.crt (server-side CA bundle).
set -euo pipefail
NAME="${1:-repo.lab.local}"
mkdir -p certs
cd certs

# 1. Internal CA - only if it doesn't exist yet, so SSLO's trust survives re-issuing the server cert.
if [[ ! -f internal-ca.crt || ! -f internal-ca.key ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 1825 -sha256 \
    -keyout internal-ca.key -out internal-ca.crt \
    -subj "/CN=DCL Lab Internal CA/O=F5 Lab" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" 2>/dev/null
  chmod 600 internal-ca.key
  echo "Created internal CA: certs/internal-ca.crt"
fi

# 2. Server key + signing request
openssl req -new -newkey rsa:2048 -nodes -keyout repo.key -out repo.csr -subj "/CN=${NAME}" 2>/dev/null
chmod 600 repo.key

# 3. Sign it as a proper server (leaf) certificate
cat > repo.ext <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:${NAME}
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
EOF
openssl x509 -req -in repo.csr -CA internal-ca.crt -CAkey internal-ca.key -CAcreateserial \
  -days 365 -sha256 -extfile repo.ext -out repo-leaf.crt 2>/dev/null

# 4. The repo serves leaf + CA (a complete chain)
cat repo-leaf.crt internal-ca.crt > repo.crt
rm -f repo.csr repo.ext

openssl verify -CAfile internal-ca.crt repo-leaf.crt
echo "Created certs/repo.crt (chain) and certs/repo.key for ${NAME}"
echo "SSLO must trust: certs/internal-ca.crt  (import it as the server-side CA bundle)"
