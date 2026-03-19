#!/usr/bin/env bash
# =============================================================================
# deploy/setup.sh — ONE-TIME bootstrap for a fresh GCE VM
#
# Run this ONCE after creating the VM:
#   gcloud compute ssh codesense-vm --zone=us-central1-a -- 'bash ~/deploy/setup.sh'
#
# What it does:
#   1. Installs Docker + Docker Compose
#   2. Installs Nginx + Certbot (for free HTTPS via Let's Encrypt)
#   3. Configures Nginx as a reverse proxy for CodeSense
#   4. Obtains an SSL certificate
#
# Prerequisites:
#   - Set DOMAIN and EMAIL below before running
#   - The domain must already point to this VM's external IP (A record)
# =============================================================================
set -euo pipefail

# ── CONFIGURE THESE ──────────────────────────────────────────────────────────
DOMAIN="${DOMAIN:-codesense.yourdomain.com}"   # your actual domain
EMAIL="${EMAIL:-admin@yourdomain.com}"         # for Let's Encrypt expiry alerts
# ─────────────────────────────────────────────────────────────────────────────

echo "=== [1/5] Installing Docker ==="
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
# Apply group change without logging out (works for the rest of this script)
newgrp docker <<'DOCKER_GROUP'
  echo "Docker group active"
DOCKER_GROUP

echo "=== [2/5] Installing Docker Compose (v2) ==="
COMPOSE_VERSION="v2.27.0"
sudo curl -SL \
  "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-x86_64" \
  -o /usr/local/bin/docker-compose
sudo chmod +x /usr/local/bin/docker-compose
docker-compose --version

echo "=== [3/5] Installing Nginx + Certbot ==="
sudo apt-get update -qq
sudo apt-get install -y nginx certbot python3-certbot-nginx

echo "=== [4/5] Configuring Nginx ==="
NGINX_CONF="/etc/nginx/sites-available/codesense"

sudo tee "$NGINX_CONF" > /dev/null <<NGINX
server {
    listen 80;
    server_name ${DOMAIN};

    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header   Host \$host;
        proxy_set_header   X-Real-IP \$remote_addr;
        proxy_set_header   X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_read_timeout 120s;
    }
}
NGINX

sudo ln -sf "$NGINX_CONF" /etc/nginx/sites-enabled/codesense
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx

echo "=== [5/5] Obtaining SSL certificate (Let's Encrypt) ==="
sudo certbot --nginx \
  -d "${DOMAIN}" \
  --non-interactive \
  --agree-tos \
  --email "${EMAIL}"

# Auto-renew (certbot installs a systemd timer, but let's add cron as backup)
(crontab -l 2>/dev/null; echo "0 3 * * * certbot renew --quiet && systemctl reload nginx") | crontab -

echo ""
echo "======================================================"
echo " Setup complete!"
echo " HTTPS is live at: https://${DOMAIN}"
echo " Next step: run deploy/start.sh to launch CodeSense"
echo "======================================================"
