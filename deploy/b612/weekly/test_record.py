import copy
import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

if __package__:
    from . import record as r
    from .test_collect import DAY,NOW,cached,sample
else:
    import record as r
    from test_collect import DAY,NOW,cached,sample

c=r.c


def fake_row(i):
    row={k:{} for k in c.COLUMNS}
    if i<=42:
        for k,f in r.formulas(i).items():
            row[k]=dict(formula=f,value='')
        for k,items in zip('DGQ',[list(c.SECTIONS),['图文','视频'],['待拆解','已拆解']]):
            row[k]['data_validation']=dict(items=items)
        for cell in row.values():
            cell['cell_styles']={'font_size':10,'font_family':'字体'}
            cell['border_styles']={'left':{'style':'solid'}}
    if i==2:
        for k,val in zip('BCFOSTU',['收录日期','发布时间','笔记标题','笔记链接','阅读量','藏阅比','粉丝数']):
            row[k]={'value':val}
    if 3<=i<=41:
        row['B']={'value':'2026-12-14'}
        row['F']={'value':'历史%d'%i}
        row['A']={'value':i-2}
    return row


class Book:
    def __init__(self):
        self.rows={n:fake_row(n) for n in range(2,45)}
        self.revision=1
        self.writes=[]
        self.timeout=False

    def info(self):
        return self.revision,max(self.rows),21

    def get(self,start,end,revision,*args,**kwargs):
        assert self.revision==revision
        return copy.deepcopy({i:self.rows[i] for i in range(start,end+1)})

    def call(self,cmd,**kw):
        if cmd=='sheet-info':
            return dict(revision=self.revision,merged_cells=[],row_heights=[dict(rows='3:42',height=50)])
        self.writes.append(cmd)
        self.revision+=1
        if cmd=='dim-insert':
            start=max(self.rows)
            assert kw['position']==start
            self.rows.update({n:fake_row(n) for n in range(start+1,start+1+kw['count'])})
        elif cmd=='rows-resize':
            assert kw['size']==50
        elif cmd=='cells-set':
            self.apply(kw['cells'])
            if self.timeout:
                raise TimeoutError()
        else:
            raise AssertionError(cmd)

    def apply(self,payload):
        for n,patches in enumerate(payload,42):
            row=self.rows[n]
            for k,p in zip(c.COLUMNS,patches):
                row[k].update(p)
            for col in 'JKLSU':
                row[col]['value']=format(row[col]['value'],',')
            for k,v in dict(A=n-2,B=DAY.isoformat(),C='2026-12-15',N='A级爆款',
                            M=200/1500,T=200/12000).items():
                row[k]['value']=v


class RecordTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'pool.json'
        self.selection=Path(temp.name)/'selection.json'
        self.book=Book()
        self.client=Mock()
        def detail(name,args):
            return dict(ok=True,cost_cents=.5556,note=sample(int(args['note_id'],16),has_full_text=True))
        self.client.side_effect=detail
        for key,obj in [('workbook',self.book.info),('get_cells',self.book.get),('lark',self.book.call),
                        ('owner_client',lambda:self.client),('now',lambda:NOW)]:
            p=patch.object(c,key,obj)
            p.start()
            self.addCleanup(p.stop)
        self.samples=[cached(i) for i in range(1,4)]
        self.items=[dict(note_id=x['note_id'],section='AI工具',keyword='AI工具',hook='如何操作？',
                         idea='拆分流程并展示。') for x in self.samples]
        c.save(self.path,dict(status='ready',week_start=DAY.isoformat(),candidates=self.samples,
                              requests=17,cost_cents=34,verified={}))
        c.save(self.selection,dict(items=self.items))

    def test_append_across_template_boundary_after_timeout(self):
        previous=copy.deepcopy(self.book.rows[41])
        result=r.record(self.path,self.selection,dry=True)
        self.assertEqual(result['rows'],[42,43,44])
        self.client.assert_not_called()
        self.assertEqual(self.book.writes,[])
        self.book.timeout=True
        with self.assertRaises(TimeoutError):
            r.record(self.path,self.selection)
        self.assertEqual(r.record(self.path,self.selection)['status'],'verified')
        self.assertEqual(self.book.writes,['dim-insert','rows-resize','cells-set'])
        self.assertEqual(self.client.call_count,3)
        self.assertEqual(self.book.rows[41],previous)
        self.assertEqual(self.book.rows[44]['T']['formula'],r.formulas(44)['T'])
        self.assertEqual(self.book.rows[44]['D']['data_validation'],previous['D']['data_validation'])
        self.assertNotIn('?',self.book.rows[44]['O']['formula'])

    def test_mismatch_never_writes(self):
        self.client.side_effect=lambda *_:dict(note=sample(1,has_full_text=True,publish_time='2026-12-14 23:59:59'),
                                                cost_cents=1,ok=True)
        with self.assertRaises(c.Stop):
            r.record(self.path,self.selection)
        self.assertEqual(self.book.writes,[])
        self.assertEqual(self.client.call_count,1)

    def test_duplicate_and_bad_text_blocked_before_details(self):
        self.book.rows[39]['F']['value']=self.samples[0]['title']
        with self.assertRaises(c.Stop):
            r.record(self.path,self.selection)
        self.book.rows[39]['F']['value']='无关'
        for items in ([], [self.items[0]]*2,[dict(self.items[0],idea='=NOW()')]):
            c.save(self.selection,dict(items=items))
            with self.assertRaises(c.Stop):
                r.record(self.path,self.selection)
        self.client.assert_not_called()
        self.assertEqual(self.book.writes,[])

    def test_revision_conflict(self):
        def change(name,args):
            self.book.revision+=1
            return dict(note=sample(int(args['note_id'],16),has_full_text=True),ok=True,cost_cents=.5)
        self.client.side_effect=change
        with self.assertRaises(c.Stop):
            r.record(self.path,self.selection)
        self.assertEqual(self.book.writes,[])
        self.assertEqual(r.record(self.path,self.selection)['status'],'verified')
        self.assertEqual(self.client.call_count,3)

    def test_feishu_formatted_count(self):
        self.assertEqual([r.count_value(x) for x in ('2,931','4,899','107','63,181','14,688',0,1.0)],
                         [2931,4899,107,63181,14688,0,1])
        for value in ('1,0','3,22','4.1','',None,True):
            with self.assertRaises(c.Stop):
                r.count_value(value)
