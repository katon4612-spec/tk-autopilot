"""网页面板：http://127.0.0.1:8767 （只监听本机）"""
import json, mimetypes, os, pathlib, re, shutil, subprocess, sys, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote

from . import core, materials, publisher, scheduler, browsers, editor

PORT = int(os.environ.get("AUTOPILOT_PORT") or 8767)
WEB = core.ROOT / "web"
THUMBS = core.DATA / "thumbs"
THUMBS.mkdir(parents=True, exist_ok=True)
RUN_LOG = core.LOGS / "panel_run.log"
TASKS = {"collect", "download", "analyze", "make", "daily", "publish", "check", "login", "variants", "music"}


def safe_name(f):
    f = os.path.basename(f or "")
    if not f or f.startswith("."):
        raise ValueError("文件名不对")
    return f


def py_for(args, cfg):
    """发布/检查 tk-farm 账号要用 tk-farm 的 Python"""
    if args[0] in ("publish", "check", "daily"):
        names = {args[1]} if args[0] == "check" and len(args) > 1 and args[1] != "--all" else None
        if args[0] == "check" and "--all" in args:      # 全部账号：有一个用 tk-farm 就用 tk-farm 的 Python
            if any(a.get("backend") == "tkfarm" for a in cfg.get("accounts", [])):
                return browsers.farm_python(cfg) or sys.executable
            return sys.executable
        for a in cfg.get("accounts", []):
            if a.get("backend") == "tkfarm" and (names is None and a.get("enabled") or names and a["name"] in names):
                return browsers.farm_python(cfg) or sys.executable
    return sys.executable


def spawn(args, desc):
    if args[0] not in TASKS:
        raise ValueError("不支持的任务")
    if args[0] != "login" and core.running_info():
        raise RuntimeError("已有任务在运行，等它结束")
    cfg = core.load_cfg()
    with open(RUN_LOG, "a", encoding="utf-8") as f:
        f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {desc} =====\n")
    f = open(RUN_LOG, "a", encoding="utf-8")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"}
    t = core.current_topic()          # 面板正在看的题材
    full = (["--topic", t] if t and args[0] not in ("publish", "check", "login") else []) + args
    subprocess.Popen([py_for(args, cfg), "-m", "autopilot", *full], cwd=str(core.ROOT), stdout=f, stderr=subprocess.STDOUT,
                     stdin=subprocess.DEVNULL, creationflags=core.NOWIN, env=env)
    time.sleep(1.2)
    return desc + "：已开始，下面看日志"


def log_tail(n=80):
    try:
        return RUN_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except FileNotFoundError:
        return []


VIDEO_OUT_EXT = (".mp4", ".mov")


def out_videos(cfg):
    return [p for p in core.output_dir(cfg).iterdir() if p.suffix.lower() in VIDEO_OUT_EXT and p.is_file()]


def list_videos(cfg):
    q = publisher.load_queue()
    queued = {it["file"]: it["status"] for it in q}
    owner = {it["file"]: it.get("account") or "" for it in q}
    env = {a["name"]: a.get("profile") or "" for a in cfg.get("accounts", [])}
    out = []
    for p in sorted(out_videos(cfg), key=lambda p: p.stat().st_mtime, reverse=True):
        st = p.stat()
        out.append({"file": p.name, "size": st.st_size, "mtime": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)),
                    "queued": p.name in queued, "status": queued.get(p.name),
                    "account": owner.get(p.name, ""), "env": env.get(owner.get(p.name, ""), ""),
                    "sheet": (editor.PLANS / f"{p.stem}.jpg").exists()})
    return out


def thumb(src, out, w, ss):
    cfg = core.load_cfg()
    if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
        ff = core.tool(cfg, "ffmpeg")
        core.run([ff, "-v", "error", "-y", "-ss", str(ss), "-i", str(src), "-frames:v", "1", "-vf", f"scale={w}:-2", "-q:v", "4", str(out)])
        if not out.exists():
            core.run([ff, "-v", "error", "-y", "-i", str(src), "-frames:v", "1", "-vf", f"scale={w}:-2", "-q:v", "4", str(out)])
    return out


def settings_view(cfg):
    music = [p.name for p in core.music_dir(cfg).iterdir() if p.suffix.lower() in editor.AUDIO_EXT]
    preset = core.load_preset(cfg)
    rc = core.load_cfg(raw=True)
    return {"preset": cfg.get("preset"), "presets": core.list_presets(), "preset_title": preset.get("title", ""),
            "templates": list((preset.get("templates") or {}).keys()), "music": music,
            # 「文件夹」设置属于默认题材，按原始配置显示
            "paths": {"materials_dir": str(core.materials_dir(rc)), "output_dir": str(core.output_dir(rc)),
                      "music_dir": str(core.music_dir(rc)), "links_dir": str(core.links_dir(rc))},
            "raw_paths": rc.get("paths") or {}, "topic_dir": str(core.tdata()), "collect": cfg.get("collect") or {}, "edit": cfg.get("edit") or {},
            "pipeline": cfg.get("pipeline") or {}, "tkfarm_dir": cfg.get("tkfarm_dir", ""), "data_dir": str(core.DATA),
            "rules": preset.get("rules") or [], "topic": core.active_topic(), "default_topic": cfg["default_preset"],
            "raw_preset": core.read_json(core.CFG_FILE, {}).get("preset") or cfg["default_preset"], "variants": cfg.get("variants") or {},
            "music_fetch": cfg.get("music_fetch") or {}, "proxy_front": rc.get("proxy_front") or {},
            "compress": cfg.get("compress") or {}}


def last_report():
    rep = core.tdata() / "reports"
    files = sorted(rep.glob("collect_*.md")) if rep.exists() else []
    return files[-1].read_text(encoding="utf-8")[:4000] if files else ""


TOPIC_KEYS = ("title", "file_prefix", "collect", "look", "captions", "caption_parts", "pinned_comments", "music_keywords", "rules")


def topics_list(c):
    out = []
    for n in core.list_presets():
        f = core.preset_file(n)
        pr = core.read_json(f, {})
        out.append({"name": n, "title": pr.get("title", ""), "default": n == c["default_preset"],
                    "builtin": (core.ROOT / "presets" / f"{n}.json").exists(), "custom": f.parent == core.DATA / "presets",
                    "accounts": [a["name"] for a in c.get("accounts", []) if core.account_topic(c, a) == n]})
    return out


def topic_api(path, body):
    c = core.load_cfg(raw=True)
    if path == "/api/topics":
        return {"topics": topics_list(c), "current": core.active_topic(), "default": c["default_preset"]}
    name = core.valid_topic(body.get("name"))
    if path == "/api/topic/get":
        f = core.preset_file(name)
        if not f:
            raise ValueError("没有这个题材")
        return core.read_json(f, {})
    if path == "/api/topic/new":
        r = core.new_topic(name, body.get("from") or None, (body.get("title") or "").strip())
        return {**r, "msg": f"已新建题材 {name}"}
    if path == "/api/topic/save":
        f = core.preset_file(name)
        if not f:
            raise ValueError("没有这个题材")
        data = core.read_json(f, {})
        new = body.get("data") or {}
        for k in TOPIC_KEYS:
            if k in new:
                data[k] = {**(data.get(k) or {}), **new[k]} if isinstance(new[k], dict) and isinstance(data.get(k), dict) else new[k]
        core.save_preset(name, data)
        return {"msg": "题材已保存（存在 data/presets/，代码更新不会覆盖）"}
    if path == "/api/topic/delete":
        if name == c["default_preset"]:
            raise ValueError("默认题材不能删")
        if any(core.account_topic(c, a) == name for a in c.get("accounts", [])):
            raise ValueError("还有账号绑定这个题材，先在账号管理里改掉")
        f = core.DATA / "presets" / f"{name}.json"
        if not f.exists() or (core.ROOT / "presets" / f"{name}.json").exists():
            raise ValueError("软件自带的题材不能删")
        f.unlink()
        return {"msg": f"已删除题材 {name}（它的素材文件夹 data/topics/{name} 还在，需要的话自己删）"}
    raise ValueError("未知操作")


def music_dirs(c):
    from . import variants
    return {"fixed": core.music_dir(c), "lib": variants.music_folder(c)}


def music_api(path, body, c):
    """音乐库：fixed = 题材的固定配乐（剪辑优先用）；lib = 免版权曲库（配乐裂变用，固定配乐为空时剪辑也从这里挑 CC0 的）"""
    from . import music
    d = music_dirs(c)
    if path == "/api/music":
        credits = music.load_credits(c)
        used = core.read_json(core.tdata() / "music_used.json", {})
        songs = lambda k: sorted((p for p in d[k].iterdir() if p.suffix.lower() in editor.AUDIO_EXT), key=lambda p: p.name)
        lib = []
        for p in songs("lib"):
            cr = credits.get(p.name) or {}
            lib.append({"name": p.name, "size": p.stat().st_size, "title": cr.get("title") or p.stem, "creator": cr.get("creator", ""),
                        "license": cr.get("license", ""), "url": cr.get("foreign_landing_url", ""), "source": cr.get("source", ""),
                        "need_credit": cr.get("license") in music.NEED_CREDIT, "used": len(used.get(p.name) or [])})
        pr = core.load_preset(c)
        return {"fixed": [{"name": p.name, "size": p.stat().st_size} for p in songs("fixed")], "lib": lib,
                "fixed_dir": str(d["fixed"]), "lib_dir": str(d["lib"]), "topic_title": pr.get("title", ""),
                "keywords": pr.get("music_keywords") or (c.get("music_fetch") or {}).get("keywords", ""),
                "jamendo": bool((c.get("music_fetch") or {}).get("jamendo_client_id"))}
    name = safe_name(body.get("name"))
    if path == "/api/music/fix":
        src = d["lib"] / name
        if not src.exists():
            raise ValueError("曲库里没有这首歌")
        shutil.copy2(src, d["fixed"] / name)
        return {"msg": "已设为固定配乐：以后剪辑都用固定配乐里的歌（有多首就随机挑）"}
    if path == "/api/music/delete":
        where = body.get("where")
        if where not in d:
            raise ValueError("位置不对")
        f = d[where] / name
        for i in range(6):                 # 刚试听过的歌可能还被占着，等一下再删
            try:
                if f.exists():
                    f.unlink()
                break
            except PermissionError:
                if i == 5:
                    raise ValueError("这首歌正在被使用（试听或剪辑中），停一下再删")
                time.sleep(0.5)
        if where == "lib":
            cr = music.load_credits(c)
            if cr.pop(name, None) is not None:
                core.write_json(music.credits_path(c), cr)
        return {"msg": "已删除"}
    raise ValueError("未知接口")


def spread_to_accounts(c, files):
    """选中的成片平均分给账号：只分给启用的、绑定当前题材的账号（没有就用全部启用的），
    每条给当前待发最少的那个账号，文案按各账号的语言自动配"""
    from . import pipeline
    en = [a for a in c["accounts"] if a.get("enabled")] or list(c["accounts"])
    if not en:
        raise ValueError("先在「账号管理」里新建账号")
    t = core.active_topic()
    accs = [a for a in en if core.account_topic(c, a) == t] or en
    q = publisher.load_queue()
    have = {it["file"] for it in q}
    load = {a["name"]: sum(1 for it in q if it.get("account") == a["name"] and it.get("status") in ("pending", "dry-ok", "failed"))
            for a in accs}
    got, skip = {}, 0
    for f in files:
        if f in have:
            skip += 1
            continue
        name = min(accs, key=lambda a: load[a["name"]])["name"]       # 待发最少的账号（一样多就按列表顺序）
        cap, pin = pipeline.caption_for_account(c, name, load[name])
        if publisher.add_to_queue([f], name, cap, pin):
            load[name] += 1
            got[name] = got.get(name, 0) + 1
    msg = f"已平均分给 {len(got)} 个账号：" + "、".join(f"{k} {v} 条" for k, v in got.items()) if got else "没有新加入的"
    return msg + (f"（{skip} 条已在队列里，跳过）" if skip else "")


def proxy_api(path, body, c):
    from . import proxies
    if path == "/api/proxies":
        use = proxies.usage(c)
        win = {}          # tk-farm 窗口（环境）用的线路：环境名（账号名）
        try:
            who = {a.get("profile"): a["name"] for a in c.get("accounts", []) if a.get("backend") == "tkfarm" and a.get("profile")}
            for e in browsers.tkfarm_envs(c):
                if e.get("ip_id"):
                    win.setdefault(e["ip_id"], []).append(e["name"] + (f"（{who[e['name']]}）" if e["name"] in who else ""))
        except Exception:
            pass
        return {"items": [{"id": p["id"], "name": p.get("name", ""), "addr": proxies.mask(p["url"]), "note": p.get("note", ""),
                           "check": p.get("check") or {}, "used_by": use.get(p["id"], []), "windows": win.get(p["id"], []), "warn": proxies.warnings(p["url"])}
                          for p in proxies.load()]}
    if path == "/api/proxies/add":
        r = proxies.add_lines(body.get("text", ""), body.get("scheme") or "auto")
        if body.get("check") and r["ids"]:
            proxies.check(r["ids"])
        return {"msg": f"加了 {r['added']} 条" + (f"，{len(r['bad'])} 行认不出：{'；'.join(r['bad'][:3])}" if r["bad"] else ""), **r}
    if path == "/api/proxies/update":
        items = proxies.load()
        p = next((x for x in items if x["id"] == body.get("id")), None)
        if not p:
            raise ValueError("没有这条 IP")
        old = p["url"]
        if body.get("url"):
            u = proxies.normalize(body["url"])
            if not u:
                raise ValueError("代理地址格式认不出")
            if u != p["url"]:
                p["url"], p["check"] = u, {}
        if body.get("scheme") in ("http", "socks5", "auto") and not proxies.nodes.is_node(p["url"]):
            sch = body["scheme"]
            if sch == "auto":
                pu = proxies.urlsplit(p["url"])
                sch = proxies.detect_scheme(pu.hostname, pu.port)
                if not sch:
                    raise ValueError("连不上这个 IP 和端口，识别不了协议")
            u = proxies.set_scheme(p["url"], sch)
            if u != p["url"]:
                p["url"], p["check"] = u, {}
        for k in ("name", "note"):
            if k in body:
                p[k] = str(body[k]).strip()[:60]
        proxies.save(items)
        moved = browsers.tkfarm_replace_proxy(c, old, p["url"]) if p["url"] != old else []
        if moved:
            core.log(f"IP「{p['name']}」改了地址，tk-farm 环境 {'、'.join(moved)} 已同步")
        return {"msg": "已保存"}
    if path == "/api/proxies/delete":
        ids = set(body.get("ids") or [])
        use = proxies.usage(c)
        busy = [f"{proxies.get(i)['name']}（{'、'.join(use[i])}）" for i in ids if use.get(i)]
        if busy:
            raise ValueError("这些 IP 还有账号在用，先在账号里换掉：" + "；".join(busy))
        proxies.save([p for p in proxies.load() if p["id"] not in ids])
        return {"msg": "已删除"}
    if path == "/api/tkfarm/add_env":
        url, cc = (body.get("proxy") or "").strip(), body.get("country") or ""
        if body.get("proxy_id"):
            p = proxies.get(body["proxy_id"])
            if not p:
                raise ValueError("IP 库里没有这条")
            url, cc = p["url"], cc or (p.get("check") or {}).get("cc") or ""
        if not url:
            raise ValueError("先选一条 IP 或填代理")
        if url == "direct" and not cc:                 # 本机直连：按这台电脑自己的出口 IP 定国家
            try:
                import requests
                ss = requests.Session()
                ss.trust_env = False                 # 不走系统代理，和 tk-farm 直连看到的一样
                cc = ss.get("http://ip-api.com/json/?fields=countryCode", timeout=10).json().get("countryCode") or ""
            except Exception:
                cc = ""
        name = browsers.tkfarm_add_env(c, url, cc, (body.get("note") or "").strip())
        return {"msg": f"已在 tk-farm 新建环境 {name}（独立窗口，已选上）",
                "name": name, "envs": browsers.tkfarm_envs(c)}
    if path == "/api/proxies/check_front":
        r = proxies.check_front()
        if r.get("ok"):
            return {"msg": f"前置能用：出口 {r.get('ip')} · {r.get('country', '')} · {r.get('ms')} ms", "check": r}
        raise ValueError("前置连不上：" + (r.get("error") or ""))
    if path == "/api/proxies/check":
        r = proxies.check(body.get("ids") or None)
        return {"msg": f"检测完成：{r['ok']}/{r['checked']} 条能用"}
    raise ValueError("未知接口")


def api(path, body):
    if path.startswith(("/api/proxies", "/api/tkfarm/")):
        return proxy_api(path, body, core.load_cfg(raw=True))
    if path.startswith("/api/topic"):
        return topic_api(path, body)
    if path.startswith("/api/music"):
        return music_api(path, body, core.load_cfg())
    c = core.load_cfg()
    if path == "/api/state":
        return {"accounts": c["accounts"], "templates": c.get("caption_templates", []) if core.is_default_topic()
                else core.load_preset(c).get("captions", []),
                "templates_i18n": {k: v.get("captions") or [] for k, v in (core.load_preset(c).get("i18n") or {}).items()}, "topic": core.active_topic(), "default_topic": c["default_preset"],
                "topics": [{"name": n, "title": core.read_json(core.preset_file(n), {}).get("title", "")} for n in core.list_presets()], "queue": publisher.load_queue(),
                "running": core.running_info(), "accounts_state": core.read_json(core.LOGS / "accounts_state.json", {}),
                "envs": browsers.tkfarm_envs(c), "tkfarm": str(browsers.farm_dir(c)) if (browsers.farm_dir(c) / "tkfarm.py").exists() else "", "log": log_tail(), "alerts": core.read_json(core.ALERTS, []),
                "videos_dir": str(core.output_dir(c))}
    if path == "/api/overview":
        mats = materials.scan(c)
        links = sorted(core.links_dir(c).glob("20*.txt"))
        return {"materials": len(mats), "analyzed": sum(m["analyzed"] for m in mats),
                "hd": sum(1 for m in mats if min(m["w"], m["h"]) >= 1080),
                "usable": len(editor.candidates(c)), "videos": len(out_videos(c)),
                "links_today": len((core.links_dir(c) / f"{core.today()}.txt").read_text(encoding="utf-8").split())
                if (core.links_dir(c) / f"{core.today()}.txt").exists() else 0,
                "last_links": links[-1].name if links else "", "ig_login": (core.DATA / "browser" / "instagram").exists(),
                "report": last_report(), "settings": settings_view(c), "schedule": scheduler.state()}
    if path == "/api/settings/save":
        c = core.load_cfg(raw=True)
        for k in ("collect", "edit", "pipeline", "paths", "variants", "music_fetch", "proxy_front", "compress"):
            if isinstance(body.get(k), dict):
                c[k] = {**(c.get(k) or {}), **body[k]}
        if body.get("preset"):
            if body["preset"] not in core.list_presets():
                raise ValueError("没有这个题材预设")
            c["preset"] = body["preset"]
        if "tkfarm_dir" in body:
            c["tkfarm_dir"] = str(body["tkfarm_dir"]).strip()
        core.save_cfg(c)
        return {"msg": "设置已保存"}
    if path == "/api/variants/info":
        from . import variants, music
        d = variants.music_folder(c)
        songs = [p.name for p in sorted(d.iterdir()) if p.suffix.lower() in editor.AUDIO_EXT]
        return {"dir": str(d), "songs": songs, "accounts": [a["name"] for a in core.topic_accounts(c)],
                "skip_intro": (c.get("variants") or {}).get("skip_intro", 0),
                "keywords": core.load_preset(c).get("music_keywords") or (c.get("music_fetch") or {}).get("keywords", "happy ukulele, cute, playful, upbeat"),
                "credited": sum(1 for v in music.load_credits(c).values() if v.get("license") in music.NEED_CREDIT)}
    if path == "/api/materials":
        return {"items": materials.scan(c), "dir": str(core.materials_dir(c))}
    if path == "/api/materials/delete":
        gone = materials.delete(body.get("codes") or [], c)
        if not gone:
            raise ValueError("没找到要删的素材文件（可能已经删掉了）")
        return {"msg": f"已删除 {len(gone)} 个素材（在回收站里，误删可以恢复；下载过的链接不会再重新下载）"}
    if path == "/api/materials/mark":
        materials.set_mark(body.get("codes") or [], body.get("mark") or "", body.get("used_in"))
        return {"msg": "已标记"}
    if path == "/api/stats":
        return {"history": core.read_json(core.LOGS / "stats_history.json", {})}
    if path == "/api/alerts/clear":
        ids = set(body.get("ids") or [])
        core.write_json(core.ALERTS, [x for x in core.read_json(core.ALERTS, []) if ids and x.get("id") not in ids])
        return {"msg": "已清除提醒"}
    if path == "/api/videos":
        return list_videos(c)
    if path == "/api/schedule/get":
        return {**scheduler.state(), "tiktok": c.get("tiktok_schedule") or {"enabled": False, "time": "19:00"}}
    if path == "/api/tiktok_schedule/set":
        import re
        t = str(body.get("time") or "19:00")
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
            raise ValueError("时间格式要像 19:00")
        h, m = t.split(":")
        t = f"{h}:{int(m) - int(m) % 5:02d}"
        c = core.load_cfg(raw=True)
        c["tiktok_schedule"] = {"enabled": bool(body.get("enabled")), "time": t}
        core.save_cfg(c)
        return {"msg": f"TikTok 定时发布：{'开启，账号当地时间 ' + t if body.get('enabled') else '关闭（发布即公开）'}"}
    if path == "/api/schedule/set":
        return {"msg": scheduler.set_daily(body.get("time", ""), bool(body.get("enabled")))}
    if path == "/api/queue/add":
        files = [safe_name(f) for f in body.get("files", [])]
        if body.get("account") == "__spread__":
            return {"msg": spread_to_accounts(c, files)}
        acc = body.get("account") or (c["accounts"][0]["name"] if c["accounts"] else "")
        if not acc:
            raise ValueError("先在「账号管理」里新建账号")
        if body.get("caption"):
            return {"msg": f"加入队列 {publisher.add_to_queue(files, acc, body['caption'])} 条"}
        from . import pipeline        # 没写文案：按账号的题材和文案语言自动配一条（之后可以在队列里改）
        n = 0
        for k, f in enumerate(files):
            cap, pin = pipeline.caption_for_account(c, acc, k)
            n += publisher.add_to_queue([f], acc, cap, pin)
        return {"msg": f"加入队列 {n} 条，已按账号的文案语言自动配好文案（可以在队列里改）"}
    if path == "/api/queue/update":
        q = publisher.load_queue()
        for it in q:
            if it["id"] == body["id"]:
                for k in ("caption", "pinned_comment", "account", "status"):
                    if k in body:
                        it[k] = body[k]
                if body.get("status") == "posted" and not it.get("posted_at"):
                    it["posted_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                if body.get("status") == "pending":
                    it.pop("maybe_posted", None)
                    it["posted_at"] = ""
                core.write_json(publisher.QUEUE_FILE, q)
                return {"msg": "已保存"}
        raise ValueError("没找到这一条")
    if path == "/api/videos/delete":
        names = [pathlib.Path(n).name for n in body.get("files") or []]
        have = {p.name: p for p in out_videos(c)}
        files = [have[n] for n in names if n in have]
        if not files:
            raise ValueError("没选视频，或者视频已经不在成片文件夹里了")
        q = publisher.load_queue()
        drop = {f.name for f in files}
        keep = [it for it in q if not (it["file"] in drop and it.get("status") != "published")]
        core.to_recycle_bin(files)
        for f in files:          # 分镜图、方案一起清掉
            for extra in (editor.PLANS / f"{f.stem}.jpg", editor.PLANS / f"{f.stem}.json"):
                try:
                    extra.unlink()
                except OSError:
                    pass
        if len(keep) != len(q):
            core.write_json(publisher.QUEUE_FILE, keep)
        return {"msg": f"已删除 {len(files)} 条（在回收站里，误删可以恢复）" +
                       (f"，并移出发布队列 {len(q) - len(keep)} 条" if len(keep) != len(q) else "")}
    if path == "/api/queue/delete":
        core.write_json(publisher.QUEUE_FILE, [it for it in publisher.load_queue() if it["id"] != body["id"]])
        return {"msg": "已移出队列（视频文件没删）"}
    if path == "/api/queue/move":
        q = publisher.load_queue()
        i = next(i for i, it in enumerate(q) if it["id"] == body["id"])
        j = i + (-1 if body.get("dir") == "up" else 1)
        if 0 <= j < len(q):
            q[i], q[j] = q[j], q[i]
        core.write_json(publisher.QUEUE_FILE, q)
        return {"msg": "ok"}
    if path == "/api/accounts/save":
        view_default = core.is_default_topic()
        c = core.load_cfg(raw=True)
        accs = body.get("accounts", [])
        names = set()
        for a in accs:
            if not a.get("name"):
                raise ValueError("账号名不能为空")
            if a["name"] in names:
                raise ValueError(f"账号名重复：{a['name']}")
            names.add(a["name"])
            a["daily_limit"] = max(0, int(a.get("daily_limit") or 1))
            a["enabled"] = bool(a.get("enabled"))
            a["backend"] = a.get("backend") or "local"
            if a.get("preset") and a["preset"] not in core.list_presets():
                raise ValueError(f"没有这个题材：{a['preset']}")
        c["accounts"] = accs
        if "templates" in body:
            tpl = [t for t in body["templates"] if t.strip()]
            if view_default:
                c["caption_templates"] = tpl
            else:      # 其他题材的整句文案存在题材预设里
                pr = core.load_preset()
                core.save_preset(core.active_topic(), {**pr, "captions": tpl})
        core.save_cfg(c)
        return {"msg": "账号设置已保存"}
    if path == "/api/templates/save":       # 繁体/简体等语言的整句文案，存在当前题材预设的 i18n 里
        lang = body.get("lang") or ""
        if lang not in ("zh-TW", "zh-CN"):
            raise ValueError("不支持的语言")
        pr = core.load_preset()
        i18n = pr.get("i18n") or {}
        i18n[lang] = {**(i18n.get(lang) or {}), "captions": [t for t in body.get("templates") or [] if t.strip()]}
        core.save_preset(core.active_topic(), {**pr, "i18n": i18n})
        return {"msg": "模板已保存"}
    if path == "/api/task":
        args = [str(x) for x in body.get("args") or []]
        return {"msg": spawn(args, body.get("desc") or " ".join(args))}
    if path == "/api/run":
        args = ["publish"]
        if body.get("item"):
            args += ["--item", body["item"]]
        if body.get("account"):
            args += ["--account", body["account"]]
        if body.get("live"):
            args.append("--live")
        return {"msg": spawn(args, ("正式发布" if body.get("live") else "演练") + (f" 第 {body['item']} 条" if body.get("item") else " 全部账号"))}
    if path == "/api/check":
        if body.get("all"):
            return {"msg": spawn(["check", "--all"], "同步全部账号数据")}
        return {"msg": spawn(["check", body["name"]], f"检查 {body['name']} 登录")}
    if path == "/api/stop":
        info = core.running_info()
        if not info:
            return {"msg": "没有在运行的任务"}
        subprocess.run(["taskkill", "/PID", str(info["pid"]), "/T", "/F"], capture_output=True, creationflags=core.NOWIN)
        return {"msg": "已停止"}
    if path == "/api/clearlog":
        RUN_LOG.write_text("", encoding="utf-8")
        return {"msg": "ok"}
    if path == "/api/update/check":
        from . import updater
        return updater.check(force=bool(body.get("force")))
    if path == "/api/update/start":
        from . import updater
        return updater.start_update()
    if path == "/api/quit":
        threading.Thread(target=lambda: (time.sleep(0.5), os._exit(0)), daemon=True).start()
        return {"msg": "面板已退出"}
    raise ValueError("未知接口")


GET_API = ("/api/state", "/api/videos", "/api/schedule/get", "/api/stats", "/api/materials", "/api/overview", "/api/variants/info", "/api/topics", "/api/update/check", "/api/music", "/api/proxies")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, data, ctype="application/json; charset=utf-8"):
        if not isinstance(data, (bytes, bytearray)):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_file(self, p, ctype=None):
        if not p.exists():
            return self.send(404, {"error": "没有这个文件"})
        size = p.stat().st_size
        ctype = ctype or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a or 0)
            end = int(b) if b else size - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(p, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 16, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    return
                left -= len(chunk)

    def upload(self, q):
        """素材库拖放上传：请求体就是视频文件本身，放进当前题材的素材文件夹（填了款名就放进同名子文件夹，再自动整理）"""
        name = materials.SAFE_RE.sub("_", pathlib.Path((q.get("name") or [""])[0]).name).strip()
        group = re.sub(r"^[._\s]+", "", materials.SAFE_RE.sub("_", (q.get("group") or [""])[0])).strip()   # 以 . _ 开头的文件夹不会被整理
        if not name or pathlib.Path(name).suffix.lower() not in materials.EXT:
            raise ValueError(f"只能上传视频文件（{' '.join(materials.EXT)}）：{name}")
        d = core.materials_dir(core.load_cfg())
        if group:
            d = d / group
            d.mkdir(parents=True, exist_ok=True)
        dest = d / name
        k = 2
        while dest.exists():
            dest = d / f"{pathlib.Path(name).stem}_{k}{pathlib.Path(name).suffix}"
            k += 1
        self.receive(dest)
        if group:
            materials.import_folders(core.materials_dir(core.load_cfg()))
        return {"msg": "ok", "file": dest.name}

    def upload_video(self, q):
        """成片库上传：自己剪好的成片直接放进成片文件夹"""
        name = materials.SAFE_RE.sub("_", pathlib.Path((q.get("name") or [""])[0]).name).strip().lstrip(".")
        if not name or pathlib.Path(name).suffix.lower() not in VIDEO_OUT_EXT:
            raise ValueError(f"成片只能是 mp4 / mov：{name}")
        d = core.output_dir(core.load_cfg())
        d.mkdir(parents=True, exist_ok=True)
        dest, k = d / name, 2
        while dest.exists():
            dest = d / f"{pathlib.Path(name).stem}_{k}{pathlib.Path(name).suffix}"
            k += 1
        self.receive(dest)
        return {"msg": "ok", "file": dest.name}

    def upload_music(self, q):
        c = core.load_cfg()
        name = materials.SAFE_RE.sub("_", pathlib.Path((q.get("name") or [""])[0]).name).strip().lstrip(".")
        if not name or pathlib.Path(name).suffix.lower() not in editor.AUDIO_EXT:
            raise ValueError(f"只能上传音乐文件（{' '.join(editor.AUDIO_EXT)}）：{name}")
        d = music_dirs(c).get((q.get("where") or ["fixed"])[0])
        if not d:
            raise ValueError("位置不对")
        self.receive(d / name)
        return {"msg": "ok", "file": name}

    def receive(self, dest):
        """把请求体（文件本身）存成 dest，先写 .part 再改名"""
        left = int(self.headers.get("Content-Length") or 0)
        tmp = dest.with_name(dest.name + ".part")
        try:
            with open(tmp, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ValueError("上传中断")
                    f.write(chunk)
                    left -= len(chunk)
            tmp.replace(dest)
        finally:
            if tmp.exists():
                tmp.unlink()

    def req_topic(self):
        """面板当前查看的题材存在 cookie 里（缩略图、视频链接也能带上）"""
        m = re.search(r"(?:^|;\s*)topic=([^;]+)", self.headers.get("Cookie") or "")
        t = unquote(m.group(1)) if m else ""
        core.set_topic(t if t in core.list_presets() else None)

    def do_GET(self):
        self.req_topic()
        u = urlsplit(self.path)
        qs = parse_qs(u.query)
        try:
            c = core.load_cfg()
            if u.path in ("/", "/index.html"):
                return self.send(200, (WEB / "panel.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/thumb":
                f = safe_name(qs["f"][0])
                return self.send_file(thumb(core.output_dir(c) / f, THUMBS / (f + ".jpg"), 180, 1.2), "image/jpeg")
            if u.path == "/mthumb":
                f = safe_name(qs["f"][0])
                return self.send_file(thumb(core.materials_dir(c) / f, THUMBS / ("m_" + f + ".jpg"), 220, 1), "image/jpeg")
            if u.path == "/mvideo":
                f = safe_name(qs["f"][0])
                return self.send_file(core.materials_dir(c) / f, "video/webm" if f.lower().endswith((".mkv", ".webm")) else "video/mp4")
            if u.path == "/maudio":
                d = music_dirs(c).get((qs.get("w") or [""])[0])
                if not d:
                    return self.send(404, {"error": "位置不对"})
                return self.send_file(d / safe_name(qs["f"][0]))
            if u.path == "/video":
                return self.send_file(core.output_dir(c) / safe_name(qs["f"][0]), "video/mp4")
            if u.path == "/sheet":
                return self.send_file(editor.PLANS / (pathlib.Path(safe_name(qs["f"][0])).stem + ".jpg"), "image/jpeg")
            if u.path == "/shot":
                return self.send_file(core.SHOTS / safe_name(qs["f"][0]), "image/png")
            if u.path in GET_API:
                return self.send(200, api(u.path, {}))
            self.send(404, {"error": "not found"})
        except Exception as e:
            self.send(400, {"error": str(e)})

    def do_POST(self):
        self.req_topic()
        u = urlsplit(self.path)
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self.send(403, {"error": "forbidden"})
        if u.path in ("/api/materials/upload", "/api/music/upload", "/api/videos/upload"):
            try:
                q = parse_qs(u.query)
                fn = {"/api/materials/upload": self.upload, "/api/music/upload": self.upload_music,
                      "/api/videos/upload": self.upload_video}[u.path]
                self.send(200, fn(q))
            except Exception as e:
                self.send(400, {"error": str(e)})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            self.send(200, api(u.path, body))
        except Exception as e:
            self.send(400, {"error": str(e)})


def main():
    import socket
    url = f"http://127.0.0.1:{PORT}"
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=0.5).close()
        webbrowser.open(url)          # 已经在运行：只打开页面
        return
    except OSError:
        pass
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    print(f"TK Autopilot 面板：http://127.0.0.1:{PORT}")
    srv.serve_forever()
