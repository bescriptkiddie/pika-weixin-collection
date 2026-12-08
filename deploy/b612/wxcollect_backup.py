#!/usr/bin/env python3
"""Consistent private backups and disposable restore drills for wxcollect.

Follows B612's private backup pattern:
- Online SQLite snapshots via sqlite3.Connection.backup()
- Safe O_NOFOLLOW reads of member directories (never trusting symlinks)
- Live WeChat session cookies (id_info.json / credentials.json) are excluded
- Disposable verification restores into an isolated temp dir and runs PRAGMA checks
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
from uuid import uuid4

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
BUNDLE_RE = re.compile(r"^bundle-\d{8}T\d{12}Z-[a-f0-9]{8}$")
JSON_ALLOWLIST = (
    "name2fakeid.json",
    "message_info.json",
    "message_detail_text.json",
    "crawl_policy.json",
    "crawl_schedule.json",
    "public_collection_schedule.json",
    "external_sources.json",
)
MAX_JSON_BYTES = 128 * 1024 * 1024
PUBLIC_ROOTS = (Path("/var/www"),)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def stamp_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_private_dir(path: Path) -> Path:
    resolved = path.absolute()
    if ".." in resolved.parts:
        raise RuntimeError(f"Unsafe backup path: {path}")
    for part in (resolved, *resolved.parents):
        if part.exists() and part.is_symlink():
            raise RuntimeError(f"Symlink not allowed in backup path: {part}")
    if any(resolved == root or root in resolved.parents for root in PUBLIC_ROOTS):
        raise RuntimeError(f"Refusing to place backups under public web root: {resolved}")
    resolved.mkdir(parents=True, mode=0o700, exist_ok=True)
    resolved.chmod(0o700)
    return resolved


@contextmanager
def backup_lock(backup_dir: Path, *, shared: bool = False):
    ensure_private_dir(backup_dir)
    lock_path = backup_dir / ".backup.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def atomic_write_json(path: Path, payload: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def snapshot_sqlite(src: Path, dst: Path) -> dict | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(src, flags)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(f"SQLite source is not a regular file: {src}")
    finally:
        os.close(fd)

    dst.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    uri = src.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=15) as src_conn:
        with sqlite3.connect(dst, timeout=15) as dst_conn:
            src_conn.backup(dst_conn)
    dst.chmod(0o600)
    return {
        "kind": "sqlite",
        "size": dst.stat().st_size,
        "sha256": sha256_file(dst),
    }


def snapshot_json_from_dir(data_dir: Path, filename: str, dst: Path) -> dict | None:
    if not data_dir.exists():
        return None
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        dir_fd = os.open(data_dir, dir_flags)
    except OSError:
        return None
    try:
        try:
            file_fd = os.open(filename, file_flags, dir_fd=dir_fd)
        except FileNotFoundError:
            return None
        with os.fdopen(file_fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JSON_BYTES:
                raise RuntimeError(f"Invalid or oversized JSON file: {data_dir / filename}")
            raw = handle.read(MAX_JSON_BYTES + 1)
            if len(raw) > MAX_JSON_BYTES:
                raise RuntimeError(f"Oversized JSON file: {data_dir / filename}")
    finally:
        os.close(dir_fd)

    # Validate JSON syntax before storing in snapshot.
    json.loads(raw.decode("utf-8"))
    dst.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    dst.write_bytes(raw)
    dst.chmod(0o600)
    return {
        "kind": "json",
        "size": len(raw),
        "sha256": sha256_file(dst),
    }


def discover_accounts(identity_db: Path, members_root: Path, audit_root: Path) -> list[str]:
    accounts = {"pika"}
    if identity_db.is_file() and not identity_db.is_symlink():
        uri = identity_db.resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=10) as conn:
            for (username,) in conn.execute("SELECT username FROM users"):
                if isinstance(username, str) and NAME_RE.fullmatch(username):
                    accounts.add(username)
    for root in (members_root, audit_root):
        if root.is_dir() and not root.is_symlink():
            for child in root.iterdir():
                if child.is_dir() and not child.is_symlink() and NAME_RE.fullmatch(child.name):
                    accounts.add(child.name)
    return sorted(accounts)


def verify_sqlite_file(path: Path, expected_tables: set[str], expected_owner: str | None = None) -> dict:
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True, timeout=10) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchall()
        if integrity != [("ok",)]:
            raise RuntimeError(f"SQLite integrity check failed for {path}: {integrity}")
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"SQLite foreign key check failed for {path}: {fk_errors}")
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        }
        missing = expected_tables - tables
        if missing:
            raise RuntimeError(f"Missing tables {sorted(missing)} in {path}")
        if expected_owner is not None:
            owner_row = conn.execute("SELECT username FROM owner").fetchone()
            if not owner_row or owner_row[0] != expected_owner:
                raise RuntimeError(f"Owner mismatch in {path}: expected {expected_owner}, got {owner_row}")
        counts = {tbl: conn.execute(f'SELECT count(*) FROM "{tbl}"').fetchone()[0] for tbl in sorted(tables)}
    return counts


def run_backup(
    *,
    backup_dir: Path,
    identity_db: Path,
    admin_data: Path,
    members_root: Path,
    audit_root: Path,
    keep: int = 14,
) -> dict:
    if keep < 1:
        raise ValueError("keep must be >= 1")
    with backup_lock(backup_dir, shared=False):
        bundle_name = f"bundle-{stamp_compact()}-{uuid4().hex[:8]}"
        staging = backup_dir / f".staging-{bundle_name}"
        final_dir = backup_dir / bundle_name
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(mode=0o700)
        files: dict[str, dict] = {}
        try:
            if not identity_db.is_file():
                raise RuntimeError(f"Identity database missing: {identity_db}")
            rec = snapshot_sqlite(identity_db, staging / "identity.sqlite3")
            assert rec is not None
            files["identity.sqlite3"] = rec

            accounts = discover_accounts(identity_db, members_root, audit_root)
            for account in accounts:
                data_dir = admin_data if account == "pika" else (members_root / account / "home" / "data")
                audit_db = audit_root / account / "monitor.sqlite3"
                pub_db = data_dir / "public_collection.sqlite3"

                if audit_db.exists():
                    rel = f"accounts/{account}/monitor.sqlite3"
                    meta = snapshot_sqlite(audit_db, staging / rel)
                    if meta:
                        meta["owner"] = account
                        meta["role"] = "audit"
                        files[rel] = meta

                if pub_db.exists():
                    rel = f"accounts/{account}/public_collection.sqlite3"
                    meta = snapshot_sqlite(pub_db, staging / rel)
                    if meta:
                        meta["owner"] = account
                        meta["role"] = "public_collection"
                        files[rel] = meta

                for fname in JSON_ALLOWLIST:
                    rel = f"accounts/{account}/data/{fname}"
                    meta = snapshot_json_from_dir(data_dir, fname, staging / rel)
                    if meta:
                        meta["owner"] = account
                        files[rel] = meta

            manifest = {
                "schema_version": 1,
                "bundle": bundle_name,
                "created_at": utc_now(),
                "accounts": accounts,
                "files": files,
            }
            atomic_write_json(staging / "manifest.json", manifest)
            os.replace(staging, final_dir)

            bundles = sorted(
                (p for p in backup_dir.iterdir() if p.is_dir() and BUNDLE_RE.fullmatch(p.name)),
                key=lambda p: p.name,
            )
            pruned = []
            while len(bundles) > keep:
                old = bundles.pop(0)
                shutil.rmtree(old)
                pruned.append(old.name)

            status_path = backup_dir / "backup-status.json"
            prev = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
            status = {
                "last_backup_at": manifest["created_at"],
                "latest_bundle": bundle_name,
                "bundle_count": len(bundles),
                "file_count": len(files),
                "accounts": accounts,
                "pruned_bundles": pruned,
                "last_verify_at": prev.get("last_verify_at"),
                "last_verify_ok": prev.get("last_verify_ok"),
            }
            atomic_write_json(status_path, status)
            return status
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)


def verify_latest(*, backup_dir: Path) -> dict:
    with backup_lock(backup_dir, shared=False):
        bundles = sorted(
            (p for p in backup_dir.iterdir() if p.is_dir() and BUNDLE_RE.fullmatch(p.name)),
            key=lambda p: p.name,
        )
        if not bundles:
            raise RuntimeError("No wxcollect backup bundles found")
        latest = bundles[-1]
        manifest_path = latest / "manifest.json"
        if not manifest_path.is_file():
            raise RuntimeError(f"Manifest missing in {latest}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = manifest.get("files")
        if not isinstance(files, dict) or "identity.sqlite3" not in files:
            raise RuntimeError(f"Invalid manifest in {latest}")

        checked_tables: dict[str, dict] = {}
        with tempfile.TemporaryDirectory(prefix="wxcollect-restore-drill-") as tmp:
            drill_root = Path(tmp) / "bundle"
            shutil.copytree(latest, drill_root, symlinks=False)
            for rel, meta in files.items():
                restored = drill_root / rel
                if not restored.is_file() or restored.is_symlink():
                    raise RuntimeError(f"Restored file missing: {rel}")
                actual_size = restored.stat().st_size
                actual_hash = sha256_file(restored)
                if actual_size != meta["size"] or actual_hash != meta["sha256"]:
                    raise RuntimeError(f"Checksum/size mismatch for {rel}")
                if meta["kind"] == "sqlite":
                    if rel == "identity.sqlite3":
                        checked_tables[rel] = verify_sqlite_file(restored, {"users", "sessions", "limits"})
                    elif meta.get("role") == "audit":
                        checked_tables[rel] = verify_sqlite_file(
                            restored, {"owner", "subscriptions", "activity"}, expected_owner=meta["owner"]
                        )
                    elif meta.get("role") == "public_collection":
                        checked_tables[rel] = verify_sqlite_file(
                            restored, {"owner", "runs", "results", "articles"}, expected_owner=meta["owner"]
                        )
                elif meta["kind"] == "json":
                    json.loads(restored.read_text(encoding="utf-8"))

        verified_at = utc_now()
        status_path = backup_dir / "backup-status.json"
        status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
        status.update(
            latest_bundle=latest.name,
            last_verify_at=verified_at,
            last_verify_ok=True,
            verified_file_count=len(files),
            verified_sqlite=checked_tables,
        )
        atomic_write_json(status_path, status)
        return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="wxcollect private backup and restore drill")
    parser.add_argument("action", choices=("backup", "verify-latest"))
    parser.add_argument("--backup-dir", type=Path, default=Path("/var/backups/wxcollect"))
    parser.add_argument("--identity-db", type=Path, default=Path("/var/lib/wxcollect-identity/identity.sqlite3"))
    parser.add_argument("--admin-data", type=Path, default=Path("/var/lib/wxcollect/data"))
    parser.add_argument("--members-root", type=Path, default=Path("/var/lib/wxcollect-members"))
    parser.add_argument("--audit-root", type=Path, default=Path("/var/lib/wxcollect-audit"))
    parser.add_argument("--keep", type=int, default=14)
    args = parser.parse_args(argv)

    if args.action == "backup":
        result = run_backup(
            backup_dir=args.backup_dir,
            identity_db=args.identity_db,
            admin_data=args.admin_data,
            members_root=args.members_root,
            audit_root=args.audit_root,
            keep=args.keep,
        )
    else:
        result = verify_latest(backup_dir=args.backup_dir)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
