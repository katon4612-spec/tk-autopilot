# -*- coding: utf-8 -*-
"""内置前置节点: 用 sing-box 把 vless:// 或 hysteria2:// 分享链接变成本机 socks 端口"""
import io
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
CORE_DIR = ROOT / "core"
EXE = CORE_DIR / ("sing-box.exe" if os.name == "nt" else "sing-box")
RUNTIME = CORE_DIR / "runtime.json"
SOURCE = "github.com/SagerNet/sing-box 官方发布页"
NODE_SCHEMES = ("vless://", "hysteria2://", "hy2://", "vmess://", "trojan://", "ss://", "tuic://")

_state = {"proc": None, "port": None, "error": None, "downloading": False, "progress": 0, "name": ""}
_lock = threading.RLock()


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


def front_outbound(front):
    """前置 (设置里的 front_proxy) -> sing-box outbound, tag=front。支持节点链接和 socks5/http 地址"""
    front = (front or "").strip()
    if not front:
        return None
    if is_node(front):
        ob, _ = parse_node(front)
    else:
        u = urlsplit(front if "://" in front else "socks5://" + front)
        if not u.hostname or not u.port:
            raise ValueError("前置代理格式不对")
        ob = {"type": "http" if u.scheme.lower().startswith("http") else "socks",
              "server": u.hostname, "server_port": u.port}
        if u.username:
            ob["username"] = unquote(u.username)
            ob["password"] = unquote(u.password or "")
    ob["tag"] = "front"
    return ob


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


def start_env_node(link, workdir, front=None):
    """给单个环境起一个独立的 sing-box, 返回 (进程, 本机 socks 端口)。环境关闭时要调 stop_env_node。
    front: 前置 (节点链接或 socks5/http 地址), 给了就让节点经前置中转"""
    ob, _ = parse_node(link)
    fob = front_outbound(front) if front else None
    if fob:
        ob["detour"] = "front"
    if not EXE.exists():
        raise RuntimeError("还没有下载 sing-box 内核 (在 tk-farm 面板「设置」里下载)")
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    pidf = workdir / "node.pid"
    if pidf.exists():                      # 上次异常退出留下的内核
        try:
            _kill(int(pidf.read_text().strip()))
        except Exception:
            pass
    port = _free_port()
    cfg_file = workdir / "node.json"
    for modern in (True, False):
        cfg = _config(ob, port, modern)
        if fob:
            cfg["outbounds"].append(fob)
        cfg_file.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
        chk = subprocess.run([str(EXE), "check", "-c", str(cfg_file)], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", creationflags=_flags())
        if chk.returncode == 0:
            break
    else:
        raise RuntimeError("内核不接受这个节点: " + (chk.stderr or chk.stdout).strip()[-300:])
    log = open(workdir / "node.log", "w", encoding="utf-8")
    proc = subprocess.Popen([str(EXE), "run", "-c", str(cfg_file)], cwd=str(workdir), stdout=log,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=_flags())
    for _ in range(40):
        if proc.poll() is not None:
            break
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
            pidf.write_text(str(proc.pid))
            return proc, port
        except OSError:
            time.sleep(0.25)
    _kill(proc.pid)
    tail = (workdir / "node.log").read_text(encoding="utf-8", errors="replace").strip()[-300:]
    raise RuntimeError("节点内核没能启动: " + (tail or "没有输出"))


def stop_env_node(proc, workdir=None):
    try:
        if proc and proc.poll() is None:
            _kill(proc.pid)
    except Exception:
        pass
    if workdir:
        try:
            (Path(workdir) / "node.pid").unlink()
        except Exception:
            pass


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


def stop():
    with _lock:
        p = _state["proc"]
        if p and p.poll() is None:
            _kill(p.pid)
        elif RUNTIME.exists():   # 上次面板异常退出留下的内核
            try:
                _kill(json.loads(RUNTIME.read_text(encoding="utf-8"))["pid"])
            except Exception:
                pass
        _state.update(proc=None, port=None)
        try:
            RUNTIME.write_text("{}", encoding="utf-8")
        except Exception:
            pass


def start(link):
    """启动内核, 成功返回本地端口; 失败抛 RuntimeError(原因)"""
    with _lock:
        stop()
        _state["error"] = None
        try:
            ob, name = parse_node(link)
            _state["name"] = name
            if not EXE.exists():
                raise RuntimeError("还没有下载内核")
            port = _free_port()
            cfg_file = CORE_DIR / "config.json"
            for modern in (True, False):
                cfg_file.write_text(json.dumps(_config(ob, port, modern), indent=1), encoding="utf-8")
                chk = subprocess.run([str(EXE), "check", "-c", str(cfg_file)], capture_output=True,
                                     text=True, encoding="utf-8", errors="replace", creationflags=_flags())
                if chk.returncode == 0:
                    break
            else:
                raise RuntimeError("内核不接受这个节点配置: " + (chk.stderr or chk.stdout).strip()[-300:])
            log = open(CORE_DIR / "core.log", "w", encoding="utf-8")
            proc = subprocess.Popen([str(EXE), "run", "-c", str(cfg_file)], cwd=str(CORE_DIR), stdout=log,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=_flags())
            for _ in range(40):
                if proc.poll() is not None:
                    break
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
                    _state.update(proc=proc, port=port)
                    RUNTIME.write_text(json.dumps({"port": port, "pid": proc.pid}), encoding="utf-8")
                    return port
                except OSError:
                    time.sleep(0.25)
            _kill(proc.pid)
            tail = (CORE_DIR / "core.log").read_text(encoding="utf-8", errors="replace").strip()[-300:]
            raise RuntimeError("内核没能启动: " + (tail or "没有输出"))
        except (ValueError, RuntimeError) as e:
            _state["error"] = str(e)
            raise RuntimeError(str(e))


def download():
    """后台下载 sing-box 官方 Windows 版 (走系统代理), 进度写进 status()"""
    with _lock:
        if _state["downloading"]:
            return
        _state.update(downloading=True, progress=0, error=None)

    def work():
        try:
            CORE_DIR.mkdir(exist_ok=True)
            req = urllib.request.Request("https://api.github.com/repos/SagerNet/sing-box/releases/latest",
                                         headers={"User-Agent": "tk-farm", "Accept": "application/vnd.github+json"})
            rel = json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
            want = "windows-amd64.zip" if os.name == "nt" else "linux-amd64.tar.gz"
            asset = next((a for a in rel.get("assets", [])
                          if a["name"].endswith(want) and "legacy" not in a["name"]), None)
            if not asset:
                raise RuntimeError("发布页里没找到 Windows 版内核")
            r = urllib.request.urlopen(urllib.request.Request(asset["browser_download_url"],
                                                              headers={"User-Agent": "tk-farm"}), timeout=60)
            total = int(r.headers.get("Content-Length") or asset.get("size") or 0)
            buf = io.BytesIO()
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                buf.write(chunk)
                if total:
                    _state["progress"] = int(buf.tell() * 100 / total)
            with zipfile.ZipFile(buf) as z:
                member = next(n for n in z.namelist() if n.endswith("sing-box.exe"))
                EXE.write_bytes(z.read(member))
            (CORE_DIR / "version.txt").write_text(rel.get("tag_name", ""), encoding="utf-8")
        except Exception as e:
            _state["error"] = "内核下载失败: %s" % e
        finally:
            _state["downloading"] = False

    threading.Thread(target=work, daemon=True).start()


def status():
    p = _state["proc"]
    running = bool(p and p.poll() is None)
    ver = ""
    try:
        ver = (CORE_DIR / "version.txt").read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return {"installed": EXE.exists(), "running": running, "port": _state["port"] if running else None,
            "error": _state["error"], "downloading": _state["downloading"], "progress": _state["progress"],
            "name": _state["name"], "version": ver, "source": SOURCE}
