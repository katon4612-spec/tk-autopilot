"""IP 库：集中管理代理线路，账号从库里选一条（account.proxy_id）。

- 支持的写法（一行一条）：socks5://用户名:密码@IP:端口、http://IP:端口、IP:端口:用户名:密码、IP:端口，
  以及节点分享链接 vless:// vmess:// trojan:// ss:// hysteria2:// hy2:// tuic://（本机用 sing-box 内核转成代理端口）
- 检测：经代理访问 ip-api.com，看能不能通、出口 IP、国家/城市、运营商、延迟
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


def detect_scheme(host, port, timeout=6):
    """连上去握手看看是 socks5 还是 http：socks5 服务器会回 0x05 开头；连不上返回 None"""
    import socket
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"\x05\x02\x00\x02")            # socks5：支持 无认证 / 用户名密码
            b = s.recv(2)
            if b[:1] == b"\x05":
                return "socks5"
    except OSError:
        pass
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"CONNECT www.tiktok.com:443 HTTP/1.1\r\nHost: www.tiktok.com:443\r\n\r\n")
            if s.recv(5) == b"HTTP/":
                return "http"
    except OSError:
        return None
    return None


_DETECTED = {}


def _detect_cached(host, port):
    k = f"{host}:{port}"
    if k not in _DETECTED:
        _DETECTED[k] = detect_scheme(host, port)
    return _DETECTED[k]


def normalize(line, default="http"):
    """各种写法 → scheme://user:pass@host:port；没写协议的按 default 处理：http / socks5 / auto（连上去自动识别）；认不出返回 None"""
    if default == "auto" and "://" not in (line or "") and not nodes.is_node(line or ""):
        t = (line or "").strip()
        hp = t.rsplit("@", 1)[1].split(":") if "@" in t and t.count(":") == 2 else t.split(":")[:2]
        default = (_detect_cached(hp[0], hp[1]) if len(hp) == 2 and hp[1].isdigit() else None) or "http"
    default = default if default in ("http", "socks5") else "http"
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
            s = f"{default}://{quote(parts[2], safe='')}:{quote(pw, safe='')}@{parts[0]}:{parts[1]}"
        elif "@" in s:                                 # user:pass@host:port
            s = f"{default}://" + s
        elif len(parts) == 2:
            s = f"{default}://{s}"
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


def set_scheme(url, scheme):
    """http ↔ socks5 互换协议，其它不变"""
    if nodes.is_node(url) or "://" not in url:
        return url
    return scheme + "://" + url.split("://", 1)[1]


def add_lines(text, default="http"):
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
            if normalize(rest, default):
                name, line = first, rest
        url = normalize(line, default)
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


def front_settings(cfg=None):
    """前置中转设置：(前置地址, 模式)。模式 off=关闭 / auto=直连不通的线路才走前置 / always=全部走前置"""
    cfg = cfg or core.load_cfg(raw=True)
    pf = cfg.get("proxy_front") or {}
    url = (pf.get("url") or "").strip()
    mode = pf.get("mode") or "off"
    return (url, mode) if url and mode in ("auto", "always") else ("", "off")


def route_for(p, cfg=None):
    """IP 库里这条线路实际怎么走：返回前置地址（不走前置返回空）"""
    front, mode = front_settings(cfg)
    if mode == "always" or (mode == "auto" and (p.get("check") or {}).get("via_front")):
        return front
    return ""


def resolve_route(acc, cfg=None):
    """账号实际用的 (代理地址, 前置)：优先 IP 库里选的，其次手填的"""
    if acc.get("proxy_id"):
        p = get(acc["proxy_id"])
        if p:
            return p["url"], route_for(p, cfg)
        core.log(f"账号 {acc.get('name')} 选的 IP（{acc['proxy_id']}）已经不在 IP 库里了，改用直连/手填代理")
    url = acc.get("proxy") or ""
    front, mode = front_settings(cfg)
    return url, (front if url and mode == "always" else "")


def resolve(acc):
    return resolve_route(acc)[0]


def usage(cfg):
    out = {}
    for a in cfg.get("accounts", []):
        if a.get("proxy_id") and (a.get("backend") or "local") == "local":
            out.setdefault(a["proxy_id"], []).append(a["name"])
    return out


def warnings(url):
    return ""        # 带密码的 socks5 现在也经本机 sing-box 转成 http，内置浏览器能用了


def check_one(p, timeout=15, front="", mode="off"):
    """mode：off 直连检测；always 经前置检测；auto 先直连，不通再经前置（通了就记下 via_front，账号以后也走前置）"""
    res = _check_route(p, "" if mode == "off" else (front if mode == "always" else ""), timeout)
    if mode == "auto" and front and not res.get("ok"):
        direct_err = res.get("error", "")
        res = _check_route(p, front, timeout)
        if res.get("ok"):
            res["via_front"] = True
            res["note"] = "直连不通，经前置中转能用"
        else:
            res["error"] = f"直连：{direct_err}；经前置也不通：{res.get('error', '')}"[:200]
    elif mode == "always" and front:
        res["via_front"] = True
    return res


def _check_route(p, front, timeout):
    res = {"at": int(time.time())}
    if not front and not nodes.is_node(p["url"]):       # 普通 http/socks5（含带密码的）检测直接连，不需要本机内核
        return _check_via(p, p["url"], res, timeout)
    try:
        with nodes.local_proxy(p["url"], "check_" + p["id"], front or None) as url:
            return _check_via(p, url, res, timeout)
    except Exception as e:                       # 内核下载/启动失败、前置格式不对等
        res.update(ok=False, error=str(e)[:160])
        return res


def tiktok_check(req, timeout=15):
    """经这条线路打开 TikTok 首页：有的代理能查 IP 却屏蔽了 TikTok（浏览器里报 PROXY_BAD_GATEWAY）"""
    try:
        r = requests.get("https://www.tiktok.com/", proxies={"http": req, "https": req}, timeout=timeout,
                         headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                                "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"}, allow_redirects=True)
        if r.status_code in (403, 429):
            return {"tiktok": False, "tiktok_err": f"TikTok 拒绝了这个 IP（{r.status_code}）：被风控或请求太频繁，换线路或过几小时再试"}
        return {"tiktok": r.status_code < 500, "tiktok_err": "" if r.status_code < 500 else f"TikTok 返回 {r.status_code}"}
    except Exception as e:
        m = str(e)
        if any(k in m for k in ("10054", "ConnectionReset", "Connection aborted", "RemoteDisconnected")):
            m = "连接 TikTok 时被强行断开（10054），这条线路屏蔽了 TikTok，请换线路"
        elif "502" in m or "Bad Gateway" in m or "Tunnel connection failed" in m:
            m = "代理拒绝连接 TikTok（502），这条线路可能屏蔽了 TikTok"
        elif "timed out" in m.lower():
            m = "打开 TikTok 超时"
        return {"tiktok": False, "tiktok_err": m[:120]}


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
        res.update(tiktok_check(req, timeout))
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
    return res


def check(ids=None):
    items = load()
    todo = [p for p in items if not ids or p["id"] in ids]
    front, mode = front_settings()
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda x: check_one(x, front=front, mode=mode), todo))
    for p, r in zip(todo, results):
        p["check"] = r
    save(items)
    return {"checked": len(todo), "ok": sum(1 for r in results if r.get("ok"))}


def check_front():
    """检测前置本身（直连）"""
    front, _ = front_settings()
    url = front or ((core.load_cfg(raw=True).get("proxy_front") or {}).get("url") or "").strip()
    if not url:
        raise ValueError("还没填前置地址")
    if not normalize(url):
        raise ValueError("前置地址格式认不出（节点链接或 socks5/http 地址）")
    return check_one({"id": "front", "url": normalize(url)})
