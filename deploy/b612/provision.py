"""Reconcile enabled members with isolated systemd socket-activated workers."""
import grp
import hashlib
import json
import os
import pwd
import re
import sqlite3
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

DB = Path("/var/lib/wxcollect-identity/identity.sqlite3")
MEMBERS = Path("/var/lib/wxcollect-members")
AUDIT = Path("/var/lib/wxcollect-audit")
UNITS = Path("/run/systemd/system")
QR_LOCKS = Path("/run/wxcollect-qr")
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
RESERVED = {"pika"}
EMPTY_DATA = {
    "id_info.json": {"token": "", "cookie": ""},
    "message_info.json": {},
    "name2fakeid.json": {},
}


def systemctl(*args, check=True):
    return subprocess.run(["/usr/bin/systemctl", *args], check=check)


def directory(path, uid, gid, mode):
    """Only use on entries whose parent is controlled by root."""
    path.mkdir(mode=mode, exist_ok=True)
    with directory_fd(path) as fd:
        info = os.fstat(fd)
        if (info.st_uid, info.st_gid) != (uid, gid):
            os.fchown(fd, uid, gid)
        if stat.S_IMODE(os.fstat(fd).st_mode) != mode:
            os.fchmod(fd, mode)


@contextmanager
def directory_fd(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        yield fd
    finally:
        os.close(fd)


def read_members():
    with sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True, timeout=10) as conn:
        rows = conn.execute("SELECT username, enabled FROM users WHERE role='member' ORDER BY username").fetchall()
    for name, enabled in rows:
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in RESERVED or enabled not in (0, 1):
            raise RuntimeError("Invalid member record; refusing to derive a system account")
    return rows


def system_user(name, home):
    account = "wxc" + hashlib.sha256(name.encode("ascii")).hexdigest()[:20]
    try:
        user = pwd.getpwnam(account)
    except KeyError:
        subprocess.run(["/usr/sbin/useradd", "--system", "--no-create-home", "--user-group",
                        "--home-dir", str(home), "--shell", "/usr/sbin/nologin", account], check=True)
        user = pwd.getpwnam(account)
    if (user.pw_dir != str(home) or user.pw_shell != "/usr/sbin/nologin"
            or user.pw_uid == 0 or user.pw_gid == 0 or grp.getgrgid(user.pw_gid).gr_name != account):
        raise RuntimeError("Existing service identity does not match the member")
    return user


def member_data(home):
    """Runs after dropping all root IDs and supplementary groups."""
    if os.geteuid() == 0:
        raise RuntimeError("Member data initialization must run unprivileged")
    os.umask(0o077)
    data = home / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    with directory_fd(data) as parent:
        try:
            os.mkdir("covers", 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        for filename, value in EMPTY_DATA.items():
            try:
                fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=parent)
            except FileExistsError:
                continue
            with os.fdopen(fd, "w") as f:
                json.dump(value, f)
                f.write("\n")
        for sched_name in ("crawl_schedule.json", "public_collection_schedule.json"):
            try:
                fd = os.open(sched_name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
            except FileNotFoundError:
                continue
            with os.fdopen(fd, "rb") as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                    continue
                try:
                    config = json.loads(f.read(65537))
                except (ValueError, UnicodeError):
                    continue
                if isinstance(config, dict) and config.get("enabled") is True:
                    return True
        return False


def ensure_member(name, audit_gid):
    home = MEMBERS / name / "home"
    user = system_user(name, home)
    directory(home.parent, 0, 0, 0o711)
    directory(home, user.pw_uid, user.pw_gid, 0o700)
    directory(AUDIT / name, user.pw_uid, audit_gid, 0o2750)
    # Never let a privileged process read/chown files under a member's writable home.
    child = subprocess.run(["/usr/bin/python3", "-I", __file__, "--member-data", str(home)],
                           user=user.pw_uid, group=user.pw_gid, extra_groups=[], cwd="/",
                           check=True, stdout=subprocess.PIPE, text=True)
    if child.stdout.strip() not in {"scheduled", "idle"}:
        raise RuntimeError("Unexpected member setup result")
    drop_dir = UNITS / f"wxcollect-member@{name}.service.d"
    directory(drop_dir, 0, 0, 0o755)
    path = drop_dir / "identity.conf"
    content = f"[Service]\nUser={user.pw_name}\nGroup={user.pw_name}\n"
    if path.is_file() and path.read_text() == content:
        return False, child.stdout.strip() == "scheduled"
    staging = drop_dir / ".identity.tmp"
    staging.write_text(content)
    staging.chmod(0o644)
    staging.replace(path)
    return True, child.stdout.strip() == "scheduled"


def active(unit):
    return systemctl("is-active", "--quiet", unit, check=False).returncode == 0


def ensure_qr_lock():
    directory(QR_LOCKS, 0, 0, 0o755)
    with directory_fd(QR_LOCKS) as parent:
        fd = os.open("slot-0.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError("QR lock entry is not a regular file")
            if (info.st_uid, info.st_gid) != (0, 0):
                os.fchown(fd, 0, 0)
            if stat.S_IMODE(info.st_mode) != 0o644:
                os.fchmod(fd, 0o644)
        finally:
            os.close(fd)


def reconcile():
    members = read_members()
    audit_gid = grp.getgrnam("wxidentity").gr_gid
    signal = DB.parent / "provision.signal"
    if not signal.exists():
        identity_user = pwd.getpwnam("wxidentity")
        subprocess.run(["/usr/bin/touch", str(signal)], check=True, user=identity_user.pw_uid,
                       group=identity_user.pw_gid, extra_groups=[])
    ensure_qr_lock()
    directory(MEMBERS, 0, 0, 0o711)
    directory(AUDIT, 0, audit_gid, 0o751)
    changed = False
    planned = []
    errors = []
    for name, enabled in members:
        prefix = "wxcollect-member@" + name
        try:
            if enabled:
                has_change, scheduled = ensure_member(name, audit_gid)
                changed |= has_change
                planned.append((prefix, scheduled))
            elif active(prefix + ".socket") or active(prefix + ".service"):
                systemctl("stop", prefix + ".socket", prefix + ".service")
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            errors.append(name)
            print(f"Member setup failed for {name}: {exc}", file=sys.stderr)
    if changed:
        systemctl("daemon-reload")
    for prefix, scheduled in planned:
        try:
            if not active(prefix + ".socket"):
                systemctl("start", prefix + ".socket")
            if scheduled and not active(prefix + ".service"):
                systemctl("start", prefix + ".service")
        except subprocess.CalledProcessError as exc:
            errors.append(prefix)
            print(f"Worker activation failed: {exc}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--member-data":
        print("scheduled" if member_data(Path(sys.argv[2])) else "idle")
    elif len(sys.argv) == 1 and os.geteuid() == 0:
        sys.exit(reconcile())
    else:
        sys.exit("Run the reconciliation service as root")
