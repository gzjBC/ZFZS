#!/bin/bash
# SQLite 在线备份（在云服务器宿主机执行，已加入 crontab）
# 通过容器内 Python backup API 保证 WAL 一致性，保留最近 14 天
set -euo pipefail

COMPOSE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TS=$(date +%Y%m%d-%H%M%S)

docker exec zfjb-app python -c "
import sqlite3
src = sqlite3.connect('/data/star_dream.db')
dst = sqlite3.connect('/backups/db-$TS.db')
src.backup(dst)
dst.close()
src.close()
print('backup snapshot created')
"

find "$COMPOSE_DIR/backups" -name 'db-*.db' -mtime +14 -delete
echo "backup done: db-$TS.db"
