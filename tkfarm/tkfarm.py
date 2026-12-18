# -*- coding: utf-8 -*-
"""tk-farm: 自建指纹环境管理器 (Camoufox 内核 + 每环境独立 SOCKS5 + 固化指纹)

用法:
  python tkfarm.py init            从 proxies.txt 生成/追加环境到 profiles.csv
  python tkfarm.py list            列出所有环境
  python tkfarm.py check <环境名>   打开环境并做验收检测 (IP/时区/WebRTC/TikTok)
  python tkfarm.py open  <环境名>   打开环境 (手动登录/操作), 关掉窗口即结束
"""
import argparse
import asyncio
import csv
import hashlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
PROFILES_CSV = ROOT / "profiles.csv"
PROXIES_TXT = ROOT / "proxies.txt"
DATA = ROOT / "profiles"
FIELDS = ["name", "country", "proxy", "note"]
SETTINGS = ROOT / "settings.json"


def load_settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def parse_front(s):
    """前置代理: socks5://127.0.0.1:10808 或 http://127.0.0.1:10809 (可带 user:pass@)"""
    s = (s or "").strip()
    if not s:
        return None
    if "://" not in s:
        s = "socks5://" + s
    u = urlsplit(s)
    kind = u.scheme.lower()
    if kind not in ("socks5", "socks5h", "http") or not u.hostname or not u.port:
        raise ValueError("前置代理格式不对, 例如 socks5://127.0.0.1:10808")
    return {"type": "http" if kind == "http" else "socks5", "host": u.hostname, "port": int(u.port),
            "user": unquote(u.username) if u.username else None,
            "password": unquote(u.password) if u.password else None}


def resolve_front(s):
    """设置里的前置项 -> 前置代理字典。节点链接 (vless/hy2) 由面板内置内核转成本机端口"""
    s = (s or "").strip()
    import core
    if core.is_node(s):
        try:
            port = json.loads((ROOT / "core" / "runtime.json").read_text(encoding="utf-8")).get("port")
        except Exception:
            port = None
        if not port:
            raise RuntimeError("内置前置节点没有在运行, 请从面板的“设置”里检查节点")
        return {"type": "socks5", "host": "127.0.0.1", "port": int(port), "user": None, "password": None}
    return parse_front(s)


def system_proxies():
    """Windows 系统代理 (v2rayN / Clash 开"系统代理"时会设置), 作为自动前置代理候选"""
    out = []
    try:
        import urllib.request
        px = urllib.request.getproxies()
    except Exception:
        return out
    for key in ("socks", "https", "http", "all"):
        v = px.get(key)
        if not v:
            continue
        u = urlsplit(v if "://" in v else "x://" + v)
        if not u.hostname or not u.port:
            continue
        kind = "socks5" if key == "socks" or u.scheme.lower().startswith("socks") else "http"
        item = {"type": kind, "host": u.hostname, "port": int(u.port), "user": None, "password": None}
        if item not in out:
            out.append(item)
    return out


def explain(e):
    """把连接错误翻译成人话"""
    name, msg = e.__class__.__name__, str(e)
    low = msg.lower()
    if "auth" in low or "username" in low or "password" in low:
        return "代理拒绝了账号密码 (%s)" % msg
    if name == "ProxyTimeoutError" or "timed out" in low:
        return "连接代理超时, 本机到代理服务器这段不通 (可能需要填前置代理)"
    if name == "ProxyConnectionError":
        return "连不上代理服务器, 本机到代理这段不通 (可能需要填前置代理): %s" % msg
    if name == "ProxyError":
        return "代理服务器拒绝了请求: %s" % msg
    return "%s: %s" % (name, msg)


GEO_PREFIXES = ("geolocation:", "timezone", "locale:", "webrtc:",
                "headers.Accept-Language", "navigator.language")


# ---------------------------------------------------------------- 代理解析
def parse_proxy(s):
    """支持 socks5:// http:// https:// 代理、host:port:user:pass (以及无认证 host:port),
    以及节点链接 vless / vmess / trojan / ss / hysteria2 / tuic (每个环境单独起内核)"""
    s = s.strip()
    if s.lower() in ("direct", "直连"):          # 本机直连：不走代理，用这台电脑自己的网络
        return {"type": "direct", "host": "本机", "port": "直连", "user": None, "password": None}
    import core
    if core.is_node(s):
        ob, _ = core.parse_node(s)
        return {"type": "node", "link": s, "host": ob["server"],
                "port": ob.get("server_port") or (ob.get("server_ports") or ["?"])[0],
                "user": None, "password": None, "proto": ob["type"]}
    if "://" in s:
        u = urlsplit(s)
        kind = u.scheme.lower()
        if not (kind.startswith("socks5") or kind in ("http", "https")):
            raise ValueError("只支持 socks5 / http 代理: %s" % s)
        if not u.hostname or not u.port:
            raise ValueError("代理格式不对: %s" % s)
        return {"type": "socks5" if kind.startswith("socks5") else "http",
                "host": u.hostname, "port": int(u.port),
                "user": unquote(u.username) if u.username else None,
                "password": unquote(u.password) if u.password else None}
    parts = s.split(":")
    if len(parts) == 2:
        return {"host": parts[0], "port": int(parts[1]), "user": None, "password": None}
    if len(parts) >= 4:
        return {"host": parts[0], "port": int(parts[1]),
                "user": parts[2], "password": ":".join(parts[3:])}
    raise ValueError("代理格式不对: %s" % s)


# ---------------------------------------------------------------- 本地转发
class Forwarder:
    """本地无认证 HTTP 代理 -> 上游带认证 SOCKS5 (远端解析 DNS, 不走本机 DNS)"""

    def __init__(self, px, front="settings"):
        self.px = px
        self.port = None
        self.loop = None
        self.last_error = None
        if front == "settings":
            front = load_settings().get("front_proxy")
        self.front = resolve_front(front) if isinstance(front, str) else front
        self.auto = [] if self.front else system_proxies()
        self._good = "unset"   # 记住第一条走通的线路
        self.via = None

    def start(self):
        ready = threading.Event()

        def run():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            server = self.loop.run_until_complete(
                asyncio.start_server(self._handle, "127.0.0.1", 0))
            self.port = server.sockets[0].getsockname()[1]
            ready.set()
            self.loop.run_forever()

        threading.Thread(target=run, daemon=True).start()
        if not ready.wait(10):
            raise RuntimeError("本地转发启动失败")
        return self

    async def _upstream(self, host, port):
        if self.px.get("type") == "direct":
            self.via = "本机直连"
            try:
                return await asyncio.wait_for(asyncio.open_connection(host, port), 30)
            except Exception as e:
                self.last_error = "本机直连 %s:%s 失败: %s" % (host, port, explain(e))
                raise ConnectionError(self.last_error)
        from python_socks import ProxyType
        from python_socks.async_.asyncio import Proxy
        kw = dict(proxy_type=ProxyType.SOCKS5, host=self.px["host"], port=self.px["port"],
                  username=self.px["user"], password=self.px["password"], rdns=True)
        if self._good != "unset":
            routes = [self._good]
        else:
            fronts = [self.front] if self.front else [None] + self.auto
            kinds = ["socks5", "http"] if self.px.get("type") != "http" else ["http", "socks5"]
            routes = [(f, k) for f in fronts for k in kinds]
        errors, dead_fronts = [], []
        for f, kind in routes:
            if f in dead_fronts:
                continue
            k = dict(kw, proxy_type=ProxyType.SOCKS5 if kind == "socks5" else ProxyType.HTTP)
            if f:
                k["forward"] = Proxy(proxy_type=ProxyType.HTTP if f["type"] == "http" else ProxyType.SOCKS5,
                                     host=f["host"], port=f["port"], username=f["user"],
                                     password=f["password"], rdns=True)
            label = (("经 %s://%s:%s" % (f["type"], f["host"], f["port"])) if f else "直连") + ", 按 %s 协议" % kind
            try:
                sock = await Proxy(**k).connect(dest_host=host, dest_port=port,
                                                timeout=30 if len(routes) == 1 else 12)
            except Exception as e:
                errors.append("%s: %s" % (label, explain(e)))
                if not f and e.__class__.__name__ in ("ProxyConnectionError", "ProxyTimeoutError"):
                    dead_fronts.append(f)   # 直连到不了代理服务器, 换协议也没用
                continue
            self._good = (f, kind)
            self.via = label
            return await asyncio.open_connection(sock=sock)
        self.last_error = " | ".join(errors)
        raise ConnectionError(self.last_error)

    def stop(self):
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)
        node = getattr(self, "node", None)
        if node:
            import core
            core.stop_env_node(*node)
            self.node = None

    def probe(self):
        """经由代理查出口 IP, 返回 ipinfo 字典; 不通则抛出带原因的 RuntimeError"""
        import urllib.request
        local = "http://127.0.0.1:%d" % self.port
        op = urllib.request.build_opener(urllib.request.ProxyHandler({"http": local, "https": local}))
        errors = []
        # 有些代理商会屏蔽个别查 IP 的网站, 所以多试几个, 有一个通就算通
        for url in ("http://ip-api.com/json", "https://ipwho.is/", "https://ipinfo.io/json",
                    "https://api.ip.sb/geoip"):
            self.last_error = None
            try:
                t0 = time.time()
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                d = json.loads(op.open(req, timeout=30).read().decode("utf-8"))
                if "query" in d:        # ip-api
                    d = {"ip": d.get("query"), "country": d.get("countryCode"), "city": d.get("city"),
                         "region": d.get("regionName"), "org": d.get("isp"), "timezone": d.get("timezone")}
                elif "country_code" in d:   # ipwho.is / ip.sb
                    tz = d.get("timezone")
                    d = {"ip": d.get("ip"), "country": d.get("country_code"), "city": d.get("city"),
                         "region": d.get("region"), "timezone": tz.get("id") if isinstance(tz, dict) else tz,
                         "org": (d.get("connection") or {}).get("isp") or d.get("isp") or d.get("organization")}
                if not d.get("ip"):
                    raise ValueError("返回里没有 IP")
                d["ms"] = int((time.time() - t0) * 1000)
                d["via"] = self.via
                return d
            except Exception as e:
                errors.append(self.last_error or explain(e))
        raise RuntimeError(errors[0] if len(set(errors)) == 1 else " || ".join(errors[:2]))

    @staticmethod
    async def _pipe(r, w):
        try:
            while True:
                d = await r.read(65536)
                if not d:
                    break
                w.write(d)
                await w.drain()
        except Exception:
            pass
        finally:
            try:
                w.close()
            except Exception:
                pass

    async def _handle(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            line, rest = head.split(b"\r\n", 1)
            method, target, ver = line.decode("latin1").split(" ", 2)
            if method.upper() == "CONNECT":
                host, _, port = target.rpartition(":")
                ur, uw = await self._upstream(host.strip("[]"), int(port))
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
            else:
                u = urlsplit(target)
                path = (u.path or "/") + ("?" + u.query if u.query else "")
                hdrs = [h for h in rest.split(b"\r\n")
                        if h and not h.lower().startswith(b"proxy-")]
                ur, uw = await self._upstream(u.hostname, u.port or 80)
                uw.write(("%s %s %s\r\n" % (method, path, ver)).encode("latin1")
                         + b"\r\n".join(hdrs) + b"\r\n\r\n")
                await uw.drain()
        except Exception:
            try:
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
            except Exception:
                pass
            try:
                writer.close()
            except Exception:
                pass
            return
        await asyncio.gather(self._pipe(reader, uw), self._pipe(ur, writer))


def diagnose(px, front):
    """代理不通时的原始握手诊断: 看对方到底回了什么"""
    import base64
    from python_socks import ProxyType
    from python_socks.async_.asyncio import Proxy

    async def dial(host, port):
        if front:
            p = Proxy(proxy_type=ProxyType.HTTP if front["type"] == "http" else ProxyType.SOCKS5,
                      host=front["host"], port=front["port"], username=front["user"],
                      password=front["password"], rdns=True)
            sock = await p.connect(dest_host=host, dest_port=port, timeout=15)
            return await asyncio.open_connection(sock=sock)
        return await asyncio.wait_for(asyncio.open_connection(host, port), 15)

    async def talk(label, payload):
        try:
            r, w = await dial(px["host"], px["port"])
        except Exception as e:
            print("[诊断] %s -> 连接失败: %s" % (label, explain(e)))
            return
        try:
            t0 = time.time()
            if payload:
                w.write(payload)
                await w.drain()
            data = await asyncio.wait_for(r.read(200), 6)
            ms = int((time.time() - t0) * 1000)
            if not data:
                print("[诊断] %s -> 对方 %dms 后直接关闭连接, 没回任何数据" % (label, ms))
            else:
                print("[诊断] %s -> 回了 %d 字节 hex=%s 文本=%r" % (label, len(data), data[:24].hex(), data[:60]))
        except asyncio.TimeoutError:
            print("[诊断] %s -> 6 秒内没有回复, 连接保持着" % label)
        except Exception as e:
            print("[诊断] %s -> 出错: %s" % (label, explain(e)))
        finally:
            try:
                w.close()
            except Exception:
                pass

    async def main():
        where = ("前置 %s://%s:%s" % (front["type"], front["host"], front["port"])) if front else "直连"
        print("[诊断] 线路: %s" % where)
        try:
            r, w = await dial("ipinfo.io", 80)
            w.write(b"GET /json HTTP/1.1\r\nHost: ipinfo.io\r\nUser-Agent: curl/8.0\r\nConnection: close\r\n\r\n")
            await w.drain()
            data = b""
            while len(data) < 6000:
                chunk = await asyncio.wait_for(r.read(4000), 15)
                if not chunk:
                    break
                data += chunk
            w.close()
            body = data.split(b"\r\n\r\n", 1)[-1].decode("utf-8", "replace")
            j = json.loads(body[body.index("{"):body.rindex("}") + 1])
            print("[诊断] 这条线路本身是通的, 它的出口: %s %s/%s %s" % (j.get("ip"), j.get("country"), j.get("city"), j.get("org")))
        except Exception as e:
            print("[诊断] 这条线路本身上不了网: %s" % explain(e))
        auth = base64.b64encode(("%s:%s" % (px.get("user") or "", px.get("password") or "")).encode()).decode()
        await talk("只连接不发数据", None)
        await talk("SOCKS5 问候(账号密码认证)", b"\x05\x01\x02")
        await talk("SOCKS5 问候(无认证或账号密码)", b"\x05\x02\x00\x02")
        await talk("SOCKS4 请求", b"\x04\x01\x00\x50\x22\x75\x3b\x51\x00")
        await talk("HTTP CONNECT 带账号密码", ("CONNECT ipinfo.io:443 HTTP/1.1\r\nHost: ipinfo.io:443\r\n"
                                         "Proxy-Authorization: Basic %s\r\n\r\n" % auth).encode())
        await talk("HTTP GET 带账号密码", ("GET http://ipinfo.io/json HTTP/1.1\r\nHost: ipinfo.io\r\n"
                                     "Proxy-Authorization: Basic %s\r\n\r\n" % auth).encode())

    try:
        asyncio.run(main())
    except Exception as e:
        print("[诊断] 诊断本身出错: %s" % e)


# ---------------------------------------------------------------- 环境表
def read_profiles():
    if not PROFILES_CSV.exists():
        return []
    with open(PROFILES_CSV, newline="", encoding="utf-8-sig") as f:
        return [{k: (r.get(k) or "").strip() for k in FIELDS} for r in csv.DictReader(f)
                if (r.get("name") or "").strip()]


def write_profiles(rows):
    with open(PROFILES_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def get_profile(name):
    for r in read_profiles():
        if r["name"].lower() == name.lower():
            return r
    sys.exit("找不到环境 %s, 先运行 list 看看有哪些" % name)


def cmd_init(_):
    if not PROXIES_TXT.exists():
        sys.exit("没找到 proxies.txt, 请先在本文件夹里创建 (一行一个代理, 行尾写国家 US / TW)")
    rows = read_profiles()
    have = {r["proxy"] for r in rows}
    added = 0
    for raw in PROXIES_TXT.read_text(encoding="utf-8-sig").splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        parts = raw.split()
        proxy = parts[0]
        country = parts[1].upper() if len(parts) > 1 else "XX"
        try:
            parse_proxy(proxy)
        except Exception as e:
            print("[跳过] %s" % e)
            continue
        if proxy in have:
            continue
        n = 1 + sum(1 for r in rows if r["country"] == country)
        names = {r["name"] for r in rows}
        while "%s-%03d" % (country, n) in names:
            n += 1
        rows.append({"name": "%s-%03d" % (country, n), "country": country,
                     "proxy": proxy, "note": ""})
        have.add(proxy)
        added += 1
    write_profiles(rows)
    print("新增 %d 个环境, 当前共 %d 个 (见 profiles.csv)" % (added, len(rows)))
    cmd_list(None)


def cmd_list(_):
    rows = read_profiles()
    if not rows:
        print("还没有环境, 先运行 init")
    for r in rows:
        try:
            px = parse_proxy(r["proxy"])
            where = "%s:%s" % (px["host"], px["port"])
        except Exception:
            where = "代理格式错误!"
        made = "已建指纹" if (DATA / r["name"] / "launch.json").exists() else "未启动过"
        print("%-10s %-3s %-28s %s  %s" % (r["name"], r["country"], where, made, r["note"]))


# ---------------------------------------------------------------- 指纹快照
def _launch_options(**kw):
    try:
        from camoufox import launch_options
    except ImportError:
        from camoufox.utils import launch_options
    return launch_options(**kw)


def _strip_env(opts):
    """只保留 Camoufox 自己的环境变量, 不把整台电脑的环境变量存进文件"""
    env = opts.get("env") or {}
    opts["env"] = {k: v for k, v in env.items() if k.upper().startswith("CAMOU")}
    return opts


def _cfg_keys(env):
    ks = [k for k in env if re.fullmatch(r"CAMOU_CONFIG_\d+", k)]
    return sorted(ks, key=lambda k: int(k.rsplit("_", 1)[1]))


def _cfg_get(opts):
    env = opts.get("env") or {}
    ks = _cfg_keys(env)
    if not ks:
        return None
    return json.loads("".join(env[k] for k in ks))


def _cfg_set(opts, cfg):
    env = opts["env"]
    for k in _cfg_keys(env):
        del env[k]
    s = json.dumps(cfg, ensure_ascii=True)
    for i in range(0, len(s), 2000):
        env["CAMOU_CONFIG_%d" % (i // 2000 + 1)] = s[i:i + 2000]


def _new_snapshot(local_proxy, ip):
    opts = _launch_options(os="windows", proxy={"server": local_proxy}, geoip=ip,
                           block_webrtc=True, humanize=True, headless=False)
    return _strip_env(json.loads(json.dumps(opts, default=str)))


def load_or_make_snapshot(profile, local_proxy, ip):
    pdir = DATA / profile["name"]
    pdir.mkdir(parents=True, exist_ok=True)
    snap_file = pdir / "launch.json"
    meta_file = pdir / "meta.json"
    phash = hashlib.sha256(profile["proxy"].encode()).hexdigest()[:16]
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}

    if not snap_file.exists():
        print("[指纹] 首次启动, 生成并固化指纹 (按代理出口 IP 对齐时区/语言/定位)...")
        opts = _new_snapshot(local_proxy, ip)
    else:
        opts = json.loads(snap_file.read_text(encoding="utf-8"))
        if meta.get("proxy_hash") == phash:
            return opts
        print("[指纹] 检测到代理已更换, 保留原指纹, 按新 IP 重新对齐时区/语言/定位...")
        fresh = _new_snapshot(local_proxy, ip)
        old_cfg, new_cfg = _cfg_get(opts), _cfg_get(fresh)
        bak = pdir / ("launch.%s.bak.json" % time.strftime("%Y%m%d-%H%M%S"))
        bak.write_text(json.dumps(opts, indent=1), encoding="utf-8")
        if old_cfg is not None and new_cfg is not None:
            for k in [k for k in old_cfg if k.startswith(GEO_PREFIXES)]:
                del old_cfg[k]
            for k, v in new_cfg.items():
                if k.startswith(GEO_PREFIXES):
                    old_cfg[k] = v
            _cfg_set(opts, old_cfg)
        else:
            print("[!!] 无法单独更新地理信息, 已整体重新生成指纹 (旧的备份在 %s)" % bak.name)
            opts = fresh
    snap_file.write_text(json.dumps(opts, indent=1), encoding="utf-8")
    meta.update({"proxy_hash": phash, "updated": time.strftime("%Y-%m-%d %H:%M:%S")})
    meta_file.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return opts


# ---------------------------------------------------------------- 启动
LABEL_COLORS = ["#2438A6", "#12855A", "#B26F0B", "#8E3DB8", "#B93A32", "#0E7C8C", "#5B6877", "#A33F7A"]


def write_label(data_dir, profile):
    """在浏览器工具栏上标出环境名和备注 (只改浏览器界面, 网页读不到, 不影响指纹)"""
    name, note = profile["name"], (profile.get("note") or "").strip()
    handle = ""
    try:
        handle = (json.loads((ROOT / "accounts.json").read_text(encoding="utf-8")).get(name) or {}).get("handle", "")
    except Exception:
        pass
    text = name + ("  @" + handle if handle else "") + ("  " + note if note else "")
    text = text.replace("\\", "").replace('"', "'")[:60]
    color = LABEL_COLORS[int(hashlib.md5(name.encode()).hexdigest(), 16) % len(LABEL_COLORS)]
    css = """/* tk-farm 自动生成, 每次打开都会覆盖 */
#nav-bar { border-top: 3px solid %(c)s !important; }
#nav-bar::before {
  content: "%(t)s";
  display: flex; align-items: center; align-self: center;
  margin: 0 6px 0 8px; padding: 3px 10px; border-radius: 6px;
  background: %(c)s; color: #fff; font: 600 13px/1.4 "Microsoft YaHei UI", system-ui, sans-serif;
  white-space: nowrap; max-width: 320px; overflow: hidden; text-overflow: ellipsis;
}
#TabsToolbar { background-color: %(c)s22 !important; }
""" % {"c": color, "t": text}
    d = Path(data_dir) / "chrome"
    d.mkdir(parents=True, exist_ok=True)
    (d / "userChrome.css").write_text(css, encoding="utf-8")
    # 新环境第一次打开时也要生效: 启动前就把开关写进 user.js
    uj = Path(data_dir) / "user.js"
    line = 'user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);'
    old = uj.read_text(encoding="utf-8") if uj.exists() else ""
    if line not in old:
        uj.write_text(old + ("\n" if old and not old.endswith("\n") else "") + line + "\n", encoding="utf-8")


def set_stage(name, stage, **extra):
    """告诉面板这个环境进行到哪一步了"""
    try:
        pdir = DATA / name
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "stage.json").write_text(json.dumps(dict(extra, stage=stage, time=time.time()),
                                                    ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def save_ip(name, ok, info=None, error=None):
    res = {"time": time.strftime("%Y-%m-%d %H:%M"), "ok": ok}
    if ok:
        res.update({k: info.get(k) for k in ("ip", "country", "city", "region", "org", "timezone", "ms", "via")})
    else:
        res["error"] = str(error)[:400]
    try:
        (DATA / name / "ip.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def connect(profile, tries=3):
    """测代理和打开窗口共用的同一套连接流程: 起转发 -> 查出口 IP (自动重试) -> 记录结果"""
    px = parse_proxy(profile["proxy"])
    name = profile["name"]
    if px["type"] == "node":
        return connect_node(profile, px, tries)
    fw = Forwarder(px)
    fw.node = None
    fw.start()
    info, err = None, None
    for attempt in range(tries):
        try:
            info = fw.probe()
            break
        except Exception as e:
            err = e
            fw._good = "unset"
            if attempt < tries - 1:
                time.sleep(1.5)
    if info:
        save_ip(name, True, info)
        return fw, px, info
    save_ip(name, False, error=err)
    return fw, px, err


def connect_node(profile, px, tries=3):
    """节点链接: 给这个环境单独起一个内核。先试直连节点服务器, 不通再经前置节点中转"""
    import atexit
    import core
    name = profile["name"]
    ndir = DATA / name / "node"
    front = (load_settings().get("front_proxy") or "").strip()
    print("[节点] %s %s:%s" % (px["proto"], px["host"], px["port"]))
    routes = []
    reach = core.tcp_reachable(px["link"])
    if reach is not False or not front:
        routes.append(None)
    if front:
        routes.append(front)
    if reach is False:
        print("[节点] 本机直连不到节点服务器, " + ("改经前置节点中转" if front else "也没有设置前置节点"))
    err, fw = None, None
    for i, via in enumerate(routes):
        label = "经前置节点中转" if via else "直连节点"
        print("[节点] 启动本环境专用内核 (%s)..." % label)
        try:
            proc, nport = core.start_env_node(px["link"], ndir, front=via)
        except Exception as e:
            err = e
            continue
        atexit.register(core.stop_env_node, proc, ndir)
        fw = Forwarder({"type": "socks5", "host": "127.0.0.1", "port": nport, "user": None, "password": None},
                       front=None)
        fw.auto = []                     # 本机端口直连, 不走系统代理
        fw.node = (proc, ndir)
        fw.start()
        last = i == len(routes) - 1
        for attempt in range(tries if last else 1):
            try:
                info = fw.probe()
                info["via"] = label
                save_ip(name, True, info)
                print("[节点] %s 成功" % label)
                return fw, px, info
            except Exception as e:
                err = e
                if attempt < tries - 1 and last:
                    time.sleep(1.5)
        print("[节点] %s 不通: %s" % (label, err))
        fw.stop()
    save_ip(name, False, error=err)
    return fw, px, err


def cmd_ping(a):
    profile = get_profile(a.name)
    try:
        fw, px, res = connect(profile)
    except Exception as e:
        save_ip(profile["name"], False, error=e)
        sys.exit("[失败] %s" % e)
    if fw:
        fw.stop()
    if isinstance(res, dict):
        print("[ OK ] 出口 IP %s  %s/%s  %s  %sms" % (res.get("ip"), res.get("country"), res.get("city"),
                                                    res.get("org"), res.get("ms")))
    else:
        sys.exit("[失败] %s" % res)


def launch(profile, action):
    from playwright.sync_api import sync_playwright
    name = profile["name"]
    set_stage(name, "connecting")
    try:
        fw, px, res = connect(profile)
    except RuntimeError as e:
        save_ip(name, False, error=e)
        set_stage(name, "failed", reason=str(e))
        sys.exit("[失败] %s" % e)
    if fw is None:
        save_ip(name, False, error=res)
        set_stage(name, "failed", reason=str(res))
        sys.exit("[失败] 节点内核没能启动: %s" % res)
    local = "http://127.0.0.1:%d" % fw.port
    print("[代理] %s -> %s:%s (本地转发端口 %d)" % (name, px["host"], px["port"], fw.port))
    info = res if isinstance(res, dict) else None
    err = None if info else res
    if info:
        set_stage(name, "launching", ip=info.get("ip"))
    else:
        e = err
        set_stage(name, "failed", reason=str(e))
        if px["type"] == "node":
            try:
                tail = re.sub(r"\x1b\[[0-9;]*m", "", (DATA / name / "node" / "node.log").read_text(
                    encoding="utf-8", errors="replace")).strip()[-600:]
            except Exception:
                tail = ""
            sys.exit("[失败] 节点不通, 没有打开窗口。\n原因: %s\n内核日志: %s" % (e, tail or "无"))
        front = "已启用前置代理" if fw.front else "未使用前置代理"
        if px["type"] == "direct":
            sys.exit("[失败] 本机网络连不上外网, 没有打开窗口。\n原因: %s" % e)
        for f in ([fw.front] if fw.front else [None] + fw.auto):
            diagnose(px, f)
        sys.exit("[失败] 代理不通, 没有打开窗口。\n原因: %s\n(%s)" % (e, front))
    print("[代理] 线路: 本机 %s 到代理服务器" % (fw.via or "直连"))
    print("[代理] 出口 IP %s  %s/%s  %s" % (info.get("ip"), info.get("country"), info.get("city"), info.get("org")))
    opts = dict(load_or_make_snapshot(profile, local, info["ip"]))
    opts["proxy"] = {"server": local}
    opts["env"] = {**os.environ, **(opts.get("env") or {})}
    opts["headless"] = False
    data_dir = DATA / profile["name"] / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        from camoufox.sync_api import NewBrowser
        opts["user_data_dir"] = str(data_dir)
        try:
            write_label(data_dir, profile)
            prefs = dict(opts.get("firefox_user_prefs") or {})
            prefs["toolkit.legacyUserProfileCustomizations.stylesheets"] = True
            opts["firefox_user_prefs"] = prefs
        except Exception as e:
            print("[提示] 窗口标签没写上: %s" % e)
        ctx = NewBrowser(p, from_options=opts, persistent_context=True)
        set_stage(name, "open", ip=info.get("ip"))
        try:
            profile["_ip"] = info
            if action(ctx, profile) == "exit":
                return
            print("\n窗口保持打开, 用完直接关掉浏览器窗口即可。")
            while ctx.pages:
                ctx.pages[0].wait_for_timeout(1000)
        except KeyboardInterrupt:
            pass
        except Exception as e:
            if "closed" not in str(e).lower():
                raise
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def act_open(ctx, profile):
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto("https://www.tiktok.com/", wait_until="domcontentloaded", timeout=90000)
    except Exception as e:      # 打不开也不关窗口，让用户看到页面、自己刷新
        msg = str(e).splitlines()[0]
        print("[提示] 打开 TikTok 失败: %s" % msg)
        if "PROXY_BAD_GATEWAY" in msg or "PROXY_CONNECTION_REFUSED" in msg:
            print("[提示] 这条代理连不上 TikTok (代理商可能屏蔽了 TikTok), 换一条线路试试")
        print("[提示] 窗口先留着, 可以在窗口里手动刷新; 用完直接关掉窗口")


def act_check(ctx, profile):
    ok_all = True
    items = []

    def report(ok, text):
        nonlocal ok_all
        ok_all = ok_all and ok
        items.append({"ok": bool(ok), "text": text})
        print(("[ OK ] " if ok else "[失败] ") + text)

    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    # 1. 出口 IP (启动前已经经代理查过)
    info = profile.get("_ip") or {}
    report(bool(info.get("ip")), "出口 IP %s  %s/%s  %s" % (info.get("ip"), info.get("country"),
                                                       info.get("city"), info.get("org")))
    want = profile["country"].upper()
    if want not in ("", "XX") and info.get("country"):
        report(info["country"].upper() == want, "IP 国家 %s, 表里登记的是 %s" % (info["country"], want))
    org = (info.get("org") or "").lower()
    if any(w in org for w in ("hosting", "cloud", "datacenter", "server", "amazon", "google",
                              "digitalocean", "ovh", "vultr", "linode", "alibaba", "tencent")):
        print("[注意] 这个 IP 的归属看起来像机房而不是住宅: %s" % info.get("org"))
    # 2. 时区 / 语言
    b, last = None, None
    for attempt in range(4):   # 新窗口刚启动时首页还在加载, 稍等再读
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
            b = page.evaluate("""() => ({tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
            lang: navigator.language, langs: navigator.languages,
            rtc: typeof RTCPeerConnection, ua: navigator.userAgent,
            wd: navigator.webdriver})""")
            break
        except Exception as e:
            last = e
            page.wait_for_timeout(1500)
    try:
        if b is None:
            raise RuntimeError(last)
        report(not info or b["tz"] == info.get("timezone"),
               "浏览器时区 %s, IP 时区 %s" % (b["tz"], info.get("timezone")))
        print("       语言 %s %s" % (b["lang"], b["langs"]))
        print("       UA   %s" % b["ua"])
        report(b["rtc"] == "undefined", "WebRTC %s" % ("已禁用" if b["rtc"] == "undefined" else "仍可用, 请到 browserleaks 页确认不泄露真实 IP"))
        report(not b["wd"], "navigator.webdriver = %s" % b["wd"])
    except Exception as e:
        report(False, "读取浏览器环境失败: %s" % e)
    # 3. TikTok
    try:
        r = page.goto("https://www.tiktok.com/", wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(5000)
        report(bool(r) and r.status < 400, "TikTok 首页 HTTP %s  标题: %s" % (r.status if r else "?", page.title()))
    except Exception as e:
        report(False, "TikTok 打不开: %s" % e)
    # 4. 人工复核页
    for url in ("https://pixelscan.net/", "https://browserleaks.com/webrtc"):
        try:
            ctx.new_page().goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception:
            pass
    print("\n===== %s 自动检测: %s =====" % (profile["name"], "全部通过" if ok_all else "有失败项, 见上"))
    try:
        (DATA / profile["name"] / "check.json").write_text(json.dumps({
            "ok": ok_all, "time": time.strftime("%Y-%m-%d %H:%M"), "items": items,
            "ip": info.get("ip"), "country": info.get("country"), "city": info.get("city"),
            "org": info.get("org"), "timezone": info.get("timezone")}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    print("另外开了 pixelscan 和 browserleaks 两个页面, 请人工看一眼有没有报红。")
    print("TikTok 那个标签页里请手动试: 能刷视频 -> 能登录 -> 能打开 https://www.tiktok.com/tiktokstudio/upload")


def cmd_diag(a):
    """原始握手诊断: 看代理服务器对各种握手到底回了什么 (不打印账号密码)"""
    import base64
    import socket
    import ssl
    from python_socks import ProxyType
    from python_socks.sync import Proxy
    profile = get_profile(a.name)
    px = parse_proxy(profile["proxy"])
    if px["type"] == "direct":
        print("这个环境是本机直连, 没有代理可诊断")
        return
    if px["type"] == "node":
        print("这是 %s 节点 (%s:%s), 握手诊断只适用于 SOCKS5/HTTP 代理。请用「测代理」, 失败时看 profiles/%s/node/node.log"
              % (px["proto"], px["host"], px["port"], profile["name"]))
        return
    user, pw = (px["user"] or "").encode(), (px["password"] or "").encode()
    print("目标 %s:%s  账号长度 %d  密码长度 %d" % (px["host"], px["port"], len(user), len(pw)))
    try:
        front = resolve_front(load_settings().get("front_proxy"))
    except Exception as e:
        print("前置不可用:", e)
        front = None
    fronts = [front] if front else [None] + system_proxies()

    def dial(f):
        if not f:
            return socket.create_connection((px["host"], px["port"]), timeout=10)
        p = Proxy(proxy_type=ProxyType.HTTP if f["type"] == "http" else ProxyType.SOCKS5,
                  host=f["host"], port=f["port"], username=f["user"], password=f["password"], rdns=True)
        return p.connect(dest_host=px["host"], dest_port=px["port"], timeout=15)

    def recv(sock, n=200, t=8):
        sock.settimeout(t)
        try:
            d = sock.recv(n)
            return "回了 %d 字节: %s %r" % (len(d), d[:40].hex(), d[:80]) if d else "对方关闭连接 (0 字节)"
        except socket.timeout:
            return "%d 秒没有任何回应" % t
        except Exception as e:
            return "出错 %s: %s" % (e.__class__.__name__, e)

    basic = base64.b64encode(user + b":" + pw).decode()
    tests = [
        ("只等不发 (看有没有欢迎语)", None),
        ("SOCKS5 问候, 只报账号密码认证", b"\x05\x01\x02"),
        ("SOCKS5 问候, 报无认证+账号密码", b"\x05\x02\x00\x02"),
        ("SOCKS5 问候, 只报无认证", b"\x05\x01\x00"),
        ("SOCKS4 请求", b"\x04\x01\x01\xbb\x01\x01\x01\x01\x00"),
        ("HTTP CONNECT 带账号密码", ("CONNECT ipinfo.io:443 HTTP/1.1\r\nHost: ipinfo.io:443\r\n"
                                "Proxy-Authorization: Basic %s\r\n\r\n" % basic).encode()),
        ("HTTP GET 带账号密码", ("GET http://ip-api.com/json HTTP/1.1\r\nHost: ip-api.com\r\n"
                            "Proxy-Authorization: Basic %s\r\nConnection: close\r\n\r\n" % basic).encode()),
    ]
    for f in fronts:
        label = ("经 %s://%s:%s" % (f["type"], f["host"], f["port"])) if f else "直连"
        print("\n==== %s ====" % label)
        for name, payload in tests:
            try:
                sock = dial(f)
            except Exception as e:
                print("  [%s] 连接阶段失败 %s: %s" % (name, e.__class__.__name__, e))
                continue
            try:
                if payload is None:
                    print("  [%s] %s" % (name, recv(sock, t=4)))
                    continue
                sock.sendall(payload)
                out = recv(sock)
                print("  [%s] %s" % (name, out))
                if payload[:1] == b"\x05" and "0502" in out.replace(" ", "")[:40] and user:
                    sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(pw)]) + pw)
                    print("      -> 发送账号密码后: %s" % recv(sock))
            except Exception as e:
                print("  [%s] 出错 %s: %s" % (name, e.__class__.__name__, e))
            finally:
                try:
                    sock.close()
                except Exception:
                    pass
        def socks_connect(desc, req):
            try:
                sock = dial(f)
                sock.sendall(b"\x05\x01\x02"); sock.settimeout(8); sock.recv(2)
                sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(pw)]) + pw); sock.recv(2)
                sock.sendall(req)
                print("  [SOCKS5 CONNECT %s] %s" % (desc, recv(sock)))
                sock.close()
            except Exception as e:
                print("  [SOCKS5 CONNECT %s] 出错 %s: %s" % (desc, e.__class__.__name__, e))

        def dom(h, p):
            return b"\x05\x01\x00\x03" + bytes([len(h)]) + h.encode() + p.to_bytes(2, "big")

        socks_connect("域名 ipinfo.io:443", dom("ipinfo.io", 443))
        socks_connect("域名 ip-api.com:80", dom("ip-api.com", 80))
        socks_connect("域名 www.tiktok.com:443", dom("www.tiktok.com", 443))
        socks_connect("域名 www.google.com:443", dom("www.google.com", 443))
        socks_connect("IP 1.1.1.1:443", b"\x05\x01\x00\x01\x01\x01\x01\x01\x01\xbb")
        socks_connect("IP 1.1.1.1:80", b"\x05\x01\x00\x01\x01\x01\x01\x01\x00\x50")
        for target in ("www.tiktok.com:443", "ip-api.com:80"):
            try:
                sock = dial(f)
                sock.sendall(("CONNECT %s HTTP/1.1\r\nHost: %s\r\nProxy-Authorization: Basic %s\r\n\r\n"
                              % (target, target, basic)).encode())
                print("  [HTTP CONNECT %s] %s" % (target, recv(sock)))
                sock.close()
            except Exception as e:
                print("  [HTTP CONNECT %s] 出错 %s" % (target, e))
        try:
            sock = dial(f)
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            tls = ctx.wrap_socket(sock, server_hostname=px["host"])
            print("  [TLS 握手] 成功, 这个端口说的是 TLS: %s" % tls.version())
            tls.close()
        except Exception as e:
            print("  [TLS 握手] 不是 TLS (%s)" % e.__class__.__name__)
    print("\n诊断结束")


# ---------------------------------------------------------------- 自动养号
import random

WARM_JS_ACTIVE = r"""() => {
  const vids = [...document.querySelectorAll('video')];
  const v = vids.find(x => !x.paused) || vids[0];
  if (!v) return null;
  const art = v.closest('article') || document;
  const like = art.querySelector('[data-e2e="like-icon"]');
  return {dur: isFinite(v.duration) ? v.duration : 0, t: v.currentTime, paused: v.paused,
          liked: like ? /unlike|取消/i.test(like.getAttribute('aria-label') || '') ||
                 like.getAttribute('aria-pressed') === 'true' : null};
}"""
WARM_JS_BLOCK = r"""() => {
  const cap = document.querySelector('[id*="captcha" i], [class*="captcha" i], [class*="Captcha"]');
  const visible = cap && cap.getBoundingClientRect().height > 40;
  const login = document.querySelector('[data-e2e="top-login-button"], #header-login-button');
  return {captcha: !!visible, logged_out: !!(login && login.getBoundingClientRect().width > 0)};
}"""


def account_of(name):
    try:
        return json.loads((ROOT / "accounts.json").read_text(encoding="utf-8")).get(name) or {}
    except Exception:
        return {}


def warm_plan(acc):
    """按注册天数决定互动强度: 前 3 天只看不动, 之后慢慢加"""
    day = None
    try:
        import datetime
        day = (datetime.date.today() - datetime.date.fromisoformat(acc.get("created", ""))).days + 1
    except Exception:
        pass
    if day is not None and day <= 3:
        return day, {"like": 0.0, "fav": 0.0, "search": 0.0, "comments": 0.0}
    if day is not None and day <= 7:
        return day, {"like": 0.04, "fav": 0.015, "search": 0.08, "comments": 0.04}
    return day, {"like": 0.08, "fav": 0.03, "search": 0.10, "comments": 0.06}


class WarmLog:
    def __init__(self, name, minutes, day):
        self.file = DATA / name / "warmup.json"
        self.live = DATA / name / "warm_live.json"
        try:
            self.all = json.loads(self.file.read_text(encoding="utf-8"))
        except Exception:
            self.all = []
        self.cur = {"start": time.strftime("%Y-%m-%d %H:%M:%S"), "plan_min": minutes, "day": day,
                    "videos": 0, "likes": 0, "favs": 0, "searches": 0, "watch_s": 0, "end": None, "result": ""}
        self.all.append(self.cur)
        self.all = self.all[-300:]
        self.t0 = time.time()
        self.save()

    def save(self, note=""):
        self.cur["elapsed_s"] = int(time.time() - self.t0)
        try:
            self.file.write_text(json.dumps(self.all, ensure_ascii=False, indent=0), encoding="utf-8")
            self.live.write_text(json.dumps(dict(self.cur, note=note), ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def act_warmup(ctx, profile):
    name = profile["name"]
    acc = account_of(name)
    try:
        minutes = float(os.environ.get("TK_MINUTES") or 0) or random.uniform(15, 25)
    except ValueError:
        minutes = 20
    day, p = warm_plan(acc)
    kw = [k.strip() for k in re.split(r"[,，\n]", acc.get("keywords", "")) if k.strip()]
    log = WarmLog(name, round(minutes), day)
    set_stage(name, "warming")
    deadline = time.time() + minutes * 60
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    print("[养号] %s 计划 %.0f 分钟, 第 %s 天, 点赞概率 %.0f%%, 关键词 %s" %
          (name, minutes, day or "?", p["like"] * 100, kw or "无"))

    def wait_ok(seconds):
        """分段等待, 期间检查验证码/掉线; 返回 False 表示必须停"""
        end = time.time() + seconds
        while time.time() < end:
            page.wait_for_timeout(min(1500, max(200, int((end - time.time()) * 1000))))
            try:
                b = page.evaluate(WARM_JS_BLOCK)
            except Exception:
                continue
            if b["logged_out"]:
                log.cur["result"] = "账号掉线了, 需要重新登录"
                return False
            if b["captcha"]:
                set_stage(name, "captcha")
                log.save("出现验证, 等你手动完成")
                print("[养号] 出现人机验证, 等你在窗口里手动完成 (最多 5 分钟)")
                t_end = time.time() + 300
                while time.time() < t_end:
                    page.wait_for_timeout(2000)
                    try:
                        if not page.evaluate(WARM_JS_BLOCK)["captcha"]:
                            break
                    except Exception:
                        pass
                else:
                    log.cur["result"] = "人机验证 5 分钟没完成, 已停止"
                    return False
                set_stage(name, "warming")
        return True

    def click_in_active(sel):
        h = page.evaluate_handle("""(sel) => { const vids=[...document.querySelectorAll('video')];
            const v = vids.find(x => !x.paused) || vids[0]; const art = v ? (v.closest('article') || document) : document;
            return art.querySelector(sel); }""", sel)
        el = h.as_element()
        if el:
            el.scroll_into_view_if_needed(timeout=3000)
            el.click(timeout=5000)
            return True
        return False

    def go_feed():
        page.goto("https://www.tiktok.com/foryou", wait_until="domcontentloaded", timeout=90000)
        return wait_ok(random.uniform(4, 7))

    ok = go_feed()
    while ok and time.time() < deadline:
        # 偶尔按关键词搜索, 看几条垂直内容
        if kw and random.random() < p["search"]:
            q = random.choice(kw)
            try:
                page.goto("https://www.tiktok.com/search/video?q=" + __import__("urllib.parse").parse.quote(q),
                          wait_until="domcontentloaded", timeout=60000)
                ok = wait_ok(random.uniform(4, 8))
                links = page.locator('a[href*="/video/"]')
                n = links.count()
                if ok and n:
                    links.nth(random.randrange(min(n, 12))).click(timeout=8000)
                    log.cur["searches"] += 1
                    print("[养号] 搜索 %s" % q)
                    for _ in range(random.randint(2, 5)):
                        info = page.evaluate(WARM_JS_ACTIVE) or {}
                        dur = info.get("dur") or random.uniform(10, 25)
                        w = min(dur * random.uniform(0.5, 1.0), 45)
                        ok = wait_ok(w)
                        log.cur["videos"] += 1
                        log.cur["watch_s"] += int(w)
                        log.save("看搜索结果: " + q)
                        if not ok or time.time() > deadline:
                            break
                        page.keyboard.press("ArrowDown")
                        page.wait_for_timeout(random.randint(1200, 2500))
            except Exception as e:
                print("[养号] 搜索出错, 回推荐页: %s" % str(e)[:120])
            if ok and time.time() < deadline:
                ok = go_feed()
            continue
        # 推荐页看一条
        try:
            info = page.evaluate(WARM_JS_ACTIVE) or {}
        except Exception:
            info = {}
        dur = info.get("dur") or 0
        r = random.random()
        if r < 0.22:                       # 划走
            w = random.uniform(1.5, 4.5)
        elif r < 0.85:                     # 看一部分
            w = (dur or random.uniform(12, 30)) * random.uniform(0.45, 1.0)
        else:                              # 看完再多看一会
            w = (dur or 20) * random.uniform(1.0, 1.6)
        w = max(1.5, min(w, 75))
        ok = wait_ok(w)
        if not ok:
            break
        log.cur["videos"] += 1
        log.cur["watch_s"] += int(w)
        watched_long = w > 8
        try:
            if watched_long and random.random() < p["like"] and not info.get("liked"):
                if click_in_active('[data-e2e="like-icon"]'):
                    log.cur["likes"] += 1
                    print("[养号] 点赞")
                    page.wait_for_timeout(random.randint(600, 1600))
            if watched_long and random.random() < p["fav"]:
                if click_in_active('[data-e2e="favorite-icon"]'):
                    log.cur["favs"] += 1
                    print("[养号] 收藏")
                    page.wait_for_timeout(random.randint(600, 1600))
            if watched_long and random.random() < p["comments"]:
                if click_in_active('[data-e2e="comment-icon"]'):
                    ok = wait_ok(random.uniform(3, 9))
                    page.mouse.wheel(0, random.randint(200, 700))
                    page.wait_for_timeout(random.randint(1500, 4000))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(800)
        except Exception as e:
            print("[养号] 互动出错 (忽略): %s" % str(e)[:120])
        log.save("看推荐")
        # 下一条
        try:
            if random.random() < 0.7:
                page.keyboard.press("ArrowDown")
            else:
                page.locator('[data-e2e="feed-navigation-next"]').first.click(timeout=4000)
        except Exception:
            page.mouse.wheel(0, random.randint(500, 900))
        page.wait_for_timeout(random.randint(900, 2600))

    if not log.cur["result"]:
        log.cur["result"] = "完成" if ok else "中途停止"
    log.cur["end"] = time.strftime("%Y-%m-%d %H:%M:%S")
    log.save()
    print("[养号] %s: 看了 %d 条, 点赞 %d, 收藏 %d, 搜索 %d 次, 用时 %d 分钟" % (
        log.cur["result"], log.cur["videos"], log.cur["likes"], log.cur["favs"], log.cur["searches"],
        log.cur["elapsed_s"] // 60))
    if log.cur["result"].startswith("账号掉线") or log.cur["result"].startswith("人机验证"):
        set_stage(name, "need_human")
        return None            # 窗口留着给人处理
    return "exit"


RECON_JS = r"""() => {
  const out = {url: location.href, title: document.title, e2e: {}, inputs: [], buttons: [], editable: []};
  document.querySelectorAll('[data-e2e]').forEach(el => {
    const k = el.getAttribute('data-e2e'); out.e2e[k] = (out.e2e[k] || 0) + 1; });
  document.querySelectorAll('input').forEach(el => out.inputs.push({type: el.type, accept: el.accept,
    name: el.name, e2e: el.closest('[data-e2e]')?.getAttribute('data-e2e') || ''}));
  document.querySelectorAll('button,[role=button]').forEach(el => {
    const t = (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 40);
    if (t) out.buttons.push({t, e2e: el.getAttribute('data-e2e') || '', aria: el.getAttribute('aria-label') || '',
      dis: el.disabled || el.getAttribute('aria-disabled') === 'true'}); });
  document.querySelectorAll('[contenteditable=true]').forEach(el => out.editable.push({
    cls: el.className.toString().slice(0, 80), e2e: el.closest('[data-e2e]')?.getAttribute('data-e2e') || ''}));
  out.videos = document.querySelectorAll('video').length;
  out.articles = document.querySelectorAll('article').length;
  out.loginBtn = !!document.querySelector('[data-e2e="top-login-button"], #header-login-button');
  out.buttons = out.buttons.slice(0, 120);
  return out;
}"""


def act_recon(ctx, profile):
    """摸清 TikTok 页面结构 (首页 / 上传页), 结果存到 profiles/<名>/recon/"""
    rdir = DATA / profile["name"] / "recon"
    rdir.mkdir(parents=True, exist_ok=True)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    result = {}
    for key, url in (("foryou", "https://www.tiktok.com/foryou"),
                     ("upload", "https://www.tiktok.com/tiktokstudio/upload?from=webapp")):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(9000)
            if key == "foryou":
                page.mouse.wheel(0, 900)
                page.wait_for_timeout(3000)
            result[key] = page.evaluate(RECON_JS)
            page.screenshot(path=str(rdir / (key + ".png")))
            print("[摸底] %s 完成: %s" % (key, page.url))
        except Exception as e:
            result[key] = {"error": str(e)}
            print("[摸底] %s 失败: %s" % (key, e))
    (rdir / "recon.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return "exit"


def main():
    ap = argparse.ArgumentParser(description="tk-farm 环境管理")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(fn=cmd_init)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    sp = sub.add_parser("ping")
    sp.add_argument("name")
    sp.set_defaults(fn=cmd_ping)
    sp = sub.add_parser("diag")
    sp.add_argument("name")
    sp.set_defaults(fn=cmd_diag)
    for name, act in (("check", act_check), ("open", act_open), ("recon", act_recon), ("warmup", act_warmup)):
        sp = sub.add_parser(name)
        sp.add_argument("name")
        sp.set_defaults(fn=lambda a, act=act: launch(get_profile(a.name), act))
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
