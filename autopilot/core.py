"""公共部分：路径、配置、JSON 读写、日志、运行锁、提醒。

所有用户数据都放在 data/ 目录（不进 git），代码更新（git pull）不会碰到它。
"""
import contextlib, datetime, json, os, pathlib, re, shutil, subprocess, sys, threading, uuid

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


# ---------------- 题材（多题材并行） ----------------
# 默认题材 = config 里的 preset，沿用 config 的素材/链接文件夹（老用户的数据不动）。
# 其他题材各有自己的工作区 data/topics/<题材>/：素材、链接、分析索引、标记、搜集记录、裂变配乐。
# 成片、发布队列、账号、日志所有题材共用（成片文件名前缀不同，不会撞）。
_CTX = threading.local()


def current_topic():
    return getattr(_CTX, "topic", None) or os.environ.get("AUTOPILOT_TOPIC") or None


def set_topic(name):
    _CTX.topic = valid_topic(name) if name else None


@contextlib.contextmanager
def topic(name):
    old = getattr(_CTX, "topic", None)
    set_topic(name)
    try:
        yield
    finally:
        _CTX.topic = old


def valid_topic(name):
    name = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff]{1,40}", name):
        raise ValueError("题材名只能用字母、数字、汉字、- 和 _")
    return name


def default_topic():
    return read_json(CFG_FILE, {}).get("preset") or read_json(ROOT / "config.example.json", {}).get("preset") or "piglet"


def active_topic():
    return current_topic() or default_topic()


def is_default_topic():
    return active_topic() == default_topic()


def tdata():
    """当前题材的数据目录：默认题材 = data/，其他 = data/topics/<题材>/"""
    if is_default_topic():
        return DATA
    d = DATA / "topics" / active_topic()
    d.mkdir(parents=True, exist_ok=True)
    return d


def account_topic(cfg, acc):
    return acc.get("preset") or cfg.get("default_preset") or cfg.get("preset")


def topic_accounts(cfg, enabled=True):
    """绑定了当前题材的账号"""
    t = active_topic()
    return [a for a in cfg.get("accounts", []) if (a.get("enabled") or not enabled) and account_topic(cfg, a) == t]


# ---------------- 配置 ----------------
def load_cfg(raw=False):
    """data/config.json 叠在 config.example.json 上面：新版本加的配置项会自动带默认值。
    当前题材不是默认题材时：preset 换成该题材，素材/链接/配乐文件夹换成该题材自己的，文案模板页的模板不套用。"""
    base = read_json(ROOT / "config.example.json", {})
    if not CFG_FILE.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        write_json(CFG_FILE, base)
    cfg = deep_merge(base, read_json(CFG_FILE, {}))
    cfg["default_preset"] = cfg.get("preset") or "piglet"
    t = None if raw else current_topic()
    if t and t != cfg["default_preset"]:
        cfg["preset"] = t
        cfg["paths"] = {**(cfg.get("paths") or {}), "materials_dir": str(DATA / "topics" / t / "materials"),
                        "links_dir": str(DATA / "topics" / t / "links"),
                        "music_dir": str(DATA / "topics" / t / "music")}
        cfg["caption_templates"], cfg["pinned_comments"] = [], []
        cfg["_topic_view"] = True
    return cfg


def save_cfg(cfg):
    """只能保存 load_cfg(raw=True) 读到的原始配置"""
    if cfg.get("_topic_view"):
        raise RuntimeError("题材视图下的配置不能直接保存，请用 load_cfg(raw=True)")
    write_json(CFG_FILE, {k: v for k, v in cfg.items() if k != "default_preset"})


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
    p = preset_file(name)
    if p:
        return read_preset(name)
    raise RuntimeError(f"找不到题材预设 {name}（presets/{name}.json）")


def read_preset(name):
    """读题材预设；自己改过的（data/presets）缺哪种语言的文案库，就从软件自带的同名题材补上"""
    p = preset_file(name)
    data = read_json(p, {}) if p else {}
    base = ROOT / "presets" / f"{name}.json"
    if p and p != base and base.exists():
        extra = read_json(base, {}).get("i18n") or {}
        mine = data.get("i18n") or {}
        if any(k not in mine for k in extra):
            data["i18n"] = {**extra, **mine}
    return data


def preset_file(name):
    for d in (DATA / "presets", ROOT / "presets"):
        p = d / f"{name}.json"
        if p.exists():
            return p
    return None


def save_preset(name, data):
    """存到 data/presets/（代码更新不会覆盖）"""
    name = valid_topic(name)
    write_json(DATA / "presets" / f"{name}.json", {**data, "name": name})


def new_topic(name, src=None, title=""):
    name = valid_topic(name)
    if name in list_presets():
        raise ValueError(f"题材 {name} 已经有了")
    src = src or default_topic()
    f = preset_file(src)
    if not f:
        raise ValueError(f"没有这个题材：{src}")
    data = read_json(f, {})
    data["title"] = title or f"{data.get('title', src)}（副本）"
    data["file_prefix"] = f"TK_{name}_"
    save_preset(name, data)
    return {"name": name, "from": src, "file": str(DATA / "presets" / f"{name}.json")}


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


def alert(source, msg, level="err", toast=True, item=None):
    a = read_json(ALERTS, [])
    e = {"id": uuid.uuid4().hex[:8], "at": now().isoformat(timespec="seconds"), "account": source, "msg": msg, "level": level}
    if item:
        e["item"] = item          # 发布队列里的哪一条，面板上可以「重新发布」
    a.append(e)
    write_json(ALERTS, a[-30:])
    log(f"[提醒] {source}：{msg}")
    if toast:
        notify(f"TK Autopilot · {source}", msg[:200])


def run(cmd, **kw):
    """跑外部命令（不弹黑窗口）"""
    return subprocess.run(cmd, capture_output=True, creationflags=NOWIN, **kw)


def to_recycle_bin(paths):
    """把文件放进回收站（可以从回收站恢复）；不是 Windows 就直接删"""
    paths = [str(pathlib.Path(x).resolve()) for x in paths if pathlib.Path(x).exists()]
    if not paths:
        return
    if os.name != "nt":
        for x in paths:
            os.remove(x)
        return
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    # FO_DELETE=3；FOF_ALLOWUNDO(0x40)|FOF_NOCONFIRMATION(0x10)|FOF_SILENT(0x4)|FOF_NOERRORUI(0x400)
    op = SHFILEOPSTRUCTW(None, 3, "\0".join(paths) + "\0\0", None, 0x40 | 0x10 | 0x4 | 0x400, False, None, None)
    r = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if r != 0 or op.fAnyOperationsAborted:
        raise RuntimeError(f"放进回收站失败（代码 {r}），文件可能正被占用（比如正在预览或上传），关掉再试")

