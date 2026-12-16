#!/usr/bin/env bash
# Movie Magic - Automated Amazon EC2 (Ubuntu) Deployment Script
# Sets up Python venv, Gunicorn systemd service, and Nginx reverse proxy on Port 80.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AWS_REGION="${AWS_REGION:-us-east-1}"
SNS_TOPIC_ARN="${SNS_TOPIC_ARN:-}"
FLASK_SECRET_KEY="${FLASK_SECRET_KEY:-$(python3 -c 'import secrets; print(secrets.token_hex(32))')}"

echo "=== 1. Installing system packages (Python3, venv, Nginx) ==="
sudo apt-get update -y
sudo apt-get install -y python3-pip python3-venv nginx

echo "=== 2. Creating Python virtual environment & installing dependencies ==="
cd "$APP_DIR"
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "=== 3. Configuring Gunicorn systemd service ==="
sudo tee /etc/systemd/system/movie-magic.service > /dev/null <<EOF
[Unit]
Description=Movie Magic Gunicorn Service
After=network.target

[Service]
User=$USER
Group=www-data
WorkingDirectory=$APP_DIR
Environment="PATH=$APP_DIR/venv/bin"
Environment="AWS_REGION=$AWS_REGION"
Environment="SNS_TOPIC_ARN=$SNS_TOPIC_ARN"
Environment="FLASK_SECRET_KEY=$FLASK_SECRET_KEY"
Environment="FLASK_DEBUG=false"
ExecStart=$APP_DIR/venv/bin/gunicorn --workers 3 --bind unix:$APP_DIR/movie-magic.sock -m 007 app:app

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now movie-magic

echo "=== 4. Configuring Nginx Reverse Proxy (Port 80) ==="
sudo tee /etc/nginx/sites-available/movie-magic > /dev/null <<EOF
server {
    listen 80;
    server_name _;

    location / {
        include proxy_params;
        proxy_pass http://unix:$APP_DIR/movie-magic.sock;
    }
}
EOF

sudo ln -sf /etc/nginx/sites-available/movie-magic /etc/nginx/sites-enabled/movie-magic
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl restart nginx

echo "=== Deployment Complete! ==="
echo "Make sure EC2 Security Group allows Inbound HTTP (Port 80) from 0.0.0.0/0"
echo "and your IAM Role (MovieMagicEC2Role) is attached to this EC2 instance."
PUBLIC_IP="$(curl -s http://checkip.amazonaws.com || echo '<EC2_PUBLIC_IP>')"
echo "Visit your live hosted website at: http://${PUBLIC_IP}/"
