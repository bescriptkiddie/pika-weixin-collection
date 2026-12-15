#!/bin/bash
# Repeatable atomic deployment for wxcollect on B612.
# Usage: WXCOLLECT_SSH_HOST=<user@host_or_ip> ./deploy/b612/deploy.sh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET_HOST="${WXCOLLECT_SSH_HOST:-${1:-}}"
if [[ -z "$TARGET_HOST" ]]; then
    echo "Usage: WXCOLLECT_SSH_HOST=<host> $0" >&2
    exit 1
fi

if [[ "${WXCOLLECT_SKIP_PREFLIGHT:-0}" != "1" ]]; then
    echo "[1/5] Running backend test suite..."
    (cd "$ROOT_DIR" && NO_PROXY=127.0.0.1,localhost WXCOLLECT_TEST_SOURCE=. uv run pytest -q)

    echo "[2/5] Building frontend (b612 mode)..."
    (cd "$ROOT_DIR/frontend" && npm run build:b612)
else
    echo "[1-2/5] Skipping preflight (already verified)..."
fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
REVISION="$(git -C "$ROOT_DIR" rev-parse HEAD 2>/dev/null || echo unknown)"
STAGE_REMOTE="/opt/wxcollect/.deploy-stage-$STAMP"

SSH_OPTS=(
    -o BatchMode=yes
    -o IPQoS=none
    -o ConnectTimeout=10
    -o ControlMaster=auto
    -o "ControlPath=/tmp/wxcollect-ssh-%C"
    -o ControlPersist=60s
)

for attempt in 1 2 3 4 5; do
    if ssh "${SSH_OPTS[@]}" "$TARGET_HOST" "true" 2>/dev/null; then
        break
    fi
    sleep 2
done

echo "[3/5] Uploading release bundle to $TARGET_HOST..."
ssh "${SSH_OPTS[@]}" "$TARGET_HOST" "rm -rf '$STAGE_REMOTE' && mkdir -p -m 0700 '$STAGE_REMOTE/backend' '$STAGE_REMOTE/site' '$STAGE_REMOTE/systemd' '$STAGE_REMOTE/nginx' '$STAGE_REMOTE/www'"

COPYFILE_DISABLE=1 tar --no-xattrs -C "$ROOT_DIR" -czf - \
    api.py main.py LICENSE pyproject.toml uv.lock src \
    | ssh "${SSH_OPTS[@]}" "$TARGET_HOST" "tar -xzf - -C '$STAGE_REMOTE/backend'"

scp -q "${SSH_OPTS[@]}" \
    "$ROOT_DIR/deploy/b612/audit.py" \
    "$ROOT_DIR/deploy/b612/bili_media.py" \
    "$ROOT_DIR/deploy/b612/mcp_server.py" \
    "$ROOT_DIR/deploy/b612/monid_reader.py" \
    "$ROOT_DIR/deploy/b612/social_topics.py" \
    "$ROOT_DIR/deploy/b612/public_collection.py" \
    "$ROOT_DIR/deploy/b612/public_discovery.py" \
    "$ROOT_DIR/deploy/b612/public_reader.py" \
    "$ROOT_DIR/deploy/b612/server.py" \
    "$ROOT_DIR/deploy/b612/wechat_media.py" \
    "$ROOT_DIR/deploy/b612/xhs_media.py" \
    "$ROOT_DIR/deploy/b612/youmind_client.py" \
    "$TARGET_HOST:$STAGE_REMOTE/backend/"

scp -q "${SSH_OPTS[@]}" \
    "$ROOT_DIR/deploy/b612/audit.py" \
    "$ROOT_DIR/deploy/b612/identity.py" \
    "$ROOT_DIR/deploy/b612/provision.py" \
    "$ROOT_DIR/deploy/b612/site_server.py" \
    "$ROOT_DIR/deploy/b612/wxcollect_backup.py" \
    "$TARGET_HOST:$STAGE_REMOTE/site/"

scp -q "${SSH_OPTS[@]}" \
    "$ROOT_DIR/deploy/b612/wxcollect.service" \
    "$ROOT_DIR/deploy/b612/wxcollect-identity.service" \
    "$ROOT_DIR/deploy/b612/wxcollect-member@.service" \
    "$ROOT_DIR/deploy/b612/wxcollect-member@.socket" \
    "$ROOT_DIR/deploy/b612/wxcollect-members.slice" \
    "$ROOT_DIR/deploy/b612/wxcollect-provision.service" \
    "$ROOT_DIR/deploy/b612/wxcollect-provision.path" \
    "$ROOT_DIR/deploy/b612/wxcollect-provision.timer" \
    "$ROOT_DIR/deploy/b612/wxcollect-backup.service" \
    "$ROOT_DIR/deploy/b612/wxcollect-backup.timer" \
    "$ROOT_DIR/deploy/b612/wxcollect-backup-verify.service" \
    "$ROOT_DIR/deploy/b612/wxcollect-backup-verify.timer" \
    "$TARGET_HOST:$STAGE_REMOTE/systemd/"

scp -q "${SSH_OPTS[@]}" \
    "$ROOT_DIR/deploy/b612/wxcollect-app.conf" \
    "$ROOT_DIR/deploy/b612/wxcollect-routing.conf" \
    "$ROOT_DIR/deploy/b612/wxcollect-worker-proxy.conf" \
    "$ROOT_DIR/deploy/b612/wxcollect-tls-ready.conf" \
    "$ROOT_DIR/deploy/b612/wxcollect.conf" \
    "$ROOT_DIR/deploy/b612/activate-tls.sh" \
    "$TARGET_HOST:$STAGE_REMOTE/nginx/"

COPYFILE_DISABLE=1 tar --no-xattrs -C "$ROOT_DIR/frontend/dist" -czf - . \
    | ssh "${SSH_OPTS[@]}" "$TARGET_HOST" "tar -xzf - -C '$STAGE_REMOTE/www'"

echo "[4/5] Activating release and reloading services..."
ssh "${SSH_OPTS[@]}" "$TARGET_HOST" "STAGE='$STAGE_REMOTE' STAMP='$STAMP' REVISION='$REVISION' bash -s" <<'REMOTE_EOF'
set -euo pipefail

# Members and the site owner use the existing service credential, never a bundled key.
test -s /etc/wxcollect/monid/api-key || { echo "Missing site Monid credential. No release activated." >&2; exit 1; }

# 1. Install backend & site python files (preserve /opt/wxcollect/backend/data symlink)
install -d -m 0700 -o root -g root /var/backups/wxcollect
install -d -m 0755 /opt/wxcollect/backend /opt/wxcollect/site
rm -rf /opt/wxcollect/backend/src.new
cp -a "$STAGE/backend/src" /opt/wxcollect/backend/src.new
chmod -R a+rX /opt/wxcollect/backend/src.new
rm -rf /opt/wxcollect/backend/src.old
if [[ -d /opt/wxcollect/backend/src ]]; then
    mv /opt/wxcollect/backend/src /opt/wxcollect/backend/src.old
fi
mv /opt/wxcollect/backend/src.new /opt/wxcollect/backend/src
rm -rf /opt/wxcollect/backend/src.old

for f in api.py main.py LICENSE pyproject.toml uv.lock audit.py bili_media.py mcp_server.py monid_reader.py social_topics.py public_collection.py public_discovery.py public_reader.py server.py wechat_media.py xhs_media.py youmind_client.py; do
    install -m 0644 "$STAGE/backend/$f" "/opt/wxcollect/backend/$f"
done
ln -sfn /var/lib/wxcollect/data /opt/wxcollect/backend/data

for f in audit.py identity.py provision.py site_server.py; do
    install -m 0644 "$STAGE/site/$f" "/opt/wxcollect/site/$f"
done
install -m 0755 "$STAGE/site/wxcollect_backup.py" /opt/wxcollect/site/wxcollect_backup.py
printf '%s\n' "$REVISION" > /opt/wxcollect/source-revision

# 2. Publish frontend release atomically
REL_DIR="/var/www/wxcollect/releases/$STAMP"
install -d -m 0755 "$REL_DIR"
cp -a "$STAGE/www/." "$REL_DIR/"
chmod -R a+rX "$REL_DIR"
# Keep approved weekly snapshots independent of frontend rollbacks.
install -d -m 0755 /var/www/wxcollect/weekly-data
ln -s /var/www/wxcollect/weekly-data "$REL_DIR/weekly-data"
ln -sfn "$REL_DIR" /var/www/wxcollect/current.new
mv -Tf /var/www/wxcollect/current.new /var/www/wxcollect/current
ls -1dt /var/www/wxcollect/releases/* 2>/dev/null | tail -n +5 | xargs -r rm -rf

# 3. Install systemd units & nginx snippets
for u in wxcollect.service wxcollect-identity.service wxcollect-member@.service wxcollect-member@.socket wxcollect-members.slice wxcollect-provision.service wxcollect-provision.path wxcollect-provision.timer wxcollect-backup.service wxcollect-backup.timer wxcollect-backup-verify.service wxcollect-backup-verify.timer; do
    install -m 0644 "$STAGE/systemd/$u" "/etc/systemd/system/$u"
done

install -m 0644 "$STAGE/nginx/wxcollect-app.conf" /etc/wxcollect/wxcollect-app.conf
install -m 0644 "$STAGE/nginx/wxcollect-app.conf" /etc/nginx/snippets/wxcollect-app.conf
install -m 0644 "$STAGE/nginx/wxcollect-routing.conf" /etc/nginx/conf.d/wxcollect-routing.conf
install -m 0644 "$STAGE/nginx/wxcollect-worker-proxy.conf" /etc/nginx/snippets/wxcollect-worker-proxy.conf
install -m 0644 "$STAGE/nginx/wxcollect-tls-ready.conf" /etc/wxcollect/wxcollect-tls-ready.conf
if [[ -s /etc/letsencrypt/live/wxcollect.ocworld.online/fullchain.pem ]]; then
    install -m 0644 "$STAGE/nginx/wxcollect-tls-ready.conf" /etc/nginx/snippets/wxcollect-tls.conf
fi
install -m 0750 "$STAGE/nginx/activate-tls.sh" /etc/wxcollect/activate-tls.sh

nginx -t
systemctl daemon-reload
systemctl reload nginx
systemctl enable --now wxcollect-members.slice wxcollect-provision.path wxcollect-provision.timer wxcollect-backup.timer wxcollect-backup-verify.timer
systemctl start wxcollect-provision.service
systemctl restart wxcollect-identity.service wxcollect.service
for unit in $(systemctl list-units --type=service --state=running 'wxcollect-member@*.service' --no-legend | awk '{print $1}'); do
    systemctl restart "$unit"
done

rm -rf "$STAGE"
REMOTE_EOF

echo "[5/5] Running online backup & disposable restore drill..."
ssh "${SSH_OPTS[@]}" "$TARGET_HOST" "systemctl start wxcollect-backup.service && systemctl start wxcollect-backup-verify.service && cat /var/backups/wxcollect/backup-status.json"
