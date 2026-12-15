"""No credentials or network. Test the publishing boundary and an archive rollover."""
import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __package__:
    from . import report as r
    from .install_issue import install
else:
    import report as r
    from install_issue import install

DAY = dt.date(2026, 12, 14)
ID = "b"*24


def row(**overrides):
    data = dict(B=46370, C=46364, D="AI工具", E="学习", F="测试练习", G="视频", I="公开昵称",
                J="1,500", K="400", L="80", S="8,000", T=0.05, U="15,002", P="私人钩子",
                O="https://www.xiaohongshu.com/explore/"+ID+"?xsec_token=private", R="内部备注")
    return {k:dict(value=v) for k,v in {**data,**overrides}.items()}


def source(**overrides):
    return {"rows": {2:{k:dict(value=v) for k,v in r.COLUMNS.items()},
                     3:row(**overrides), 4:row(O="https://www.xiaohongshu.com/explore/"+"a"*24,
                                                F="未入选的记录")}}


def analysis(facts):
    return dict(sourceHash=r.digest(facts), angles={"N001":"先试一个小任务"},
                analysis=dict(headline="本周练习", summary="一次演示",
                              insights=[dict(title="收藏",body="看数字",ids=["N001"])],
                              picks=[dict(id="N001", reason="有证据",hook="你会怎么做？",action="拍摄")]))

class Reporting(unittest.TestCase):
    def setUp(self):
        self.facts = r.extract(DAY,source(),[ID])
        self.draft = analysis(self.facts)
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)

    def test_only_verified_public_columns(self):
        self.assertEqual(len(self.facts["notes"]), 1)
        self.assertEqual(self.facts["notes"][0]["followers"], 15002)
        self.assertEqual(self.facts["notes"][0]["published"], "2026-12-08")
        for marker in ["private","xsec_", "未入选","私人","内部"]:
            self.assertNotIn(marker, str(self.facts))
        for wrong in [dict(C=46363),dict(J="999"),dict(T=0.4),dict(F="https://example.org"),dict(Q="暂不采用")]:
            with self.assertRaises(r.Stop):
                r.extract(DAY,source(**wrong),[ID])

    def test_reject_stale_analysis_unknown_fields_and_invalid_references(self):
        for draft in [{**self.draft, "sourceHash":"outdated"}, {**self.draft, "raw":"memo"},
                      {**self.draft,"angles":{"N001":"foo@example.com"}}]:
            with self.assertRaises(r.Stop):
                r.generate(self.facts,draft)
        self.draft["analysis"]["insights"][0]["ids"]=["N003"]
        with self.assertRaises(r.Stop):
            r.generate(self.facts,self.draft)

    def test_publish_compares_fresh_sheet(self):
        folder = self.root / DAY.isoformat()
        r.save(folder/"facts.json", self.facts)
        r.save(folder/"analysis.json", self.draft)
        receipt = dict(status="pending",date=DAY.isoformat(),items=[dict(note_id=ID)])
        r.save(folder/"pool.receipt.json",receipt)
        with self.assertRaises(r.Stop):
            r.verified_batch(folder)
        r.save(folder/"pool.receipt.json",{**receipt, "status":"verified"})
        with patch.object(r,"snapshot",return_value=source(J=2200)), patch.object(r,"remote") as remote:
            with self.assertRaises(r.Stop):
                r.run("publish",folder)
            remote.assert_not_called()
        with patch.object(r,"snapshot",return_value=source()), \
             patch.object(r,"remote",side_effect=lambda obj:install(self.root,obj)), \
             patch.object(r,"fetch_public",side_effect=lambda name:r.load(self.root/"weekly-data"/(name+".json"))):
            r.run("publish",folder)
            r.run("verify",folder)

    def test_archives_and_idempotence(self):
        bundle = r.generate(self.facts,self.draft)
        install(self.root,bundle)
        folder = self.root/"weekly-data"
        ts = (folder/"index.json").stat().st_mtime_ns
        install(self.root,bundle)
        self.assertEqual(ts,(folder/"index.json").stat().st_mtime_ns)
        install(self.root,{**bundle,"date":"2026-12-21","start":"2026-12-15"})
        self.assertEqual([x["date"] for x in r.load(folder/"index.json")["issues"]],
                         ["2026-12-21","2026-12-14"])
        with self.assertRaises(ValueError):
            install(self.root,{**bundle,"updatedAt":"2020-01-01"})
        self.assertEqual(bundle,r.load(folder/"2026-12-14.json"))
