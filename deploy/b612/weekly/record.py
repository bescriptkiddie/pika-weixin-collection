#!/usr/bin/env python3
"""Append selected B612 notes. JSON selection format:
{"items":[{"note_id":"...","section":"AI工作流","keyword":"AI办公","hook":"原创开场","idea":"切入角度"}]}
Run with --pool /private/week/pool.json --selection /private/week/selection.json [--dry-run].
Use 1–remaining unique candidates. Fields keyword/hook/idea are single lines, max
48/180/240 characters. Section must match the D-column dropdown. --dry-run reads
Feishu only. On success pool.receipt.json has status=verified, date, rows, items,
requests and cost_cents. Retry with identical paths after a timeout. Never delete
a pending receipt. Full and duplicate checks precede all paid requests.
"""
import argparse
import datetime as dt
import math
import re
import time

if __package__:
    from . import collect as c
else:
    import collect as c

require = c.require
DETAIL = 'value,formula,style,comment,data_validation'
STYLE = {'background_color','font_color','font_line','font_size','font_style','font_weight',
         'horizontal_alignment','number_format','vertical_alignment','word_wrap'}


def formulas(i):
    return {
        'A':f'=IF($B{i}="","",COUNTA($B$3:$B{i}))',
        'M':f'=IF(OR(J{i}="",J{i}=0,K{i}=""),"",K{i}/J{i})',
        'N':f'=IF(J{i}="","",IF(J{i}>=5000,"S级爆款",IF(J{i}>=1000,"A级爆款",IF(J{i}>=500,"潜力","普通"))))',
        'T':f'=IF(OR(S{i}="",K{i}="",S{i}<=0),"",K{i}/S{i})',
    }


def safe_text(text,limit):
    require(isinstance(text,str) and 0<len(text.strip())<=limit and
            not text.strip().startswith(('=','+','-','@')) and not c.LINK.search(text)
            and not re.search(r'[\x00-\x1f\x7f]',text), '文本为空、过长或含外链及不安全内容')
    return text.strip()


def select(pool,selection,when):
    by_id = {x['note_id']:x for x in pool['candidates']}
    require(1 <= len(selection['items']) <= 20, '请选择 1 至 20 篇，空结果不写表')
    picked = []
    ids,titles = set(),set()
    for choice in selection['items']:
        nid = choice['note_id']
        require(c.ID.fullmatch(nid) and nid in by_id and nid not in ids, '存在重复或池外笔记')
        x = by_id[nid]
        title = c.norm(x['title'])
        require(title not in titles and x['note_type'] in ('video','normal') and
                choice['section'] in c.SECTIONS and c.eligible_time(c.date_time(x['publish_time']),when)
                and c.eligible_time(c.date_time(x['fetched_at']),when)
                and all(type(x[k]) is int and x[k]>=m for k,m in
                        [('like_count',1000),('collect_count',0),('comment_count',0),
                         ('author_followers',1),('read_count',1)]), '笔记重复、已过期、口径或分类不符')
        ids.add(nid)
        titles.add(title)
        picked.append(dict(note_id=nid,section=choice['section'],keyword=safe_text(choice['keyword'],48),
                           hook=safe_text(choice['hook'],180),idea=safe_text(choice['idea'],240)))
    return picked,by_id


def verify_detail(path,pool,selected,by_id):
    client = None
    for item in selected:
        key=item['note_id']
        x=by_id[key]
        if key not in pool['verified']:
            client=client or c.owner_client()
            data=c.charged(path,pool,client,'get_xhs_note_detail',dict(note_id=key,include_comments=False))
            note=data['note']
            pool['verified'][key]=dict(note_id=note.get('note_id'),user_id=c.author(note.get('user_id')),
                note_type=note.get('note_type'),publish_time=c.date_time(note['publish_time']).isoformat(),
                has_full_text=note.get('has_full_text') is True, checked_at=c.now().isoformat())
            c.save(path,pool)
        check=pool['verified'][key]
        require(check['has_full_text'] and check['user_id'] and
                all(check[n]==x[n] for n in ('note_id','user_id','note_type','publish_time')),
                '详情与候选不一致，请更换笔记，未写表')


def date_formula(day):
    return f'=DATE({day.year},{day.month},{day.day})'


def content(item,x,day):
    link='https://www.xiaohongshu.com/explore/'+item['note_id']
    time_label=c.date_time(x['fetched_at']).strftime('%Y-%m-%d %H:%M')
    values=dict(D=item['section'],E=item['keyword'],F=safe_text(x['title'],100),
                G='图文' if x['note_type']=='normal' else '视频',I=safe_text(x['nickname'],60),
                J=x['like_count'],K=x['collect_count'],L=x['comment_count'],P=item['hook'],
                Q='待拆解',R=f"{item['idea']}\nwxcollect · {time_label} · 详情已核",
                S=x['read_count'],U=x['author_followers'])
    return {**{k:{'value':v} for k,v in values.items()},
            'B':{'formula':date_formula(day)}, 'C':{'formula':date_formula(c.date_time(x['publish_time']))},
            'O':{'formula':f'=HYPERLINK("{link}","{link}")'}}


def styles(cell):
    # font_family is a read-only attribute in lark-cli +cells-set.
    fmt={k:v for k,v in cell.get('cell_styles',{}).items() if k in STYLE}
    result={key:cell[key] for key in ('border_styles','data_validation') if cell.get(key)}
    if fmt:
        result['cell_styles']=fmt
    return result


def build(state,selected,by_id,day):
    require(state['width']==21 and [c.value(state['rows'][2],k) for k in 'STU']==
            ['阅读量','藏阅比','粉丝数'], '请核对 S 至 U 列结构')
    first=state['last']+1
    last=first+len(selected)-1
    rev=state['revision']
    template=c.get_cells(42,42,rev,include=DETAIL)[42]
    rows=c.get_cells(first,min(last,state['capacity']),rev,include=DETAIL) if first<=state['capacity'] else {}
    height=0
    if last>42:
        info=c.lark('sheet-info',include='row_heights,merges')
        require(info['revision']==rev,'表格已变化')
        for chunk in info['row_heights']:
            lo,hi=map(int,chunk['rows'].split(':'))
            if lo<=42<=hi:
                height=chunk.get('height',0)
        for group in info['merged_cells']:
            bounds=list(map(int,re.findall(r'\d+',group['range'])))
            require(not bounds or max(bounds)<first or min(bounds)>last, '拟写区域含合并单元格')
        require(height>0,'模板行高缺失')
    payload=[]
    for i,item in enumerate(selected,first):
        data=content(item,by_id[item['note_id']],day)
        row=rows.get(i,{})
        formulas_for_row=formulas(i)
        output=[]
        for k in c.COLUMNS:
            cell=row.get(k,{})
            require(cell.get('value') in ('',None) and not cell.get('comment') and not cell.get('note'),
                    '拟写区含原有内容')
            patch=data.get(k,{})
            if cell.get('formula'):
                require(cell['formula']==formulas_for_row.get(k),'拟写区存在非模板公式')
            elif k in formulas_for_row:
                patch={'formula':formulas_for_row[k]}
            if i>42:
                for field,val in styles(template[k]).items():
                    if not cell.get(field):
                        patch[field]=val
            if k in 'DGQ':
                choices=cell.get('data_validation') or patch.get('data_validation',{})
                require(patch['value'] in choices.get('items',[]),'分类或下拉校验不匹配')
            output.append(patch)
        payload.append(output)
    return first,last,height,payload


def count_value(v):
    # Feishu renders ordinary counts as grouped text, while formulas may return numbers.
    if type(v) in (float,int) and v>=0 and v==int(v):
        return int(v)
    require(isinstance(v,str) and re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)',v.strip()),
            '计数回读格式异常')
    return int(v.strip().replace(',',''))


def check_after(state,receipt,by_id):
    numbers=receipt['rows']
    rows=c.get_cells(numbers[0],numbers[-1],state['revision'],include=DETAIL)
    day=dt.date.fromisoformat(receipt['date'])
    template=c.get_cells(42,42,state['revision'],include=DETAIL)[42]
    for n,item in zip(numbers,receipt['items']):
        x=by_id[item['note_id']]
        row=rows[n]
        for col,fields in content(item,x,day).items():
            if col in 'JKLSU':
                require(count_value(c.value(row,col))==fields['value'],'赞藏评、阅读量或粉丝数回读不一致')
            else:
                require(all(row[col].get(k)==v for k,v in fields.items()),'回读不一致，请核对原表')
        require(all(row[k].get('formula')==v for k,v in formulas(n).items()),'回读公式异常')
        require(c.date_value(c.value(row,'B'))==day and
                c.date_value(c.value(row,'C'))==c.date_time(x['publish_time']).date() and
                count_value(c.value(row,'A'))==sum(c.value(state['rows'][r],'B') not in ('',None) for r in range(3,n+1))
                and c.value(row,'N')==('S级爆款' if x['like_count']>=5000 else 'A级爆款')
                and all(math.isclose(float(c.value(row,col)),x['collect_count']/x[den],abs_tol=1e-7)
                        for col,den in [('M','like_count'),('T','read_count')]), '回读计算异常')
        for k in 'DGQ':
            require(row[k].get('data_validation')==template[k].get('data_validation')
                    and c.value(row,k) in row[k].get('data_validation',{}).get('items',[]), '回读下拉校验异常')
        if n>42:
            for k in c.COLUMNS:
                require(all(v==row[k].get(attr) or (attr=='cell_styles' and
                        all(row[k].get(attr,{}).get(a)==b for a,b in v.items()))
                        for attr,v in styles(template[k]).items()), '新行格式请复核')


def record(path,selection_path,dry=False):
    receipt_file=path.with_suffix('.receipt.json')
    require(len({path,selection_path,receipt_file})==3 and not receipt_file.is_symlink(),'输入和回执必须独立')
    pool=c.load(path)
    day=c.now().date()
    require(pool['week_start']==c.monday(day).isoformat(),'本周以外的候选池不可写入')
    selection=c.load(selection_path)
    state=c.snapshot(day)
    prior=c.load(receipt_file) if receipt_file.exists() else None
    if not prior and not state['remaining']:
        return dict(status='full',rows=[],requests=pool['requests'])
    selected,by_id=select(pool,selection,c.now())
    if prior:
        require(prior['items']==selected,'已有不同选择的回执，请核对后再运行')
        present=[x['note_id'] in state['ids'] for x in selected]
        if any(present):
            require(all(present),'原表仅部分命中，停止以免重复')
            check_after(state,prior,by_id)
            prior['status']='verified'
            if not dry:
                c.save(receipt_file,prior)
            return dict(status='verified',rows=prior['rows'],cost_cents=prior['cost_cents'])
        require(prior['status']=='pending' and state['last']+1==prior['rows'][0],
                '原表与上次回执有差异，未写入')
    require(pool['status']=='ready' and len(selected)<=state['remaining'], '候选池未就绪或超出本周余量')
    require(not any(x['note_id'] in state['ids'] or c.norm(by_id[x['note_id']]['title']) in state['titles']
                    for x in selected), '原库已有相同标题或笔记，未重复付费或写入')
    first,last,height,payload=build(state,selected,by_id,day)
    numbers=list(range(first,last+1))
    if dry:
        return dict(status='preview',rows=numbers,details_pending=sum(x['note_id'] not in pool['verified']
                    for x in selected),cost_cents=pool['cost_cents'])
    verify_detail(path,pool,selected,by_id)
    require(c.now().date()==day and c.workbook()[0]==state['revision'],'采集期间表格或日期变化，请重跑')
    if last>=state['capacity']:
        # Keep an empty trailer: +dim-insert cannot address a position past the grid.
        count=max(40,last+1-state['capacity'])
        if state['last']<state['capacity']:
            c.lark('dim-insert',position=state['capacity'],count=count)
        else:
            c.lark('add-dimension',dimension='ROWS',length=count)
    if height:
        c.lark('rows-resize',range=f'{max(43,first)}:{last}',type='pixel',size=int(height))
    if height or last>=state['capacity']:
        fresh=c.snapshot(day)
        require(fresh['capacity']>=last and state['last']==fresh['last'] and
                all(fresh['rows'][i]==state['rows'][i] for i in range(2,state['last']+1)),
                '扩容期间原有行发生变化，未追加')
        state=fresh
        first,last,height,payload=build(state,selected,by_id,day)
    receipt=dict(status='pending',date=day.isoformat(),rows=numbers,items=selected,
                 requests=pool['requests'],cost_cents=pool['cost_cents'])
    c.save(receipt_file,receipt)
    require(c.workbook()[0]==state['revision'],'表格刚被编辑，请按原路径重试')
    # Preformatted rows contain real formulas, even when they look empty.
    # On new, unformatted rows also ask Feishu to reject any concurrent overwrite.
    guards = {'allow_overwrite':False} if first>42 and all(
        not cell.get('formula') for i in numbers for cell in state['rows'][i].values()) else {}
    c.lark('cells-set',range=f'A{first}:U{last}',cells=payload,**guards)
    for attempt in range(3):
        try:
            after=c.snapshot(day)
            require(all(state['rows'][i]==after['rows'][i] for i in range(2,first)), '历史行有变化，请核对')
            check_after(after,receipt,by_id)
            break
        except (c.Stop,TypeError,ValueError):
            if attempt==2:
                raise
            time.sleep(2)
    receipt['status']='verified'
    c.save(receipt_file,receipt)
    return dict(status='verified',rows=numbers,requests=pool['requests'],cost_cents=pool['cost_cents'])


def cli():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pool',required=True)
    p.add_argument('--selection',required=True)
    p.add_argument('--dry-run',action='store_true')
    options=p.parse_args()
    return record(c.absolute(options.pool),c.absolute(options.selection),options.dry_run)


if __name__=='__main__':
    c.run(cli)
