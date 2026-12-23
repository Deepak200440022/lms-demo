#!/usr/bin/env bash
# Self-signed TLS cert for the POC gateway (browser will warn — expected for POC).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CERT_DIR="$ROOT/nginx/certs"
if [[ -f "$CERT_DIR/gateway.crt" && -f "$CERT_DIR/gateway.key" ]]; then
  echo "Certificates already exist."
  exit 0
fi
openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "$CERT_DIR/gateway.key" \
  -out "$CERT_DIR/gateway.crt" \
  -days 825 -subj "/CN=securelearn.local/O=SecureLearn POC" \
  -addext "subjectAltName=DNS:localhost,DNS:securelearn.local,IP:127.0.0.1" 2>/dev/null
chmod 600 "$CERT_DIR/gateway.key"
echo "Certificates written to $CERT_DIR"