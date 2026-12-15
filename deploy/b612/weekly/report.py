#!/usr/bin/env python3
"""Create a public issue from the private Feishu library and a reviewed AI draft."""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import urllib.request

if __package__:
    from .collect import SECTIONS, Stop, date_value, load, monday, now, require, save, snapshot, value
else:
    from collect import SECTIONS, Stop, date_value, load, monday, now, require, save, snapshot, value

PUBLIC = "https://wxcollect.ocworld.online/weekly-data/"
ROOT = Path.home() / ".local/share/wxcollect/weekly"
HOST = Path.home() / ".config/wxcollect/weekly-host"
# Links only come from the canonical note column. Never copy notes, credentials or contact info.
UNSAFE = re.compile(
    r"[/\\]{2}|https?:|www\.|feishu\.cn|larksuite\.com|xsec[_-]|wxc_|bearer\s|"
    r"authorization|access_token|[\w.+-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)|"
    r"[\x00-\x1f<>]|\b(?:sk|pk)-[a-z0-9_-]{12,}", re.I)
NOTE_URL = re.compile(r"https://www\.xiaohongshu\.com/explore/([0-9a-f]{24})(?:\?[^#\s]+)?")
COLUMNS = {"D":"赛道分类", "E":"核心关键词", "F":"笔记标题", "G":"笔记形式",
           "I":"博主/账号", "J":"点赞数", "K":"收藏数", "L":"评论数",
           "S":"阅读量", "T":"藏阅比", "U":"粉丝数"}


def text(v, limit=160):
    require(isinstance(v, str) and 0 < len(v.strip()) <= limit and not UNSAFE.search(v),
            "字段为空、超长或可能含私有信息，请在本地校对")
    return v.strip()


def number(v, optional=False):
    if optional and v in ("", None):
        return None
    s = str(v)
    require(re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)", s), "飞书互动数不是有效整数")
    n = int(s.replace(",", ""))
    require(n < 10**12, "互动数超出范围")
    return n


def verified_batch(folder):
    path = folder / "pool.receipt.json"
    if path.exists():
        receipt = load(path)
        require(receipt.get("status") == "verified", "尚未完成飞书回读，禁止发布")
        ids = [item["note_id"] for item in receipt["items"]]
        day = dt.date.fromisoformat(receipt["date"])
    else:
        # The first issue was selected and verified in Feishu before the scheduler existed.
        require(folder.name == "2026-12-14", "没有选题回执，不自动发布手工新增行")
        ids = load(folder / "initial-selection.json")
        day = dt.date.fromisoformat(folder.name)
    require(1 <= len(ids) <= 20 and len(set(ids)) == len(ids)
            and all(re.fullmatch(r"[a-f0-9]{24}", key) for key in ids)
            and monday(day).isoformat() == folder.name and day <= now().date(), "回执或刊期不匹配")
    return day, ids


def extract(day, source, approved):
    """Only dates, public attribution, classification and interaction fields leave Feishu."""
    rows = source["rows"]
    require(all(value(rows[2], k) == name for k, name in COLUMNS.items()), "请核对个人库列名")
    start = day - dt.timedelta(days=6)
    selected = {}
    for i, row in sorted(rows.items()):
        match = NOTE_URL.fullmatch(str(value(row, "O")))
        if not match or match[1] not in approved:
            continue
        if i <= 2 or value(row, "B") in (None, "") or date_value(value(row, "B")) != day:
            continue
        if value(row, "Q") in ("暂不采用", "不公开", "不采用"):
            continue
        get = lambda c: value(row, c)
        published = date_value(get("C"))
        if not start <= published <= day or number(get("J")) < 1000:
            continue
        require(match[1] not in selected, "原文链接重复，请复核")
        require(get("D") in SECTIONS and get("G") in ("图文", "视频"), "赛道或形式错误")
        reads, saves = number(get("S"), True), number(get("K"))
        if reads:
            require(get("T") not in ("", None) and abs(float(get("T"))-saves/reads) < 1e-7,
                    "飞书藏阅比与原始值不一致")
        selected[match[1]] = dict(published=published.isoformat(),
                           title=text(get("F")), author=text(get("I"), 80),
                           category=get("D"), keyword=text(get("E"), 50), format=get("G"),
                           likes=number(get("J")), saves=saves, comments=number(get("L")),
                           reads=reads or None, followers=number(get("U"), True),
                           url="https://www.xiaohongshu.com/explore/" + match[1])
    require(selected and set(selected) == set(approved), "飞书与本期核验清单不一致，保留上期")
    result = [dict(id=f"N{i:03d}", **selected[key]) for i, key in enumerate(approved, 1)]
    return dict(date=day.isoformat(), start=start.isoformat(), notes=result)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def shape(d, keys):
    require(type(d) is dict and set(d) == set(keys.split()), "分析字段缺失或包含额外字段")


def generate(facts, draft):
    shape(draft, "sourceHash angles analysis")
    require(draft["sourceHash"] == digest(facts), "分析引用的数据已变化，需重新分析")
    known = {r["id"] for r in facts["notes"]}
    shape(draft["angles"], " ".join(known))
    notes = [{**r, "angle": text(draft["angles"][r["id"]], 150)} for r in facts["notes"]]
    a = draft["analysis"]
    shape(a, "headline summary insights picks")
    text(a["headline"], 50)
    text(a["summary"], 220)
    for key in ("insights", "picks"):
        require(type(a[key]) is list and 1 <= len(a[key]) <= 3, "洞察和试拍各需要 1–3 条")
    for insight in a["insights"]:
        shape(insight, "title body ids")
        ids = insight["ids"]
        require(type(ids) is list and 1 <= len(ids) <= 5 and set(ids) <= known,
                "洞察必须引用本期可核对的编号")
        text(insight["title"], 45)
        text(insight["body"], 220)
    picked = set()
    for p in a["picks"]:
        shape(p, "id reason hook action")
        require(p["id"] in known - picked, "推荐引用不存在或重复")
        picked.add(p["id"])
        for k in ("reason", "hook", "action"):
            text(p[k], 140)
    return {**facts, "notes": notes, "analysis": a, "updatedAt": now().isoformat(timespec="seconds")}


def remote(bundle):
    """Run the fixed installer with JSON on stdin. No source columns are interpolated."""
    host = HOST.read_text().strip()
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]+", host), "请检查站点主机配置")
    code = Path(__file__).with_name("install_issue.py").read_text()
    result = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
                             host, "python3 -c " + shlex.quote(code)], timeout=60,
                            input=json.dumps(bundle, ensure_ascii=False), text=True, capture_output=True)
    require(result.returncode == 0 and result.stdout.strip() == "OK", "远端未确认发布，先执行 verify")


def fetch_public(name):
    with urllib.request.urlopen(PUBLIC + name + ".json", timeout=18) as resp:
        require(resp.url == PUBLIC + name + ".json", "周报地址发生重定向")
        return json.load(resp)


def verify(bundle):
    index = fetch_public("index")["issues"]
    record = {"date": bundle["date"], "start":bundle["start"], "count":len(bundle["notes"])}
    require([item for item in index if item["date"] == record["date"]] == [record]
            and index[0]["date"] == max(item["date"] for item in index), "线上目录未匹配")
    require(fetch_public(record["date"]) == bundle, "线上数据与飞书选题或 AI 分析不匹配")


def run(mode, folder):
    require(folder.is_absolute(), "请使用本地绝对路径，目录名为本周一")
    day, approved = verified_batch(folder)
    facts_path, output = folder / "facts.json", folder / "issue.json"
    facts = extract(day, snapshot(day), approved)
    print(day, len(facts["notes"]), "篇，数据指纹", digest(facts))
    if mode == "read":
        save(facts_path, facts)
        return
    require(facts == load(facts_path), "飞书有变更，请重新读取和分析")
    bundle = generate(facts, load(folder / "analysis.json"))
    if output.exists():
        previous = load(output)
        if previous == {**bundle, "updatedAt":previous.get("updatedAt")}:
            bundle = previous
    if mode == "verify":
        require(output.exists() and load(output) == bundle, "本地发布包与飞书或分析不一致")
        verify(bundle)
        print("已核验飞书、分析、线上目录和整期内容")
        return
    save(output, bundle)
    if mode == "publish":
        remote(bundle)
        verify(bundle)
        print("已上线并核验", PUBLIC + bundle["date"] + ".json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["read","check","publish","verify"])
    parser.add_argument("--dir", type=Path, default=ROOT / monday(now().date()).isoformat())
    args = parser.parse_args()
    try:
        run(args.mode, args.dir)
    except Stop as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("未通过周报校验，请核对本地文件、网络与权限。错误类型 " + type(exc).__name__)
