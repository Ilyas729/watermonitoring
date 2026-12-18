#!/usr/bin/env bash
# Генерация самоподписанного сертификата для демонстрации TLS на шлюзе.
# Использование: bash deploy/tls/gen-cert.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
CERTS="$DIR/certs"
mkdir -p "$CERTS"
openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
    -keyout "$CERTS/platform-key.pem" \
    -out "$CERTS/platform.pem" \
    -subj "/C=RU/O=GidroMonitor/CN=localhost" \
    -addext "subjectAltName=DNS:localhost,DNS:gateway,IP:127.0.0.1"
echo "Готово: $CERTS/platform.pem"
echo "Подключение: docker compose --profile edge up gateway"
