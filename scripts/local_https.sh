#!/usr/bin/env bash
# Makes the certificates for HTTPS on the local network, with no internet needed.
# Run it as the user that the proxy runs as, not with sudo.
#
#   scripts/local_https.sh <folder> [name]      name defaults to <hostname>.local
#
# ca.crt       install and trust this once on each phone or tablet
# issuer.pem   signs the server certificate. It never leaves the Pi
# server.pem   what the proxy uses. Run the script again to renew it; devices need nothing.
#
# The key of ca.crt is thrown away once it has signed the issuer. The issuer is limited to this
# name and the names under it. The limit is not only on ca.crt, because a device need not apply
# limits that it finds on the certificate it was told to trust.
#
# The lifetimes are long on purpose. The Pi has no battery-backed clock, so off-grid its time
# can be wrong, and a certificate that must be renewed every few hours could then fail.
set -euo pipefail
umask 077

fail() {
  echo "local_https: $*" >&2
  exit 1
}

# Quiet when it works. OpenSSL is chatty even then, so its words are shown only on failure.
ssl() {
  openssl "$@" >"$work/log" 2>&1 || { cat "$work/log" >&2; fail "openssl $1 failed"; }
}

folder=${1:?usage: local_https.sh <folder> [name]}
name=${2:-$(hostname).local}
[[ $name =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || fail "the name must look like pi.local, in lower case: $name"
[[ $(id -u) != 0 ]] || fail "run it without sudo, or the proxy cannot read the files"
mkdir -p "$folder"
cd "$folder"
for file in ca.crt issuer.pem server.pem; do
  if [[ -e $file && ! -f $file ]]; then fail "$folder/$file is not a file. Remove it and run this again"; fi
done
work=$(mktemp -d ./new.XXXXXX)
# The authority's key is kept in memory where there is a place for it: a file deleted from an
# SD card can sometimes be read back.
memory=$work
if [[ -d /dev/shm && -w /dev/shm ]]; then memory=$(mktemp -d /dev/shm/local_https.XXXXXX); fi
trap 'rm -rf "$work" "$memory"' EXIT

echo "the clock says $(date -u '+%Y-%m-%d %H:%M UTC'). If that is wrong, set it and run this again."

key=(-newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -sha256)
cat > "$work/cnf" <<CNF
[req]
distinguished_name = dn
prompt = no
[dn]
CN = camp-tender $name
[ca]
basicConstraints = critical, CA:TRUE, pathlen:1
keyUsage = critical, keyCertSign
subjectKeyIdentifier = hash
nameConstraints = critical, @limits
[issuer]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
nameConstraints = critical, @limits
[server]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:$name
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
[limits]
permitted;DNS.0 = $name
excluded;IP.0 = 0.0.0.0/0.0.0.0
excluded;IP.1 = 0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0
CNF

if [[ -e ca.crt && -e issuer.pem ]]; then
  limits=$(openssl x509 -in issuer.pem -noout -text) || fail "$folder/issuer.pem cannot be read"
  grep -qxE "[[:space:]]*DNS:${name//./\\.}" <<<"$limits" ||
    fail "the authority in $folder is for another name. Move ca.crt and issuer.pem away to make a" \
      "new one; every device must then trust the new one"
elif [[ -e ca.crt || -e issuer.pem ]]; then
  fail "$folder has only one of ca.crt and issuer.pem. Restore the other. Or remove it to make a" \
    "new authority, which every device must then trust"
else
  ssl req -x509 -new "${key[@]}" -days 3650 -config "$work/cnf" -extensions ca \
    -keyout "$memory/ca.key" -out "$work/ca.crt"
  ssl req -new "${key[@]}" -config "$work/cnf" -subj "/CN=camp-tender issuer $name" \
    -keyout "$work/issuer.key" -out "$work/issuer.csr"
  ssl x509 -req -in "$work/issuer.csr" -CA "$work/ca.crt" -CAkey "$memory/ca.key" -sha256 \
    -days 3650 -set_serial "0x$(openssl rand -hex 16)" -extfile "$work/cnf" -extensions issuer \
    -out "$work/issuer.crt"
  rm "$memory/ca.key"
  cat "$work/issuer.crt" "$work/issuer.key" > "$work/issuer.pem"
  mv "$work/issuer.pem" issuer.pem
  mv "$work/ca.crt" ca.crt
fi

# Apple devices refuse a server certificate that is valid for more than 825 days.
ssl req -new "${key[@]}" -config "$work/cnf" -subj "/CN=$name" \
  -keyout "$work/server.key" -out "$work/server.csr"
ssl x509 -req -in "$work/server.csr" -CA issuer.pem -CAkey issuer.pem -sha256 -days 800 \
  -set_serial "0x$(openssl rand -hex 16)" -extfile "$work/cnf" -extensions server \
  -out "$work/server.crt"
ssl x509 -in issuer.pem -out "$work/chain.crt"
ssl verify -CAfile ca.crt -untrusted "$work/chain.crt" -purpose sslserver \
  -verify_hostname "$name" "$work/server.crt"
# One file, so that a power cut cannot leave a key and a certificate that do not match.
cat "$work/server.crt" "$work/chain.crt" "$work/server.key" > "$work/server.pem"
mv "$work/server.pem" server.pem

echo "https://$name: $(openssl x509 -in server.pem -noout -enddate)"
echo "trust this on each device: $folder/ca.crt"
openssl x509 -in ca.crt -noout -fingerprint -sha256
