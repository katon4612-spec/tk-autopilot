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
        raise RuntimeError("tk-farm 环境请在 tk-farm 面板里打开窗口登录")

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


def tkfarm_envs(cfg):
    try:
        lines = (farm_dir(cfg) / "profiles.csv").read_text(encoding="utf-8-sig").splitlines()[1:]
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        p = line.split(",")
        if p and p[0]:
            out.append({"name": p[0], "country": p[1] if len(p) > 1 else "", "note": p[3] if len(p) > 3 else ""})
    return out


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
