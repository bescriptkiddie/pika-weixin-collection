"""Minimal SSH stdin installer. This file is sent to the server, never the private library."""
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile


def atomic(folder, name, obj):
    # No temp or backup files in the web root, even during updates.
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=folder.parent, delete=False) as fp:
        try:
            json.dump(obj, fp, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            fp.flush()
            os.fchmod(fp.fileno(), 0o644)
            os.fsync(fp.fileno())
            os.replace(fp.name, folder / name)
        finally:
            Path(fp.name).unlink(missing_ok=True)


def install(root, issue):
    date = dt.date.fromisoformat(issue["date"])
    if (date.isoformat() != issue["date"] or
            (date-dt.timedelta(days=6)).isoformat() != issue["start"] or
            not 1 <= len(issue["notes"]) <= 20):
        raise ValueError("Invalid issue")
    if set(issue) != {"date", "start", "updatedAt", "analysis", "notes"}:
        raise ValueError("Unexpected payload")
    folder = root / "weekly-data"
    folder.mkdir(exist_ok=True, mode=0o755)
    with (root / ".weekly.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        index = folder / "index.json"
        rows = json.loads(index.read_text())["issues"] if index.exists() else []
        filename = date.isoformat() + ".json"
        dest = folder / filename
        new = {"date": issue["date"], "start": issue["start"], "count": len(issue["notes"])}
        by_date = {r["date"]:r for r in rows}
        if dest.exists():
            prev = json.loads(dest.read_text())
            if prev != issue and prev["updatedAt"] >= issue["updatedAt"]:
                raise ValueError("Would overwrite newer issue")
        by_date[new["date"]] = new
        updated = [by_date[k] for k in sorted(by_date, reverse=True)]
        if not dest.exists() or prev != issue:
            atomic(folder, filename, issue)
        if rows != updated:
            atomic(folder, "index.json", {"issues": updated})


if __name__ == "__main__":
    os.umask(0o022)
    install(Path("/var/www/wxcollect"), json.load(sys.stdin))
    print("OK")
