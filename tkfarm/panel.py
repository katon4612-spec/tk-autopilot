# -*- coding: utf-8 -*-
"""tk-farm 本地面板: 运行后浏览器打开 http://127.0.0.1:8765"""
import json
import random
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import core
import tkfarm as t

PORT = 8765
PROCS = {}      # name -> {"proc": Popen, "mode": "open"|"check"}
PINGING = set()
SRV = None
LOCK = threading.RLock()


def _json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def running(name):
    p = PROCS.get(name)
    if p and p["proc"].poll() is None:
        return p["mode"]
    return None


def failed(name):
    p = PROCS.get(name)
    return bool(p and not p.get("stopped") and p["proc"].poll() not in (None, 0))


# ---------------------------------------------------------------- 账号绑定
ACCOUNTS = t.ROOT / "accounts.json"
ACC_FIELDS = ("handle", "login", "password", "mail_password", "totp", "status", "created", "remark", "keywords")
STATUSES = ("未注册", "养号中", "可发布", "限流", "封禁")
SECRET_FIELDS = ("password", "mail_password", "totp")


def load_accounts():
    try:
        return json.loads(ACCOUNTS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_accounts(d):
    tmp = ACCOUNTS.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, ACCOUNTS)


def totp_now(secret):
    """Google 验证器同款 6 位码 (RFC 6238)"""
    import base64, hashlib, hmac, struct
    key = base64.b32decode(secret.replace(" ", "").upper() + "=" * (-len(secret.replace(" ", "")) % 8))
    step = int(time.time()) // 30
    h = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 15
    code = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000
    return "%06d" % code, 30 - int(time.time()) % 30


def public_account(a):
    if not a:
        return None
    out = {k: a.get(k, "") for k in ACC_FIELDS if k not in SECRET_FIELDS}
    for k in SECRET_FIELDS:
        out["has_" + k] = bool(a.get(k))
    return out


def set_account(name, body):
    find(t.read_profiles(), name)
    accs = load_accounts()
    cur = dict(accs.get(name) or {})
    for k in ACC_FIELDS:
        if k not in body:
            continue
        v = str(body.get(k) or "").strip()
        if k in SECRET_FIELDS and v == "" and not body.get("clear_" + k):
            continue          # 密码框留空 = 不修改
        if k == "handle":
            v = v.lstrip("@").replace("https://www.tiktok.com/@", "").split("?")[0].strip("/")
        if k == "status" and v and v not in STATUSES:
            raise ValueError("状态只能是: " + " / ".join(STATUSES))
        if k == "totp" and v:
            try:
                totp_now(v)
            except Exception:
                raise ValueError("2FA 密钥格式不对, 应该是一串字母数字 (Base32)")
        cur[k] = v[:200]
    if not cur.get("status"):
        cur["status"] = "养号中" if cur.get("handle") or cur.get("login") else "未注册"
    if cur.get("handle") or cur.get("login"):
        cur.setdefault("created", time.strftime("%Y-%m-%d"))
        if not cur.get("created"):
            cur["created"] = time.strftime("%Y-%m-%d")
    accs[name] = cur
    save_accounts(accs)


def get_secret(name, field):
    a = load_accounts().get(name) or {}
    if field == "totp_code":
        if not a.get("totp"):
            raise ValueError("没有填 2FA 密钥")
        code, left = totp_now(a["totp"])
        return {"value": code, "left": left}
    if field not in SECRET_FIELDS + ("login",):
        raise ValueError("不支持")
    return {"value": a.get(field, "")}


# ---------------------------------------------------------------- 批量养号
BATCH = {"queue": [], "active": [], "minutes": 20, "concurrency": 2, "on": False, "done": 0}


def warm_summary(name):
    pdir = t.DATA / name
    log = _json(pdir / "warmup.json") or []
    today = time.strftime("%Y-%m-%d")
    mins = sum(int(x.get("elapsed_s", 0)) for x in log if str(x.get("start", "")).startswith(today)) // 60
    last = log[-1] if log else None
    live = _json(pdir / "warm_live.json") if running(name) == "warmup" else None
    return {"today_min": mins, "last": last and {k: last.get(k) for k in ("start", "end", "result", "videos", "likes")},
            "live": live}


def batch_start(names, minutes, concurrency):
    names = [n for n in names if not running(n)]
    if not names:
        raise ValueError("没有可以养号的环境 (都开着窗口?)")
    BATCH.update(queue=names, active=[], minutes=max(3, min(120, int(minutes or 20))),
                 concurrency=max(1, min(6, int(concurrency or 2))), on=True, done=0)


def batch_tick():
    while True:
        time.sleep(3)
        if not BATCH["on"]:
            continue
        with LOCK:
            BATCH["active"] = [n for n in BATCH["active"] if running(n) == "warmup"]
            while BATCH["queue"] and len(BATCH["active"]) < BATCH["concurrency"]:
                n = BATCH["queue"].pop(0)
                if running(n):
                    continue
                try:
                    # 每个号的时长随机浮动 ±25%, 不要整齐划一
                    m = round(BATCH["minutes"] * random.uniform(0.75, 1.25), 1)
                    start(n, "warmup", minutes=m)
                    BATCH["active"].append(n)
                    BATCH["done"] += 1
                except Exception:
                    pass
                time.sleep(random.uniform(5, 20))   # 错开启动
            if not BATCH["queue"] and not BATCH["active"]:
                BATCH["on"] = False


def state():
    accs = load_accounts()
    out = []
    for r in t.read_profiles():
        pdir = t.DATA / r["name"]
        try:
            px = t.parse_proxy(r["proxy"])
            host, bad = "%s:%s" % (px["host"], px["port"]), False
        except Exception:
            host, bad = "代理格式不对", True
        out.append({"name": r["name"], "country": r["country"], "note": r["note"],
                    "host": host, "proxy_bad": bad, "running": running(r["name"]),
                    "pinging": r["name"] in PINGING, "failed": failed(r["name"]),
                    "fingerprint": (pdir / "launch.json").exists(),
                    "check": _json(pdir / "check.json"), "ip": _json(pdir / "ip.json"),
                    "stage": (_json(pdir / "stage.json") or {}).get("stage") if running(r["name"]) else None,
                    "account": public_account(accs.get(r["name"])), "warm": warm_summary(r["name"])})
    fp = t.load_settings().get("front_proxy", "")
    return {"profiles": out, "batch": dict(BATCH), "version": VERSION, "core": dict(core.status(), wanted=core.is_node(fp)), "settings": {"front_proxy": t.load_settings().get("front_proxy", "")}}


def find(rows, name):
    for r in rows:
        if r["name"] == name:
            return r
    raise ValueError("找不到环境 %s" % name)


def add_many(text, default_country):
    rows = t.read_profiles()
    have = {r["proxy"] for r in rows}
    added, skipped = [], []
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        parts = raw.split()
        proxy = parts[0]
        country = (parts[1] if len(parts) > 1 else default_country or "XX").upper()[:4]
        try:
            t.parse_proxy(proxy)
        except Exception:
            skipped.append(raw[:40] + " (格式不对)")
            continue
        if proxy in have:
            skipped.append(proxy.split("@")[-1][:40] + " (已存在)")
            continue
        names = {r["name"] for r in rows}
        n = 1
        while "%s-%03d" % (country, n) in names:
            n += 1
        rows.append({"name": "%s-%03d" % (country, n), "country": country, "proxy": proxy, "note": ""})
        have.add(proxy)
        added.append(rows[-1]["name"])
    t.write_profiles(rows)
    return {"added": added, "skipped": skipped}


def start(name, mode, minutes=None):
    find(t.read_profiles(), name)
    if running(name):
        raise ValueError("%s 已经开着了" % name)
    pdir = t.DATA / name
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "stage.json").write_text(json.dumps({"stage": "connecting"}), encoding="utf-8")
    log = open(pdir / "last.log", "w", encoding="utf-8")
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    if minutes:
        env["TK_MINUTES"] = str(minutes)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([sys.executable, "-u", str(t.ROOT / "tkfarm.py"), mode, name],
                            cwd=str(t.ROOT), stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, env=env, creationflags=flags)
    PROCS[name] = {"proc": proc, "mode": mode}


def stop(name):
    p = PROCS.get(name)
    if not p or p["proc"].poll() is not None:
        return
    p["stopped"] = True
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(p["proc"].pid), "/T", "/F"],
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        p["proc"].terminate()


def ping(name):
    r = find(t.read_profiles(), name)
    if name in PINGING:
        return
    PINGING.add(name)

    def work():
        # 和“打开”走同一套代码 (子进程运行 tkfarm.py ping), 结果一致
        try:
            env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            subprocess.run([sys.executable, "-u", str(t.ROOT / "tkfarm.py"), "ping", name], cwd=str(t.ROOT),
                           capture_output=True, env=env, timeout=240,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            pdir = t.DATA / name
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "ip.json").write_text(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M"), "ok": False,
                                                      "error": str(e)}, ensure_ascii=False), encoding="utf-8")
        finally:
            PINGING.discard(name)

    threading.Thread(target=work, daemon=True).start()


def update(name, body):
    rows = t.read_profiles()
    r = find(rows, name)
    proxy = (body.get("proxy") or "").strip()
    if proxy:
        proxy = proxy.split()[0]
        t.parse_proxy(proxy)
        if proxy != r["proxy"]:
            if running(name):
                raise ValueError("先关闭窗口再换代理")
            r["proxy"] = proxy
            ipf = t.DATA / name / "ip.json"
            if ipf.exists():
                ipf.write_text(json.dumps({"ok": None, "stale": True}), encoding="utf-8")
    if "note" in body:
        r["note"] = (body.get("note") or "").strip()[:80]
    if body.get("country"):
        r["country"] = body["country"].strip().upper()[:4]
    t.write_profiles(rows)


def remove(name):
    if running(name):
        raise ValueError("先关闭窗口再删除")
    rows = t.read_profiles()
    find(rows, name)
    t.write_profiles([r for r in rows if r["name"] != name])
    accs = load_accounts()
    if name in accs:
        accs.setdefault("_removed", {})[name + "@" + time.strftime("%Y%m%d%H%M%S")] = accs.pop(name)
        save_accounts(accs)


def tail(name):
    f = t.DATA / name / "last.log"
    if not f.exists():
        return ""
    return "\n".join(f.read_text(encoding="utf-8", errors="replace").splitlines()[-200:])


def apply_front():
    """按设置启动或停止内置节点"""
    fp = t.load_settings().get("front_proxy", "")
    if not core.is_node(fp):
        core.stop()
        return
    if core.EXE.exists():
        try:
            core.start(fp)
        except RuntimeError:
            pass   # 原因在 core.status()["error"] 里, 面板会显示


def _after_download():
    while core.status()["downloading"]:
        time.sleep(0.5)
    with LOCK:
        apply_front()


class Server(ThreadingHTTPServer):
    allow_reuse_address = False   # Windows 上复用地址会让多个面板同时占同一个端口
    daemon_threads = True


VERSION = 8


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _local(self):
        return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self._local():
            return self._send(403, {"error": "forbidden"})
        u = urlsplit(self.path)
        if u.path == "/":
            return self._send(200, (t.ROOT / "panel.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/state":
            return self._send(200, state())
        if u.path == "/api/log":
            return self._send(200, {"log": tail(parse_qs(u.query).get("name", [""])[0])})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._local() or self.headers.get("X-TK") != "1":
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            act, name = urlsplit(self.path).path.rsplit("/", 1)[-1], body.get("name", "")
            with LOCK:
                if act == "quit":
                    self._send(200, {"ok": True})
                    core.stop()
                    threading.Thread(target=SRV.shutdown, daemon=True).start()
                    return
                if act == "settings":
                    fp = (body.get("front_proxy") or "").strip()
                    if core.is_node(fp):
                        core.parse_node(fp)
                    else:
                        t.parse_front(fp)
                    cur = t.load_settings()
                    cur["front_proxy"] = fp
                    t.SETTINGS.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
                    apply_front()
                    return self._send(200, {"ok": True})
                if act == "core_download":
                    core.download()
                    threading.Thread(target=_after_download, daemon=True).start()
                    return self._send(200, {"ok": True})
                if act == "warmup":
                    start(name, "warmup", minutes=body.get("minutes"))
                    return self._send(200, {"ok": True})
                if act == "batch":
                    batch_start(body.get("names") or [], body.get("minutes"), body.get("concurrency"))
                    return self._send(200, {"ok": True})
                if act == "batch_stop":
                    BATCH.update(on=False, queue=[])
                    for n in list(BATCH["active"]):
                        stop(n)
                    BATCH["active"] = []
                    return self._send(200, {"ok": True})
                if act == "account":
                    set_account(name, body)
                    return self._send(200, {"ok": True})
                if act == "secret":
                    return self._send(200, get_secret(name, body.get("field", "")))
                if act == "add":
                    return self._send(200, add_many(body.get("text", ""), body.get("country", "")))
                if act in ("open", "check", "diag", "recon"):
                    start(name, act)
                elif act == "stop":
                    stop(name)
                elif act == "ping":
                    ping(name)
                elif act == "update":
                    update(name, body)
                elif act == "remove":
                    remove(name)
                else:
                    return self._send(404, {"error": "not found"})
            self._send(200, {"ok": True})
        except Exception as e:
            self._send(400, {"error": str(e)})


def main():
    url = "http://127.0.0.1:%d" % PORT
    global SRV
    try:
        srv = SRV = Server(("127.0.0.1", PORT), H)
    except OSError:
        print("面板已经在运行, 直接打开 %s" % url)
        webbrowser.open(url)
        return
    print("tk-farm 面板已启动: %s" % url)
    apply_front()
    threading.Thread(target=batch_tick, daemon=True).start()
    if not os.environ.get("TK_NO_BROWSER"):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        core.stop()


if __name__ == "__main__":
    main()
