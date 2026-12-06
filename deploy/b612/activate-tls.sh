#!/bin/bash
set -euo pipefail
if [[ -f /etc/wxcollect/tls.env ]]; then
    # shellcheck disable=SC1091
    source /etc/wxcollect/tls.env
fi
domain="${WXCOLLECT_DOMAIN:-wxcollect.ocworld.online}"
expected_ip="${WXCOLLECT_EXPECTED_IP:-}"
[[ -n "$expected_ip" ]] || { echo "WXCOLLECT_EXPECTED_IP is required" >&2; exit 1; }
# Wait for public A resolution and avoid requesting a certificate with a stale AAAA record.
[[ "$(dig +time=4 +tries=1 +short A "$domain" @223.5.5.5 | sort -u)" = "$expected_ip" ]] || exit 0
[[ -z "$(dig +time=4 +tries=1 +short AAAA "$domain" @223.5.5.5)" ]] || exit 0
lineage="/etc/letsencrypt/live/$domain"
if [[ ! -s "$lineage/fullchain.pem" ]]; then
    # Limit ACME retries if DNS has propagated but validation still fails.
    stamp=/etc/wxcollect/last-certificate-attempt
    if [[ -f "$stamp" ]] && (( $(date +%s) - $(stat -c %Y "$stamp") < 21600 )); then
        exit 0
    fi
    touch "$stamp"
    certbot certonly --webroot -w /var/www/certbot --non-interactive --cert-name "$domain" -d "$domain" --keep-until-expiring --deploy-hook 'nginx -t && systemctl reload nginx'
fi
openssl x509 -noout -checkhost "$domain" -in "$lineage/fullchain.pem" | grep -Fq 'does match'
ready=/etc/wxcollect/wxcollect-tls-ready.conf
active=/etc/nginx/snippets/wxcollect-tls.conf
install -m 644 "$ready" "$active.new"
mv -T "$active.new" "$active"
if ! nginx -t; then
    printf '%s\n' 'ssl_reject_handshake on;' 'return 421;' > "$active"
    exit 1
fi
systemctl reload nginx
[[ "$(curl -sS -o /dev/null --resolve "$domain:443:127.0.0.1" -w '%{http_code}' "https://$domain/api/site/me")" = 401 ]]
systemctl disable --now wxcollect-tls.timer
