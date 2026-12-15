"""Offline only. python3 -B -m unittest discover -s deploy/b612/weekly"""
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import collect as c
else:
    import collect as c

NOW = dt.datetime(2026,12,21,12,tzinfo=c.TZ)
DAY = NOW.date()


def sample(i=1,**fields):
    return dict(dict(note_id='%024x'%i, user_id='private-author', nickname='创作者',
                     title='内容案例%d'%i, note_type='normal', content='实测 https://example.invalid/?xsec_token=private',
                     like_count=1500, collect_count=200, comment_count=30, read_count=12000,
                     author_followers=2300, source_provider='test',source_mode='hot',
                     publish_time='2026-12-15 00:00:00',fetched_at='2026-12-21T01:00:00Z'),**fields)


def cached(i=1,**fields):
    return c.candidate(sample(i,**fields),NOW,dict(ids=set(),titles=set()),'AI工具')


class TargetTest(unittest.TestCase):
    def setUp(self):
        c.weekly_target.cache_clear()
        self.addCleanup(c.weekly_target.cache_clear)

    @patch.object(c.subprocess, 'run')
    def test_missing_or_invalid_config_never_calls_lark(self, run):
        for config in ({}, {'book': 'sample', 'sheet': ''}, {'book': None, 'sheet': 'sheet'}):
            with patch.object(c, 'load', return_value=config), self.assertRaises(c.Stop):
                c.workbook()
        with patch.object(c, 'load', side_effect=FileNotFoundError), self.assertRaises(c.Stop):
            c.workbook()
        run.assert_not_called()

    @patch.object(c, 'load', return_value={'book': 'sampleBook', 'sheet': 'sampleSheet'})
    @patch.object(c.subprocess, 'run')
    def test_target_is_fixed_for_one_run(self, run, load):
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps({'ok': True, 'data': {}})
        c.lark('workbook-info', sheet=False)
        c.lark('cells-get', range='A1:A1')
        load.assert_called_once_with(c.TARGET)
        first, second = (call.args[0] for call in run.call_args_list)
        self.assertNotIn('--sheet-id', first)
        self.assertEqual(second[second.index('--spreadsheet-token')+1], 'sampleBook')
        self.assertEqual(second[second.index('--sheet-id')+1], 'sampleSheet')


class CollectTest(unittest.TestCase):
    def test_window_and_sanitizing(self):
        x=cached()
        self.assertTrue(x)
        self.assertFalse('private' in json.dumps(x))
        self.assertNotIn('?',x['url'])
        self.assertIsNone(cached(publish_time='2026-12-14 23:59:59'))
        self.assertIsNone(cached(publish_time='2026-12-21 12:00:01'))
        self.assertIsNone(cached(like_count=999))
        self.assertIsNone(cached(read_count=0))
        self.assertIsNone(cached(author_followers=0))
        self.assertEqual(c.monday(dt.date(2027,1,3)),dt.date(2026,12,28))

    @patch.object(c,'now',return_value=NOW)
    @patch.object(c,'owner_client')
    @patch.object(c,'snapshot')
    def test_resume_and_full(self,snapshot,client,_):
        snapshot.return_value=dict(width=21,rows={2:{k:{'value':v} for k,v in zip('STU',['阅读量','藏阅比','粉丝数'])}},
                                   ids={sample(3)['note_id']},titles=set(),remaining=20)
        def tool(name,args):
            return dict(ok=True,cost_cents=2,keywords=args['keywords'],
                        items=[sample(1),sample(2,title=sample(1)['title']),sample(3)])
        client.return_value.side_effect=tool
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'pool.json'
            self.assertEqual(c.collect(path,True)['status'],'preview')
            self.assertFalse(path.exists())
            client.assert_not_called()
            out=c.collect(path)
            self.assertEqual(out['status'],'ready')
            self.assertEqual(out['queries'],list(c.KEYWORDS))
            self.assertEqual(len(out['candidates']),1)
            self.assertEqual(out['candidates'][0]['keywords'],list(c.KEYWORDS))
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            self.assertEqual(c.collect(path)['cost_cents'],34)
            self.assertEqual(client.return_value.call_count,17)
            snapshot.return_value['remaining']=0
            self.assertEqual(c.collect(path)['status'],'full')
            client.assert_called_once()

    def test_unknown_cost_held_and_capped(self):
        pool={'requests':0,'cost_cents':0}
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'pool.json'
            def fail(*args):
                raise TimeoutError()
            with self.assertRaises(TimeoutError):
                c.charged(path,pool,fail,'get_xhs_note_detail',{})
            self.assertEqual(c.load(path)['cost_cents'],3)
            pool['cost_cents']=57
            with self.assertRaises(c.Stop):
                c.charged(path,pool,fail,'discover_xhs_hot_notes',{})
            self.assertEqual(pool['requests'],1)

    @patch.object(c,'load')
    @patch.object(c.urllib.request,'build_opener')
    def test_member_must_stop(self,opener,load):
        load.return_value={'mcpServers':{'wxcollect':{'url':c.MCP_URL,
                        'headers':{'Authorization':'Bearer wxc_'+'a'*40}}}}
        obj=dict(workspace_status=dict(owner='student',sponsored_quota={},deep_collection_configured=True))
        opener.return_value.open.return_value.__enter__.return_value.read.return_value=json.dumps(
            {'result':{'content':[{'text':json.dumps(obj)}]}}).encode()
        with self.assertRaises(c.Stop):
            c.owner_client()
        self.assertEqual(opener.return_value.open.call_count,1)
