#!/usr/bin/env bash
# 60 - TLS and request-signing material, generated ON Aurora as workrun (files 0600, directory 0700):
#   ca.key / ca.pem         the workhost's own CA (EC P-256, 10 years); Semechka pins ca.pem
#   server.key / server.pem server certificate (825 days), SANs 192.168.20.98, 192.168.20.115, aurora, jazni
#   hmac.key                32 random bytes as hex: the request-signing key shared with Semechka
# Nothing secret is printed: only the CA fingerprint, the certificate's names and dates, and the key id (a hash prefix
# that is sent in every request header anyway). Existing material is kept; --renew-server re-issues the server cert.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
S="$ROOT/secrets"
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$S"
renew=0; [ "${1:-}" = "--renew-server" ] && renew=1

as_account bash -c '
set -euo pipefail
umask 077
cd "'"$S"'"
[ -f ca.key ] || openssl ecparam -name prime256v1 -genkey -noout -out ca.key
[ -f ca.pem ] || openssl req -x509 -new -key ca.key -sha256 -days 3650 -subj "/CN=Semechka Workhost CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" -addext "keyUsage=critical,keyCertSign,cRLSign" -out ca.pem
[ -f server.key ] || openssl ecparam -name prime256v1 -genkey -noout -out server.key
if [ ! -f server.pem ] || [ '"$renew"' = 1 ] || ! openssl x509 -checkend 2592000 -noout -in server.pem >/dev/null; then
  printf "subjectAltName=%s\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n" \
    "'"$SANS"'" > server.ext
  openssl req -new -key server.key -subj "/CN=semechka-workhost" -out server.csr
  openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAserial ca.srl -CAcreateserial -days 825 -sha256 \
    -extfile server.ext -out server.pem 2>/dev/null
  rm -f server.csr server.ext
fi
[ -f hmac.key ] || openssl rand -hex 32 > hmac.key
chmod 600 ./*
'
say "files (mode owner size name)"
stat -c '%a %U %s %n' "$S"/*
say "CA"
openssl x509 -in "$S/ca.pem" -noout -subject -enddate -fingerprint -sha256
say "server certificate"
openssl x509 -in "$S/server.pem" -noout -subject -enddate -ext subjectAltName
openssl verify -CAfile "$S/ca.pem" "$S/server.pem"
if [ -x "$ROOT/app/venv/bin/python" ]; then
  say "HMAC key id"
  for k in hmac.key probe.key; do [ -f "$S/$k" ] && echo "$k: $(as_account env PYTHONPATH="$ROOT/app/src" "$ROOT/app/venv/bin/python" -m semechka_workhost keyid "$S/$k")"; done
fi
