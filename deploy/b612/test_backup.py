import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from audit import Audit
import identity
import public_collection as pc
import wxcollect_backup as backup


class BackupAndRestoreDrillTests(unittest.TestCase):
    def test_online_backup_excludes_secrets_and_passes_restore_drill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            id_db = root / "identity" / "identity.sqlite3"
            admin_data = root / "admin" / "data"
            members_root = root / "members"
            audit_root = root / "audit"
            backup_dir = root / "backups"

            id_db.parent.mkdir(parents=True)
            with sqlite3.connect(id_db) as conn:
                conn.executescript("""
                    CREATE TABLE users (username TEXT PRIMARY KEY, role TEXT NOT NULL, enabled INTEGER NOT NULL, pw TEXT NOT NULL);
                    CREATE TABLE sessions (digest TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username), expires INTEGER NOT NULL);
                    CREATE TABLE limits (key TEXT PRIMARY KEY, started INTEGER NOT NULL, attempts INTEGER NOT NULL);
                """)
                conn.execute("INSERT INTO users VALUES ('pika', 'admin', 1, ?)", (identity.hash_password("adminpass123"),))
                conn.execute("INSERT INTO users VALUES ('alice', 'member', 1, ?)", (identity.hash_password("memberpass123"),))

            admin_data.mkdir(parents=True)
            (admin_data / "name2fakeid.json").write_text('{"叶小钗": "fake1"}', encoding="utf-8")
            (admin_data / "message_info.json").write_text('{"叶小钗": {"blogs": []}}', encoding="utf-8")
            # Secret files must never be copied into backup bundles.
            (admin_data / "id_info.json").write_text('{"token": "SECRET_TOKEN", "cookie": "SECRET_COOKIE"}', encoding="utf-8")
            (admin_data / "credentials.json").write_text('{"active": "x", "profiles": [{"cookie": "SECRET_COOKIE"}]}', encoding="utf-8")

            admin_pub = pc.Collection(admin_data, "pika")
            admin_pub.setup()
            with admin_pub.db() as db:
                db.execute("INSERT INTO articles(account,id,title,url,author,word_count,content,publisher,original_body_source) VALUES (?,?,?,?,?,?,?,?,?)",
                           ("叶小钗", "art1", "测试文章", "https://mp.weixin.qq.com/s/Example1", "叶小钗", 120, "正文内容", "叶小钗", "monid_wechat"))

            (audit_root / "pika").mkdir(parents=True)
            pika_audit = Audit(admin_data, "pika")
            pika_audit.path = audit_root / "pika" / "monitor.sqlite3"
            pika_audit.initialize()

            alice_data = members_root / "alice" / "home" / "data"
            alice_data.mkdir(parents=True)
            (alice_data / "name2fakeid.json").write_text('{"测试号": "fake2"}', encoding="utf-8")
            (alice_data / "id_info.json").write_text('{"token": "ALICE_SECRET", "cookie": "ALICE_COOKIE"}', encoding="utf-8")
            (audit_root / "alice").mkdir(parents=True)
            alice_audit = Audit(alice_data, "alice")
            alice_audit.path = audit_root / "alice" / "monitor.sqlite3"
            alice_audit.initialize()

            status = backup.run_backup(
                backup_dir=backup_dir,
                identity_db=id_db,
                admin_data=admin_data,
                members_root=members_root,
                audit_root=audit_root,
                keep=2,
            )
            self.assertEqual(status["bundle_count"], 1)
            self.assertEqual(status["accounts"], ["alice", "pika"])

            bundle_dir = backup_dir / status["latest_bundle"]
            all_backed_up = [str(p.relative_to(bundle_dir)) for p in bundle_dir.rglob("*") if p.is_file()]
            self.assertNotIn("accounts/pika/data/id_info.json", all_backed_up)
            self.assertNotIn("accounts/pika/data/credentials.json", all_backed_up)
            self.assertNotIn("accounts/alice/data/id_info.json", all_backed_up)
            for p in bundle_dir.rglob("*"):
                if p.is_file():
                    self.assertNotIn("SECRET_COOKIE", p.read_bytes().decode("utf-8", errors="ignore"))

            verified = backup.verify_latest(backup_dir=backup_dir)
            self.assertTrue(verified["last_verify_ok"])
            self.assertEqual(verified["verified_sqlite"]["identity.sqlite3"]["users"], 2)
            self.assertEqual(verified["verified_sqlite"]["accounts/pika/public_collection.sqlite3"]["articles"], 1)

            # Retention pruning keeps only `keep` bundles.
            backup.run_backup(backup_dir=backup_dir, identity_db=id_db, admin_data=admin_data,
                              members_root=members_root, audit_root=audit_root, keep=2)
            third = backup.run_backup(backup_dir=backup_dir, identity_db=id_db, admin_data=admin_data,
                                      members_root=members_root, audit_root=audit_root, keep=2)
            self.assertEqual(third["bundle_count"], 2)
            self.assertEqual(len(third["pruned_bundles"]), 1)


if __name__ == "__main__":
    unittest.main()
