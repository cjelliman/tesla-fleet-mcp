#!/usr/bin/env bash
set -euo pipefail

CONFIG_DIR="$(cd "$(dirname "$0")/.." && pwd)/config"
mkdir -p "$CONFIG_DIR"

TLS_KEY="$CONFIG_DIR/tls-key.pem"
TLS_CERT="$CONFIG_DIR/tls-cert.pem"
FLEET_PRIV="$CONFIG_DIR/fleet-private-key.pem"
FLEET_PUB="$CONFIG_DIR/com.tesla.3p.public-key.pem"

if [[ ! -f "$TLS_CERT" || ! -f "$TLS_KEY" ]]; then
  echo "Generating internal TLS certificate for tesla-http-proxy..."
  openssl req -x509 -nodes -newkey ec \
    -pkeyopt ec_paramgen_curve:prime256v1 \
    -keyout "$TLS_KEY" \
    -out "$TLS_CERT" \
    -days 825 \
    -subj "/CN=tesla-http-proxy" \
    -addext "subjectAltName=DNS:tesla-http-proxy,DNS:localhost,IP:127.0.0.1"
  chmod 600 "$TLS_KEY"
  chmod 644 "$TLS_CERT"
  echo "  Created: $TLS_CERT and $TLS_KEY"
else
  echo "TLS cert/key already exist in $CONFIG_DIR — skipping."
fi

if [[ ! -f "$FLEET_PRIV" ]]; then
  echo "Generating Tesla Fleet API EC (prime256v1) private/public key pair..."
  openssl ecparam -name prime256v1 -genkey -noout -out "$FLEET_PRIV"
  openssl ec -in "$FLEET_PRIV" -pubout -out "$FLEET_PUB"
  chmod 600 "$FLEET_PRIV"
  chmod 644 "$FLEET_PUB"
  echo "  Created: $FLEET_PRIV (keep secret!)"
  echo "  Created: $FLEET_PUB"
  echo ""
  echo "Next steps for Tesla Virtual Key pairing:"
  echo "  1. Host $FLEET_PUB at:"
  echo "     https://<your-domain>/.well-known/appspecific/com.tesla.3p.public-key.pem"
  echo "  2. Register your partner domain via Tesla Fleet API."
  echo "  3. Pair the virtual key with your vehicle at: https://tesla.com/_ak/<your-domain>"
else
  echo "Tesla Fleet private key already exists at $FLEET_PRIV — skipping."
fi
