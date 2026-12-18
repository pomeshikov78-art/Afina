#!/usr/bin/env python3
"""backup.py — согласованный бэкап данных совмещённой платформы (P2-04).

SQLite нельзя копировать «на горячую» обычным cp: WAL/journal могут дать
битую копию. Используем stdlib sqlite3 backup API; аудит-леджеры копируем
как есть (они append-only NDJSON). Скрипт не требует внешних пакетов.

    python3 unified/deploy/backup.py --data /data --out /backups
"""
import argparse
import datetime as dt
import os
import shutil
import sqlite3
import sys


def backup_sqlite(src: str, dst: str) -> None:
    if not os.path.exists(src):
        raise FileNotFoundError(src)
    with sqlite3.connect(src) as src_conn, sqlite3.connect(dst) as dst_conn:
        src_conn.backup(dst_conn)
        dst_conn.commit()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/data", help="каталог с afina.db и NDJSON")
    ap.add_argument("--out", default="/backups", help="каталог назначения")
    ap.add_argument("--keep", type=int, default=14, help="хранить последних копий")
    args = ap.parse_args()

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = os.path.join(args.out, f"afina-{stamp}")
    os.makedirs(dest, exist_ok=True)
    db = os.path.join(args.data, "afina.db")
    if os.path.exists(db):
        backup_sqlite(db, os.path.join(dest, "afina.db"))
    for name in ("unified_audit.ndjson", "audit.ndjson"):
        src = os.path.join(args.data, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(dest, name))
    # Ротация: только каталоги afina-YYYY…, не трогаем чужие файлы.
    backups = sorted(
        d for d in os.listdir(args.out)
        if d.startswith("afina-") and os.path.isdir(os.path.join(args.out, d)))
    for old in backups[:-max(1, args.keep)]:
        shutil.rmtree(os.path.join(args.out, old), ignore_errors=True)
    print(dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
