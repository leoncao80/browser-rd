#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Generate a self-signed certificate for browser-rd native TLS (LAN / Tailscale).
# Usage: deploy/tls/gen-selfsigned.sh [OUT_DIR] [HOSTNAME_OR_IP ...]
#   ./deploy/tls/gen-selfsigned.sh ~/.config/rd-agent/tls 192.168.1.20 myhost.local
# Then run: python3 agent.py --tls-cert ~/.config/rd-agent/tls/cert.pem \
#                            --tls-key  ~/.config/rd-agent/tls/key.pem
# Browsers will warn until you trust the certificate; for a publicly trusted cert
# use Tailscale Serve, Caddy, or your own ACME/reverse-proxy setup instead.
set -euo pipefail

OUT="${1:-$HOME/.config/rd-agent/tls}"
shift || true
CN="${1:-$(hostname)}"

if ! command -v openssl >/dev/null 2>&1; then
  echo "需要 openssl（apt install openssl）" >&2
  exit 1
fi

mkdir -p "$OUT"
chmod 700 "$OUT"

SAN="DNS:${CN},DNS:localhost,IP:127.0.0.1,IP:::1"
for name in "$@"; do
  if [[ "$name" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || [[ "$name" == *:* ]]; then
    SAN="${SAN},IP:${name}"
  else
    SAN="${SAN},DNS:${name}"
  fi
done

openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
  -keyout "$OUT/key.pem" -out "$OUT/cert.pem" \
  -subj "/CN=${CN}" \
  -addext "subjectAltName=${SAN}" \
  -addext "keyUsage=digitalSignature,keyEncipherment" \
  -addext "extendedKeyUsage=serverAuth"

chmod 600 "$OUT/key.pem"
chmod 644 "$OUT/cert.pem"

echo "已生成:"
echo "  cert: $OUT/cert.pem"
echo "  key : $OUT/key.pem"
echo
echo "启动示例:"
echo "  python3 agent.py --tls-cert $OUT/cert.pem --tls-key $OUT/key.pem"
echo "（或在 ~/.config/rd-agent/config.json 中设置 tls_cert / tls_key）"
