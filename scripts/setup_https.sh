#!/usr/bin/env bash
# Ubuntu/Debian host with nginx and certbot installed. One demo vhost per host.
# Explicitly invoked by the administrator after DNS and firewall checks.
set -euo pipefail
if [[ $# -lt 2 || $# -gt 3 || $EUID -ne 0 ]]; then
    echo "Usage: sudo bash scripts/setup_https.sh DOMAIN EMAIL [PUBLIC_LOOPBACK_PORT]" >&2
    exit 2
fi
domain=$1 email=$2 port=${3:-8502}
if ! [[ "$domain" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?)+$ ]] ||
   ! [[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] || (( port < 1024 || port > 65535 )); then
    echo "Invalid domain or port" >&2; exit 2
fi
# Never accept the default private service ports as a reverse-proxy target.
if [[ "$port" == 8000 || "$port" == 8501 ]]; then
    echo "Refusing default private API/dashboard ports." >&2; exit 2
fi
for cmd in nginx certbot curl systemctl docker; do command -v "$cmd" >/dev/null; done
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
site="/etc/nginx/conf.d/warehouse-optimization.conf"
cert="/etc/letsencrypt/live/$domain"
marker="# Managed by warehouse-optimization setup_https.sh"
if [[ -L "$site" ]] || { [[ -e "$site" ]] && ! grep -Fxq "$marker" "$site"; }; then
    echo "Refusing to overwrite an unmanaged nginx configuration: $site" >&2; exit 1
fi
# Existing managed configuration may only be reused for the same hostname.
if [[ -f "$site" ]] && ! grep -Fq "server_name $domain;" "$site"; then
    echo "Managed configuration belongs to a different domain; review manually." >&2; exit 1
fi
# Resolve the actual running public dashboard, not merely an arbitrary Streamlit port.
compose=(docker compose --project-directory "$root" -f "$root/docker-compose.yml" -f "$root/docker-compose.public.yml")
if [[ "$("${compose[@]}" port public-dashboard 8501)" != "127.0.0.1:$port" ]]; then
    echo "Expected public-dashboard to publish only 127.0.0.1:$port; check Compose." >&2; exit 1
fi
"${compose[@]}" exec -T public-dashboard python -c '
import os, json, urllib.request
assert os.environ.get("WAREHOUSE_DASHBOARD_MODE") == "public"
assert not os.environ.get("WAREHOUSE_API_KEY") and not os.environ.get("WAREHOUSE_DASHBOARD_PASSWORD")
assert os.environ.get("WAREHOUSE_API_URL") == "http://public-api:8000"
with urllib.request.urlopen("http://public-api:8000/health", timeout=5) as r:
    assert json.load(r)["mode"] == "public-reference"
'
curl --fail --silent --show-error "http://127.0.0.1:$port/_stcore/health" >/dev/null
install -d -m 0755 /var/www/warehouse-acme/.well-known/acme-challenge
# Validate and restore the previous configuration if nginx rejects the new one.
install_site() {
    local template=$1 backup candidate
    backup=$(mktemp); candidate=$(mktemp)
    local existed=0
    if [[ -f "$site" ]]; then cp "$site" "$backup"; existed=1; fi
    sed -e "s/__DOMAIN__/$domain/g" -e "s/__PORT__/$port/g" "$template" > "$candidate"
    install -m 0644 "$candidate" "$site"
    if ! nginx -t || ! systemctl reload nginx; then
        if (( existed )); then install -m 0644 "$backup" "$site"; else rm -f "$site"; fi
        nginx -t && systemctl reload nginx || true
        rm -f "$backup" "$candidate"; return 1
    fi
    rm -f "$backup" "$candidate"
}
systemctl enable --now nginx
if [[ ! -s "$cert/fullchain.pem" || ! -s "$cert/privkey.pem" ]]; then
    install_site "$root/deploy/nginx/bootstrap.conf.template"
    certbot certonly --webroot -w /var/www/warehouse-acme --cert-name "$domain" -d "$domain" \
        --email "$email" --agree-tos --non-interactive
fi
install_site "$root/deploy/nginx/https.conf.template"
hook=/etc/letsencrypt/renewal-hooks/deploy/warehouse-nginx-reload.sh
install -d -m 0755 "$(dirname "$hook")"
if [[ -e "$hook" || -L "$hook" ]]; then
    echo "Existing renewal hook retained; verify it reloads nginx: $hook"
else
    printf '#!/bin/sh\nnginx -t && systemctl reload nginx\n' > "$hook"
    chmod 0755 "$hook"
fi
echo "HTTPS configured: https://$domain"
echo "Verify public demo, private ports, and certificate renewal before sharing."
