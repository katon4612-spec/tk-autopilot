"""公共部分：路径、配置、JSON 读写、日志、运行锁、提醒。

所有用户数据都放在 data/ 目录（不进 git），代码更新（git pull）不会碰到它。
"""
import datetime, json, os, pathlib, shutil, subprocess, sys, uuid

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = pathlib.Path(os.environ.get("AUTOPILOT_DATA") or (ROOT / "data")).resolve()
CFG_FILE = DATA / "config.json"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def now():
    return datetime.datetime.now()


def today():
    return datetime.date.today().isoformat()


# ---------------- JSON ----------------
def read_json(p, default):
    try:
        return json.loads(pathlib.Path(p).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(p, data):
    p = pathlib.Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


# ---------------- 配置 ----------------
def load_cfg():
    """data/config.json 叠在 config.example.json 上面：新版本加的配置项会自动带默认值"""
    base = read_json(ROOT / "config.example.json", {})
    if not CFG_FILE.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        write_json(CFG_FILE, base)
    return deep_merge(base, read_json(CFG_FILE, {}))


def save_cfg(cfg):
    write_json(CFG_FILE, cfg)


def path_of(cfg, key, default_sub):
    """配置里的路径：留空 = data/ 下的默认文件夹；相对路径按 data/ 算"""
    v = (cfg.get("paths") or {}).get(key) or default_sub
    p = pathlib.Path(v)
    if not p.is_absolute():
        p = DATA / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def materials_dir(cfg):
    return path_of(cfg, "materials_dir", "materials")


def output_dir(cfg):
    return path_of(cfg, "output_dir", "output")


def music_dir(cfg):
    return path_of(cfg, "music_dir", "music")


def links_dir(cfg):
    return path_of(cfg, "links_dir", "links")


def load_preset(cfg=None):
    """题材预设：presets/<名字>.json，data/presets/ 里同名文件优先（自己改的不会被更新覆盖）"""
    cfg = cfg or load_cfg()
    name = cfg.get("preset") or "piglet"
    for d in (DATA / "presets", ROOT / "presets"):
        p = d / f"{name}.json"
        if p.exists():
            return read_json(p, {})
    raise RuntimeError(f"找不到题材预设 {name}（presets/{name}.json）")


def list_presets():
    names = {p.stem for d in (ROOT / "presets", DATA / "presets") if d.exists() for p in d.glob("*.json")}
    return sorted(names)


LOGS = DATA / "logs"
SHOTS = LOGS / "shots"
for _d in (LOGS, SHOTS):
    _d.mkdir(parents=True, exist_ok=True)


def tool(cfg, name):
    """ffmpeg / ffprobe：优先用配置里写的路径，其次 PATH"""
    p = (cfg.get("tools") or {}).get(name) or shutil.which(name)
    if not p:
        raise RuntimeError(f"找不到 {name}，请先安装（install.cmd 会提示），或在设置里填它的路径")
    return p


# ---------------- 日志 ----------------
def log(msg):
    line = f"[{now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "replace").decode(), flush=True)
    with open(LOGS / f"{today()}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ---------------- 运行锁（同一时间只跑一个任务） ----------------
LOCK = LOGS / "run.lock"


def pid_alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running_info():
    info = read_json(LOCK, None)
    if info and pid_alive(info.get("pid", 0)):
        return info
    return None


class Lock:
    """同一进程里可以嵌套（流水线里调用发布）；别的进程在跑就退出"""
    depth = 0

    def __init__(self, desc):
        self.desc = desc

    def __enter__(self):
        if Lock.depth == 0:
            info = running_info()
            if info and info.get("pid") != os.getpid():
                sys.exit(f"已有任务在运行（{info.get('desc')}），稍后再试")
            write_json(LOCK, {"pid": os.getpid(), "desc": self.desc, "since": now().isoformat(timespec="seconds")})
        Lock.depth += 1
        return self

    def __exit__(self, *a):
        Lock.depth -= 1
        if Lock.depth:
            return
        try:
            if read_json(LOCK, {}).get("pid") == os.getpid():
                LOCK.unlink()
        except Exception:
            pass


# ---------------- 提醒 ----------------
ALERTS = LOGS / "alerts.json"


def notify(title, text):
    """Windows 右下角通知；其它系统只记日志"""
    if os.name != "nt":
        return
    import base64
    q = lambda s: s.replace("'", "''")
    script = ("$ProgressPreference='SilentlyContinue';"
              "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null;"
              "$t=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
              "$x=$t.GetElementsByTagName('text');"
              f"$x.Item(0).AppendChild($t.CreateTextNode('{q(title)}')) > $null;"
              f"$x.Item(1).AppendChild($t.CreateTextNode('{q(text)}')) > $null;"
              "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
              "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show("
              "[Windows.UI.Notifications.ToastNotification]::new($t))")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                        base64.b64encode(script.encode("utf-16-le")).decode()],
                       capture_output=True, timeout=30, creationflags=NOWIN)
    except Exception as e:
        log(f"  通知没弹出来：{e}")


def alert(source, msg, level="err", toast=True):
    a = read_json(ALERTS, [])
    a.append({"id": uuid.uuid4().hex[:8], "at": now().isoformat(timespec="seconds"), "account": source,
              "msg": msg, "level": level})
    write_json(ALERTS, a[-30:])
    log(f"[提醒] {source}：{msg}")
    if toast:
        notify(f"TK Autopilot · {source}", msg[:200])


def run(cmd, **kw):
    """跑外部命令（不弹黑窗口）"""
    return subprocess.run(cmd, capture_output=True, creationflags=NOWIN, **kw)
