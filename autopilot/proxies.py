"""IP 库：集中管理代理线路，账号从库里选一条（account.proxy_id）。

- 支持的写法（一行一条）：socks5://用户名:密码@IP:端口、http://IP:端口、IP:端口:用户名:密码、IP:端口，
  以及节点分享链接 vless:// vmess:// trojan:// ss:// hysteria2:// hy2:// tuic://（本机用 sing-box 内核转成代理端口）
- 检测：经代理访问 ip-api.com，看能不能通、出口 IP、国家/城市、运营商、是不是机房 IP、延迟
- 一个账号固定用一条线路；同一条线路给多个账号用时面板会提醒
数据存在 data/proxies.json（不进 git）。只给「内置浏览器」类型的账号用；tk-farm / Hubstudio 的代理在各自软件里管。
"""
import time, uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urlsplit

import requests

from . import core, nodes

FILE = core.DATA / "proxies.json"
SCHEMES = ("http", "https", "socks5", "socks5h")


def load():
    return core.read_json(FILE, [])


def save(items):
    core.write_json(FILE, items)


def normalize(line):
    """各种写法 → scheme://user:pass@host:port；认不出返回 None"""
    s = (line or "").strip()
    if not s or s.startswith("#"):
        return None
    if nodes.is_node(s):
        try:
            nodes.parse_node(s)
            return s
        except ValueError:
            return None
    if "://" not in s:
        parts = s.split(":")
        if len(parts) >= 4 and parts[1].isdigit():      # host:port:user:pass（密码里可以有 : 和 @）
            pw = ":".join(parts[3:])
            s = f"http://{quote(parts[2], safe='')}:{quote(pw, safe='')}@{parts[0]}:{parts[1]}"
        elif "@" in s:                                 # user:pass@host:port
            s = "http://" + s
        elif len(parts) == 2:
            s = f"http://{s}"
        else:
            return None
    u = urlsplit(s)
    try:
        port = u.port
    except ValueError:
        return None
    if u.scheme.lower() not in SCHEMES or not u.hostname or not port:
        return None
    return s


def node_error(line):
    """节点链接为什么认不出（给用户看）"""
    try:
        nodes.parse_node(line.strip())
        return ""
    except ValueError as e:
        return str(e)


def mask(url):
    """显示用：去掉密码"""
    if nodes.is_node(url):
        try:
            return nodes.node_summary(url)
        except ValueError:
            return url.split("://", 1)[0] + "://…"
    u = urlsplit(url)
    user = f"{unquote(u.username)}:***@" if u.username else ""
    return f"{u.scheme}://{user}{u.hostname}:{u.port}"


def add_lines(text):
    items = load()
    have = {p["url"] for p in items}
    added, bad = [], []
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        name = ""
        line = raw.strip()
        if " " in line:                                 # 「名称 代理」也行
            first, rest = line.split(None, 1)
            if normalize(rest):
                name, line = first, rest
        url = normalize(line)
        if not url:
            why = node_error(line) if nodes.is_node(line) else ""
            bad.append(raw.strip()[:40] + (f"（{why}）" if why else ""))
            continue
        if not name and nodes.is_node(url):
            name = (nodes.parse_node(url)[1] or "")[:30]
        if url in have:
            continue
        items.append({"id": uuid.uuid4().hex[:8], "name": name or f"IP{len(items) + 1:02d}", "url": url, "note": "",
                      "added": int(time.time())})
        have.add(url)
        added.append(items[-1]["id"])
    save(items)
    return {"added": len(added), "bad": bad, "ids": added}


def get(pid):
    return next((p for p in load() if p["id"] == pid), None)


def resolve(acc):
    """账号实际用的代理地址：优先 IP 库里选的，其次手填的"""
    if acc.get("proxy_id"):
        p = get(acc["proxy_id"])
        if p:
            return p["url"]
        core.log(f"账号 {acc.get('name')} 选的 IP（{acc['proxy_id']}）已经不在 IP 库里了，改用直连/手填代理")
    return acc.get("proxy") or ""


def usage(cfg):
    out = {}
    for a in cfg.get("accounts", []):
        if a.get("proxy_id") and (a.get("backend") or "local") == "local":
            out.setdefault(a["proxy_id"], []).append(a["name"])
    return out


def warnings(url):
    if nodes.is_node(url):
        return ""
    u = urlsplit(url)
    if u.scheme.startswith("socks5") and u.username:
        return "内置浏览器（Chromium）不支持带密码的 socks5，账号用不了；请向代理商要 http 格式"
    return ""


def check_one(p, timeout=15):
    res = {"at": int(time.time())}
    try:
        with nodes.local_proxy(p["url"], "check_" + p["id"]) as url:
            return _check_via(p, url, res, timeout)
    except Exception as e:                       # 节点内核下载/启动失败
        res.update(ok=False, error=str(e)[:160])
        return res


def _check_via(p, url, res, timeout):
    req = url.replace("socks5://", "socks5h://", 1)        # 让代理端解析域名
    r0 = time.time()
    try:
        r = requests.get("http://ip-api.com/json/?fields=status,message,country,countryCode,regionName,city,isp,org,query,hosting,proxy",
                         proxies={"http": req, "https": req}, timeout=timeout)
        j = r.json()
        if j.get("status") != "success":
            raise RuntimeError(j.get("message") or "查询失败")
        res.update(ok=True, ms=int((time.time() - r0) * 1000), ip=j.get("query"), country=j.get("country"),
                   cc=j.get("countryCode"), region=j.get("regionName"), city=j.get("city"),
                   isp=j.get("isp") or j.get("org"), hosting=bool(j.get("hosting")))
    except Exception as e:
        msg = str(e)
        if "Missing dependencies for SOCKS" in msg:
            msg = "缺少 socks 支持：运行一次更新（一键更新）就好"
        elif "407" in msg or "Proxy Authentication" in msg:
            msg = "用户名或密码不对（407）"
        elif "timed out" in msg.lower() or "timeout" in msg.lower():
            msg = "超时：代理太慢或者连不上"
        elif any(k in msg for k in ("ProxyError", "SOCKSHTTP", "Connection refused", "NewConnectionError", "积极拒绝", "无法连接")):
            msg = "连不上代理：地址/端口不对，或者这条线路挂了"
        if nodes.is_node(p["url"]) and not msg.startswith(("用户名", "超时", "缺少")):
            msg = "节点连不上：服务器/端口/密码不对，或者节点挂了（台湾、大陆网络有些节点要换线路）"
        res.update(ok=False, error=msg[:160])
    w = warnings(p["url"])
    if w:
        res["warn"] = w
    return res


def check(ids=None):
    items = load()
    todo = [p for p in items if not ids or p["id"] in ids]
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(check_one, todo))
    for p, r in zip(todo, results):
        p["check"] = r
    save(items)
    return {"checked": len(todo), "ok": sum(1 for r in results if r.get("ok"))}
