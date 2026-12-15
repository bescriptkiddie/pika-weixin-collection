#!/usr/bin/env python3
"""Read-only check on the operator's Mac. No candidate collection, writing or scheduling."""
import json
import os
import re
import shutil
import subprocess
import sys

import collect as c
import report as r


def main():
    os.environ["PATH"] = os.environ.get("PATH","") + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin"
    c.require(sys.version_info >= (3,9) and shutil.which("lark-cli") and shutil.which("ssh"),
              "请在原 Mac 使用 Python 3.9+、lark-cli 和 SSH")
    day = c.now().date()
    folder = r.ROOT / c.monday(day).isoformat()
    state = c.snapshot(day)
    c.require(state["width"] == 21 and all(c.value(state["rows"][2], k)==name
              for k,name in r.COLUMNS.items()), "飞书表头不匹配")
    print("飞书个人库已读，本周剩余可收录", state["remaining"], "篇")
    c.owner_client()
    print("本人 wxcollect 工作区已核对，未调用付费工具")
    host = r.HOST.read_text().strip()
    c.require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]+",host), "缺少站点主机配置")
    proc = subprocess.run(["ssh","-T","-o","BatchMode=yes","-o","ConnectTimeout=10",
                           "-o","StrictHostKeyChecking=yes",host,
                           "cd /var/www/wxcollect && test -w . && test -w weekly-data && "
                           "test current/weekly-data -ef weekly-data && command -v python3"],
                           timeout=25,capture_output=True)
    c.require(proc.returncode == 0, "当前执行环境无法使用原站点发布目录")
    items = r.fetch_public("index")["issues"]
    latest = items[0]
    c.require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", latest["date"]), "线上期次不规范")
    current = r.fetch_public(latest["date"])
    c.require(current["date"]==latest["date"] and len(current["notes"])==latest["count"],
              "站点目录和周报不一致")
    print(json.dumps(dict(status="ready",week=folder.name,latest=latest,
                          localIssue=(folder/"issue.json").is_file(),
                          localReceipt=(folder/"pool.receipt.json").is_file()),ensure_ascii=False))


if __name__=="__main__":
    try:
        main()
    except c.Stop as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("请在原 Mac 检查本机配置、授权与连接。未写入。错误类型 " + type(exc).__name__)
