"""节点支持：vless / vmess / trojan / ss / hysteria2(hy2) / tuic 分享链接。

浏览器不能直接用这些协议：用官方 sing-box 内核（github.com/SagerNet/sing-box）在本机起一个代理端口，
浏览器连 127.0.0.1:端口。每个账号的浏览器打开时起一个，关掉时停掉。
节点解析移植自 tk-farm（core.py）。内核第一次用到时自动下载到 tools/sing-box/。
"""
import io, json, os, socket, subprocess, time, zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import requests

from . import core
from .core import log

EXE = core.ROOT / "tools" / "sing-box" / "sing-box.exe"
NODE_SCHEMES = ("vless://", "hysteria2://", "hy2://", "vmess://", "trojan://", "ss://", "tuic://")


def is_node(s):
    return (s or "").strip().lower().startswith(NODE_SCHEMES)


def _q(qs, *names, default=""):
    for n in names:
        if qs.get(n):
            return qs[n][0]
    return default


def _b64(s):
    import base64
    s = unquote(s).strip().replace("-", "+").replace("_", "/")
    return base64.b64decode(s + "=" * (-len(s) % 4)).decode("utf-8")


def _tls_from(qs, host, sec):
    """security=tls/reality 的通用 TLS 段"""
    tls = {"enabled": True, "server_name": _q(qs, "sni", "peer", default=_q(qs, "host", default=host))}
    if _q(qs, "allowInsecure", "insecure") in ("1", "true"):
        tls["insecure"] = True
    if _q(qs, "alpn"):
        tls["alpn"] = [a for a in unquote(_q(qs, "alpn")).split(",") if a]
    fp = _q(qs, "fp")
    if fp or sec == "reality":
        tls["utls"] = {"enabled": True, "fingerprint": fp or "chrome"}
    if sec == "reality":
        if not _q(qs, "pbk"):
            raise ValueError("reality 节点缺少 pbk 公钥")
        tls["reality"] = {"enabled": True, "public_key": _q(qs, "pbk"), "short_id": _q(qs, "sid")}
    return tls


def _transport_from(net, path, host, service=""):
    net = (net or "tcp").lower()
    if net == "ws":
        tr = {"type": "ws"}
        if "?ed=" in path:
            path, ed = path.split("?ed=", 1)
            try:
                tr["max_early_data"] = int(ed.split("&")[0])
                tr["early_data_header_name"] = "Sec-WebSocket-Protocol"
            except ValueError:
                pass
        tr["path"] = path or "/"
        if host:
            tr["headers"] = {"Host": host}
        return tr
    if net == "grpc":
        return {"type": "grpc", "service_name": service}
    if net == "httpupgrade":
        tr = {"type": "httpupgrade", "path": path or "/"}
        if host:
            tr["host"] = host
        return tr
    if net in ("http", "h2"):
        tr = {"type": "http", "path": path or "/"}
        if host:
            tr["host"] = [h for h in host.split(",") if h]
        return tr
    if net in ("tcp", "raw", "", "none"):
        return None
    raise ValueError("内核不支持 %s 传输方式 (xhttp/kcp/quic 等), 请换 tcp / ws / grpc / httpupgrade 节点" % net)


def parse_node(link):
    """分享链接 -> (sing-box outbound, 节点名)"""
    link = link.strip()
    u = urlsplit(link)
    kind = u.scheme.lower()
    if kind == "vmess":
        try:
            j = json.loads(_b64(link[8:].split("#")[0]))
        except Exception:
            raise ValueError("vmess 链接解不开 (应为 vmess://base64 格式)")
        if not j.get("add") or not j.get("port") or not j.get("id"):
            raise ValueError("vmess 链接缺少地址、端口或 UUID")
        ob = {"type": "vmess", "tag": "proxy", "server": j["add"], "server_port": int(j["port"]),
              "uuid": j["id"], "security": j.get("scy") or "auto", "alter_id": int(j.get("aid") or 0)}
        if str(j.get("tls", "")).lower() in ("tls", "reality"):
            qs = {"sni": [j.get("sni") or ""], "host": [j.get("host") or ""], "alpn": [j.get("alpn") or ""],
                  "fp": [j.get("fp") or ""], "allowInsecure": [str(j.get("allowInsecure") or "")]}
            ob["tls"] = _tls_from({k: v for k, v in qs.items() if v[0]}, j["add"], j["tls"].lower())
        tr = _transport_from(j.get("net"), j.get("path") or "/", j.get("host") or "", j.get("path") or "")
        if tr:
            ob["transport"] = tr
        return ob, j.get("ps") or j["add"]
    if kind == "ss":
        body = link[5:]
        name = unquote(body.split("#", 1)[1]) if "#" in body else ""
        body = body.split("#", 1)[0]
        if "?" in body:
            body, q = body.split("?", 1)
            if "plugin" in parse_qs(q):
                raise ValueError("带插件 (plugin) 的 ss 节点不支持")
        body = body.rstrip("/")
        if "@" in body:
            userinfo, hostport = body.rsplit("@", 1)
            userinfo = unquote(userinfo)
            if ":" not in userinfo:
                userinfo = _b64(userinfo)
        else:
            dec = _b64(body)
            userinfo, hostport = dec.rsplit("@", 1)
        method, _, pw = userinfo.partition(":")
        host, _, port = hostport.rpartition(":")
        if not (method and pw and host and port.isdigit()):
            raise ValueError("ss 链接格式不对")
        return ({"type": "shadowsocks", "tag": "proxy", "server": host.strip("[]"), "server_port": int(port),
                 "method": method, "password": pw}, name or host)
    name = unquote(u.fragment) or u.hostname or ""
    if not u.hostname:
        raise ValueError("节点链接格式不对")
    try:
        port = u.port
    except ValueError:
        port = None
    qs = parse_qs(u.query)
    if kind == "trojan":
        if not u.username or not port:
            raise ValueError("trojan 链接缺少密码或端口")
        ob = {"type": "trojan", "tag": "proxy", "server": u.hostname, "server_port": port,
              "password": unquote(u.username + (":" + u.password if u.password else ""))}
        sec = _q(qs, "security", default="tls").lower()
        if sec != "none":
            ob["tls"] = _tls_from(qs, u.hostname, sec)
        tr = _transport_from(_q(qs, "type"), unquote(_q(qs, "path", default="/")), unquote(_q(qs, "host")),
                             unquote(_q(qs, "serviceName")))
        if tr:
            ob["transport"] = tr
        return ob, name
    if kind == "tuic":
        if not u.username or not port:
            raise ValueError("tuic 链接缺少 UUID 或端口")
        ob = {"type": "tuic", "tag": "proxy", "server": u.hostname, "server_port": port,
              "uuid": unquote(u.username), "password": unquote(u.password or ""),
              "congestion_control": _q(qs, "congestion_control", default="bbr"),
              "tls": {"enabled": True, "server_name": _q(qs, "sni", default=u.hostname),
                      "alpn": [a for a in unquote(_q(qs, "alpn", default="h3")).split(",") if a]}}
        if _q(qs, "allow_insecure", "insecure", "allowInsecure") in ("1", "true"):
            ob["tls"]["insecure"] = True
        if _q(qs, "udp_relay_mode"):
            ob["udp_relay_mode"] = _q(qs, "udp_relay_mode")
        return ob, name
    if kind == "vless":
        if not u.username or not port:
            raise ValueError("vless 链接缺少 UUID 或端口")
        ob = {"type": "vless", "tag": "proxy", "server": u.hostname, "server_port": port,
              "uuid": unquote(u.username)}
        flow = _q(qs, "flow")
        if flow:
            ob["flow"] = flow
        sec = _q(qs, "security", default="none").lower()
        if sec in ("tls", "reality"):
            ob["tls"] = _tls_from(qs, u.hostname, sec)
        tr = _transport_from(_q(qs, "type", default="tcp"), unquote(_q(qs, "path", default="/")),
                             unquote(_q(qs, "host")), unquote(_q(qs, "serviceName", default="")))
        if tr:
            ob["transport"] = tr
        return ob, name
    if kind in ("hysteria2", "hy2"):
        pw = unquote(u.username or "")
        if u.password:
            pw += ":" + unquote(u.password)
        if not pw:
            raise ValueError("hysteria2 链接缺少密码")
        ob = {"type": "hysteria2", "tag": "proxy", "server": u.hostname, "password": pw,
              "tls": {"enabled": True, "server_name": _q(qs, "sni", "peer", default=u.hostname)}}
        if _q(qs, "insecure", "allowInsecure") in ("1", "true"):
            ob["tls"]["insecure"] = True
        mport = unquote(_q(qs, "mport"))
        if mport:
            ob["server_ports"] = [p.strip().replace("-", ":") for p in mport.split(",") if p.strip()]
        if port:
            ob["server_port"] = port
        elif not mport:
            ob["server_port"] = 443
        if _q(qs, "obfs") and _q(qs, "obfs") != "none":
            ob["obfs"] = {"type": _q(qs, "obfs"), "password": unquote(_q(qs, "obfs-password"))}
        return ob, name
    raise ValueError("只支持 vless / vmess / trojan / ss / hysteria2 (hy2) / tuic 节点链接")


def node_summary(link):
    """给面板显示用: 协议 + 服务器:端口 (不含密码)"""
    ob, name = parse_node(link)
    return "%s %s:%s" % (ob["type"].replace("shadowsocks", "ss"), ob["server"],
                         ob.get("server_port") or (ob.get("server_ports") or ["?"])[0])


def outbound_for(url, tag="proxy"):
    """节点链接或 socks5/http 地址 -> sing-box outbound"""
    url = (url or "").strip()
    if is_node(url):
        ob, _ = parse_node(url)
    else:
        u = urlsplit(url if "://" in url else "socks5://" + url)
        if not u.hostname or not u.port:
            raise ValueError("代理地址格式不对")
        ob = {"type": "http" if u.scheme.lower().startswith("http") else "socks",
              "server": u.hostname, "server_port": u.port}
        if u.username:
            ob["username"] = unquote(u.username)
            ob["password"] = unquote(u.password or "")
    ob["tag"] = tag
    return ob


def front_outbound(front):
    """前置中转（设置里的 proxy_front）-> sing-box outbound, tag=front。支持节点链接和 socks5/http 地址"""
    front = (front or "").strip()
    return outbound_for(front, "front") if front else None


def tcp_reachable(link, timeout=4):
    """TCP 类节点 (vless/vmess/trojan/ss) 先试能不能直连到服务器; UDP 类 (hy2/tuic) 测不了, 返回 None"""
    ob, _ = parse_node(link)
    if ob["type"] in ("hysteria2", "tuic") or not ob.get("server_port"):
        return None
    try:
        socket.create_connection((ob["server"], ob["server_port"]), timeout=timeout).close()
        return True
    except OSError:
        return False



def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _config(ob, port, modern=True):
    cfg = {"log": {"level": "warn"},
           "inbounds": [{"type": "mixed", "tag": "in", "listen": "127.0.0.1", "listen_port": port}],
           "outbounds": [ob], "route": {"final": "proxy"}}
    if modern:
        cfg["dns"] = {"servers": [{"type": "local", "tag": "local"}]}
        cfg["route"]["default_domain_resolver"] = "local"
    return cfg


def _flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _kill(pid):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=_flags())
        else:
            os.kill(pid, 15)
    except Exception:
        pass


def ensure_core():
    """没有内核就从 sing-box 官方 GitHub 发布页下载 Windows 版（不走 GitHub API，避免限流）"""
    if EXE.exists():
        return EXE
    log("第一次用节点：下载 sing-box 内核（官方 GitHub 发布页，约 15MB）…")
    r = requests.get("https://github.com/SagerNet/sing-box/releases/latest", allow_redirects=True, timeout=30,
                     headers={"User-Agent": "TK-Autopilot"})
    tag = r.url.rstrip("/").rsplit("/", 1)[-1]          # .../releases/tag/v1.x.y
    if not tag.startswith("v"):
        raise RuntimeError("没找到 sing-box 最新版本号")
    ver = tag[1:]
    url = f"https://github.com/SagerNet/sing-box/releases/download/{tag}/sing-box-{ver}-windows-amd64.zip"
    z = requests.get(url, timeout=180, headers={"User-Agent": "TK-Autopilot"})
    z.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        member = next(n for n in zf.namelist() if n.endswith("sing-box.exe"))
        EXE.parent.mkdir(parents=True, exist_ok=True)
        EXE.write_bytes(zf.read(member))
    (EXE.parent / "version.txt").write_text(tag, encoding="utf-8")
    log(f"sing-box 内核已下载：{tag}")
    return EXE


def start_node(link, workdir, front=None):
    """起一个 sing-box，返回 (进程, 本机端口)。用完调 stop_node。
    front：前置中转（节点链接或 socks5/http），给了就让这条线路先经前置再出去"""
    ob = outbound_for(link)
    fob = front_outbound(front) if front else None
    if fob:
        ob["detour"] = "front"
    exe = ensure_core()
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    cfg_file = workdir / "node.json"
    for modern in (True, False):
        conf = _config(ob, port, modern)
        if fob:
            conf["outbounds"].append(fob)
        cfg_file.write_text(json.dumps(conf, indent=1), encoding="utf-8")
        chk = subprocess.run([str(exe), "check", "-c", str(cfg_file)], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", creationflags=_flags())
        if chk.returncode == 0:
            break
    else:
        raise RuntimeError("内核不接受这个节点：" + (chk.stderr or chk.stdout).strip()[-300:])
    logf = open(workdir / "node.log", "w", encoding="utf-8")
    proc = subprocess.Popen([str(exe), "run", "-c", str(cfg_file)], cwd=str(workdir), stdout=logf,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=_flags())
    for _ in range(40):
        if proc.poll() is not None:
            break
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
            return proc, port
        except OSError:
            time.sleep(0.25)
    _kill(proc.pid)
    t = (workdir / "node.log").read_text(encoding="utf-8", errors="replace").strip()[-300:]
    raise RuntimeError("节点内核没能启动：" + (t or "没有输出"))


def stop_node(proc):
    try:
        if proc and proc.poll() is None:
            _kill(proc.pid)
    except Exception:
        pass


def socks_auth(url):
    """带用户名密码的 socks5：Chromium 不支持，也经本机 sing-box 转一下"""
    u = urlsplit(url or "")
    return u.scheme.lower().startswith("socks") and bool(u.username)


@contextmanager
def local_proxy(url, tag="tmp", front=None):
    """普通代理（不走前置）原样返回；节点链接或要走前置的线路起 sing-box，返回 http://127.0.0.1:端口，退出时停掉"""
    if not url or (not is_node(url) and not front and not socks_auth(url)):
        yield url
        return
    proc, port = start_node(url, core.DATA / "nodes" / tag, front)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        stop_node(proc)
