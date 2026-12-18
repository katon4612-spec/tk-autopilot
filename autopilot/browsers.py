"""账号的浏览器环境。每个 TikTok 账号绑定一个环境，登录状态保存在环境里。

backend 三选一：
- local      内置：普通 Chromium，每个账号一个独立资料夹（data/browser/accounts/<账号名>），可选配代理。
             不需要别的软件，适合大多数人。
- tkfarm     自建的 tk-farm 环境管理器（需要它的 .venv Python 运行，见 README）。
- hubstudio  Hubstudio 指纹浏览器（需要它的本地 API，付费套餐才开放）。
登录、密码、验证码都由用户自己在打开的窗口里操作，程序不碰密码。
"""
import pathlib, sys

from . import core
from .core import log

ACC_DIR = core.DATA / "browser" / "accounts"


def safe(name):
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name) or "acc"


def proxy_arg(p):
    """'socks5://user:pass@host:port' / 'http://host:port' / 'host:port:user:pass' → Playwright proxy"""
    p = (p or "").strip()
    if not p:
        return None
    if "://" not in p:
        parts = p.split(":")
        if len(parts) == 4:
            return {"server": f"http://{parts[0]}:{parts[1]}", "username": parts[2], "password": parts[3]}
        return {"server": f"http://{p}"}
    from urllib.parse import urlsplit, unquote
    u = urlsplit(p)
    scheme = "socks5" if u.scheme == "socks5h" else u.scheme
    out = {"server": f"{scheme}://{u.hostname}:{u.port}"}
    if u.username:
        out["username"], out["password"] = unquote(u.username), unquote(u.password or "")
    return out


def with_env(cfg, acc, fn, headless=False):
    b = acc.get("backend") or "local"
    if b == "tkfarm":
        return with_tkfarm(cfg, acc, fn)
    if b == "hubstudio":
        return with_hubstudio(cfg, acc, fn)
    return with_local(cfg, acc, fn, headless)


def with_local(cfg, acc, fn, headless=False):
    from playwright.sync_api import sync_playwright
    d = ACC_DIR / safe(acc["name"])
    d.mkdir(parents=True, exist_ok=True)
    kw = {"headless": headless, "viewport": {"width": 1366, "height": 900}}
    from . import proxies, nodes
    raw, front = proxies.resolve_route(acc, cfg)
    # 节点链接 / 带密码的 socks5 / 要走前置中转的：本机起 sing-box，账号用完停掉
    with nodes.local_proxy(raw, "acc_" + safe(acc["name"]), front or None) as purl:
        px = proxy_arg(purl)
        if px:
            kw["proxy"] = px
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(str(d), **kw)
            shown = proxies.mask(raw) if raw else ""
            log(f"已打开 {acc['name']} 的浏览器环境" + (f"（代理 {shown}{'，经前置中转' if front else ''}）" if shown else ""))
            try:
                return fn(ctx)
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass


def open_for_login(cfg, acc, url="https://www.tiktok.com/login"):
    """打开账号的环境窗口，让用户自己登录；关掉窗口结束"""
    b = acc.get("backend") or "local"
    if b == "tkfarm":
        return tkfarm_open(cfg, acc)

    def go(ctx):
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        log("请在打开的窗口里自己登录 TikTok，登录好直接关掉窗口")
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass
    return with_env(cfg, acc, go)


def farm_dir(cfg):
    """设置里填了就用填的；没填就找软件旁边的 tk-farm（如 D:\\tk-farm）和「文档」里的 tk-farm"""
    if cfg.get("tkfarm_dir"):
        return pathlib.Path(cfg["tkfarm_dir"])
    for d in (core.ROOT.parent / "tk-farm", pathlib.Path.home() / "Documents" / "tk-farm"):
        if (d / "tkfarm.py").exists():
            return d
    return pathlib.Path("__no_tkfarm__")


def farm_python(cfg):
    p = farm_dir(cfg) / ".venv" / "Scripts" / "python.exe"
    return str(p) if p.exists() else None


def with_tkfarm(cfg, acc, fn):
    farm = farm_dir(cfg)
    if str(farm) not in sys.path:
        sys.path.insert(0, str(farm))
    try:
        import tkfarm
    except ImportError as e:
        raise RuntimeError(f"导入 tk-farm 失败（tk-farm 账号要用 tk-farm\\.venv\\Scripts\\python.exe 运行）：{e}")
    prof = acc.get("profile") or ""
    if not prof:
        raise RuntimeError(f"账号 {acc['name']} 还没选 tk-farm 环境")
    try:
        profile = tkfarm.get_profile(prof)
    except SystemExit:
        raise RuntimeError(f"tk-farm 里没有环境「{prof}」")
    box = {}

    def action(ctx, profile):
        log(f"已打开 tk-farm 环境 {profile['name']}，出口 IP {(profile.get('_ip') or {}).get('ip')}")
        box["result"] = fn(ctx)
        return "exit"
    try:
        tkfarm.launch(profile, action)
    except SystemExit as e:
        raise RuntimeError(f"tk-farm 打开环境失败：{e}")
    return box.get("result")


def _farm_run(cfg, args, **kw):
    py, farm = farm_python(cfg), farm_dir(cfg)
    if not py or not (farm / "tkfarm.py").exists():
        raise RuntimeError("没找到 tk-farm：在「设置」里点「一键更新」会自动装上")
    import os, subprocess
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([py, *args], cwd=str(farm), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", creationflags=core.NOWIN, **kw)


def farm_env_proxy(cfg, name):
    import csv
    try:
        with open(farm_dir(cfg) / "profiles.csv", newline="", encoding="utf-8-sig") as f:
            return next(((r.get("proxy") or "").strip() for r in csv.DictReader(f) if (r.get("name") or "").strip() == name), "")
    except FileNotFoundError:
        return ""


def ensure_farm_core(cfg):
    """tk-farm 用节点（vless/hy2…）要 sing-box 内核：它自己没有就用本软件的（没有就先下载），复制到 tk-farm\\core"""
    dst = farm_dir(cfg) / "core" / "sing-box.exe"
    if dst.exists():
        return
    from . import nodes
    import shutil
    src = nodes.ensure_core()
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    ver = src.parent / "version.txt"
    if ver.exists():
        shutil.copy2(ver, dst.parent / "version.txt")
    log(f"已给 tk-farm 装好 sing-box 内核：{dst}")


def tkfarm_open(cfg, acc):
    """用 tk-farm 打开账号绑定的环境窗口，用户自己登录，关掉窗口结束"""
    prof = acc.get("profile") or ""
    if not prof:
        raise RuntimeError(f"账号 {acc['name']} 还没选 tk-farm 环境")
    log(f"正在打开 tk-farm 环境 {prof}：窗口出来后自己登录 TikTok，登录好直接关掉窗口")
    from . import nodes
    pf = farm_env_proxy(cfg, prof)
    settings = core.read_json(farm_dir(cfg) / "settings.json", {})
    if nodes.is_node(pf) or nodes.is_node(settings.get("front_proxy") or ""):
        ensure_farm_core(cfg)
    import os, subprocess
    py, farm = farm_python(cfg), farm_dir(cfg)
    if not py or not (farm / "tkfarm.py").exists():
        raise RuntimeError("没找到 tk-farm：在「设置」里点「一键更新」会自动装上")
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    # 边跑边把 tk-farm 的输出写进运行日志，卡在哪一步一看就知道
    proc = subprocess.Popen([py, "-u", "tkfarm.py", "open", prof], cwd=str(farm), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                            errors="replace", creationflags=core.NOWIN)
    for line in proc.stdout:
        if line.strip():
            log("  tk-farm: " + line.rstrip())
    code = proc.wait()
    if code not in (0, None):
        raise RuntimeError(f"tk-farm 打开环境失败（退出码 {code}），原因看上面 tk-farm 开头的几行")
    log(f"tk-farm 环境 {prof} 的窗口已关闭")


def tkfarm_add_env(cfg, proxy, country, note=""):
    """在 tk-farm 里用一条代理新建环境（调用 tk-farm 自己的 add_many），返回新环境名"""
    import json
    country = (country or "XX").upper()[:4]
    code = ("import json,sys,panel;print('@@'+json.dumps(panel.add_many(sys.argv[1],sys.argv[2]),ensure_ascii=False))")
    r = _farm_run(cfg, ["-c", code, proxy, country], timeout=60)
    line = next((x for x in (r.stdout or "").splitlines() if x.startswith("@@")), "")
    if not line:
        raise RuntimeError("tk-farm 新建环境失败：" + ((r.stderr or r.stdout or "").strip()[-200:]))
    res = json.loads(line[2:])
    if not res.get("added"):
        import csv
        try:
            with open(farm_dir(cfg) / "profiles.csv", newline="", encoding="utf-8-sig") as f:
                same = [r["name"] for r in csv.DictReader(f) if (r.get("proxy") or "").strip() == proxy.strip()]
        except FileNotFoundError:
            same = []
        if same:                          # 这条线路已经有环境了，直接用它
            return same[0]
        raise RuntimeError("没有新建：" + "；".join(res.get("skipped") or ["原因不明"]))
    name = res["added"][0]
    if note:
        rows = tkfarm_envs(cfg)
        if any(e["name"] == name for e in rows):
            code2 = ("import sys,tkfarm as t;rows=t.read_profiles();"
                     "[r.update(note=sys.argv[2]) for r in rows if r['name']==sys.argv[1]];t.write_profiles(rows)")
            _farm_run(cfg, ["-c", code2, name, note], timeout=30)
    return name


def tkfarm_replace_proxy(cfg, old, new):
    """IP 库里一条线路改了地址/协议：tk-farm 里用这条线路的环境跟着改（指纹和 Cookie 不变），返回改了哪些环境"""
    if not farm_python(cfg) or not (farm_dir(cfg) / "profiles.csv").exists():
        return []
    code = ("import sys,json,tkfarm as t;rows=t.read_profiles();ch=[r['name'] for r in rows if r['proxy']==sys.argv[1]];"
            "[r.update(proxy=sys.argv[2]) for r in rows if r['proxy']==sys.argv[1]];ch and t.write_profiles(rows);"
            "print('@@'+json.dumps(ch))")
    r = _farm_run(cfg, ["-c", code, old, new], timeout=30)
    line = next((x for x in (r.stdout or "").splitlines() if x.startswith("@@")), "@@[]")
    import json
    return json.loads(line[2:])


def tkfarm_envs(cfg):
    import csv
    try:
        with open(farm_dir(cfg) / "profiles.csv", newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        return []
    from . import proxies
    lib = proxies.load()
    out = []
    for r in rows:
        name = (r.get("name") or "").strip()
        if not name:
            continue
        px = (r.get("proxy") or "").strip()
        e = {"name": name, "country": (r.get("country") or "").strip(), "note": (r.get("note") or "").strip()}
        if px.lower() in ("direct", "直连"):
            e["addr"] = "本机直连"
        elif px:
            try:
                e["addr"] = proxies.mask(px)
            except Exception:
                e["addr"] = px.split("://", 1)[0] + "://…"
            hp = _host_port(px)
            hit = next((x for x in lib if x.get("url") == px or (hp and _host_port(x.get("url") or "") == hp)), None)
            if hit:      # IP 库里有这条线路：带上名字和检测到的出口 IP
                ck = hit.get("check") or {}
                e.update(ip_name=hit.get("name") or "", ip=ck.get("ip") or "", ip_country=ck.get("country") or "")
        out.append(e)
    return out


def _host_port(url):
    from . import nodes
    try:
        if nodes.is_node(url):
            n = nodes.parse_node(url)[0]
            return f"{n.get('server') or n.get('host')}:{n.get('port') or n.get('server_port')}"
        from urllib.parse import urlsplit
        u = urlsplit(url if "://" in url else "http://" + url)
        return f"{u.hostname}:{u.port}"
    except Exception:
        return ""


def with_hubstudio(cfg, acc, fn):
    import requests
    from playwright.sync_api import sync_playwright

    def hub(path, body):
        headers = {"Content-Type": "application/json"}
        if cfg.get("hubstudio_api_key"):
            headers["Authorization"] = cfg["hubstudio_api_key"]
        try:
            r = requests.post(cfg.get("hubstudio_api", "http://127.0.0.1:6873") + path, json=body, headers=headers, timeout=180)
        except requests.ConnectionError:
            raise RuntimeError("连不上 Hubstudio 本地 API，请打开客户端并开启本地 API")
        d = r.json()
        if str(d.get("code")) != "0":
            raise RuntimeError(f"Hubstudio {path}：{d.get('msg')}")
        return d.get("data") or {}
    code = str(acc.get("containerCode"))
    d = hub("/api/v1/browser/start", {"containerCode": code, "shouldCloseTabsOnOpen": True})
    port = int(d["debuggingPort"])
    try:
        with sync_playwright() as pw:
            b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=60000)
            ctx = b.contexts[0] if b.contexts else b.new_context()
            return fn(ctx)
    finally:
        try:
            hub("/api/v1/browser/stop", {"containerCode": code})
        except Exception:
            pass
