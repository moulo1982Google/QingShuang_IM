# QingShuang_IM Docker Deployment

Two options are provided:

## 1. Isolated Container Behind Existing Host Nginx + Let's Encrypt (Recommended for shared hosts)

Uses `docker-compose.yml`. Does **not** touch host ports 80/443, Certbot timers, or other websites.

Hardening enabled:
- Non-root user (`10001:10001`)
- Read-only root filesystem (`read_only: true`, `/tmp` as `noexec,nosuid,nodev` tmpfs)
- `cap_drop: [ALL]`, `no-new-privileges:true`, `mem_limit: 256m`, `pids_limit: 128`
- Port published **only** to `127.0.0.1:18765`
- `/data/qingshuang-im` mounted read-write; `/etc/qingshuang-im/tokens.json` mounted read-only
- `/etc/qingshuang-im/relay.env` stays `0600 root:root` (passed via `env_file`, never mounted inside)

### Migration from `systemd`
```bash
# 1. Backup SQLite DB cleanly
mkdir -p /data/qingshuang-im/backups
python3 -c "import sqlite3; s=sqlite3.connect('/data/qingshuang-im/data/relay.db'); d=sqlite3.connect('/data/qingshuang-im/backups/relay.db.pre-docker'); s.backup(d); d.close(); s.close()"

# 2. Switch ownership for container UID 10001
chown -R 10001:10001 /data/qingshuang-im
chgrp 10001 /etc/qingshuang-im/tokens.json && chmod 640 /etc/qingshuang-im/tokens.json

# 3. Stop systemd unit (keep unit file intact for instant rollback)
systemctl stop qingshuang-im.service && systemctl disable qingshuang-im.service

# 4. Build & start container
cd /opt/qingshuang-im/deploy/docker
docker compose up -d --build
```

### One-Command Rollback to `systemd`
```bash
cd /opt/qingshuang-im/deploy/docker && docker compose down
# If your original systemd unit ran as a user other than root/10001, chown /data/qingshuang-im back first.
systemctl enable --now qingshuang-im.service
```

## 2. Optional Portable Full Stack (`docker-compose.full.yml`)

For a fresh blank server with no host Nginx: bundles `relay` + `nginx` + `certbot`. Copy `relay.env` and `tokens.json` into `deploy/docker/`, edit `YOUR_DOMAIN_OR_IP` in `nginx-full.conf.template`, obtain the initial Let's Encrypt cert (supports `shortlived` bare-IP profile too), then run `docker compose -f docker-compose.full.yml up -d --build`.
