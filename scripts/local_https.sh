#!/usr/bin/env bash
# Makes the certificates for HTTPS on the local network, with no internet needed.
#
#   scripts/local_https.sh <folder> [name]      name defaults to <hostname>.local
#
# ca.crt      install and trust this once on each phone or tablet
# ca.key      never leaves the Pi
# server.*    what the proxy uses. Run the script again to renew them; devices need nothing.
#
# The lifetimes are long on purpose. The Pi has no battery-backed clock, so off-grid its time
# can be wrong, and a certificate that must be renewed every few hours could then fail.
set -euo pipefail
umask 077

folder=${1:?usage: local_https.sh <folder> [name]}
name=${2:-$(hostname).local}
if ! [[ $name =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]]; then
  echo "the name must look like pi.local, in lower case: $name" >&2
  exit 1
fi
mkdir -p "$folder"
cd "$folder"
work=$(mktemp -d ./new.XXXXXX)
trap 'rm -rf "$work"' EXIT

if [[ -e ca.key || -e ca.crt ]]; then
  if ! openssl x509 -in ca.crt -noout -ext nameConstraints | grep -qxE "[[:space:]]*DNS:${name//./\\.}"; then
    echo "the authority in $folder is for another name. Move it away to make a new one;" >&2
    echo "every device must then trust the new one." >&2
    exit 1
  fi
else
  # Good for this one name and for no IP address: with a stolen ca.key, nobody can pose as
  # another site to a device that trusts it.
  cat > "$work/ca.cnf" <<CNF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = camp-tender $name
[ext]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign
subjectKeyIdentifier = hash
nameConstraints = critical, permitted;DNS:$name, excluded;IP:0.0.0.0/0.0.0.0, excluded;IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0
CNF
  openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -sha256 \
    -days 3650 -config "$work/ca.cnf" -keyout "$work/ca.key" -out "$work/ca.crt" 2>/dev/null
  mv "$work/ca.key" ca.key
  mv "$work/ca.crt" ca.crt
fi

# Apple devices refuse a server certificate that is valid for more than 825 days.
cat > "$work/server.cnf" <<CNF
[req]
distinguished_name = dn
prompt = no
[dn]
CN = $name
[ext]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:$name
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
CNF
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -sha256 \
  -config "$work/server.cnf" -keyout "$work/server.key" -out "$work/server.csr" 2>/dev/null
openssl x509 -req -in "$work/server.csr" -CA ca.crt -CAkey ca.key -sha256 -days 800 \
  -set_serial "0x$(openssl rand -hex 16)" -extfile "$work/server.cnf" -extensions ext \
  -out "$work/server.crt" 2>/dev/null
openssl verify -CAfile ca.crt -verify_hostname "$name" "$work/server.crt" >/dev/null
mv "$work/server.key" server.key
mv "$work/server.crt" server.crt

echo "https://$name: server certificate good until $(openssl x509 -in server.crt -noout -enddate | cut -d= -f2)"
echo "trust this on each device: $folder/ca.crt"
openssl x509 -in ca.crt -noout -fingerprint -sha256
