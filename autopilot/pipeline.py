"""每日流水线：搜集 → 下载 → 分析 → 剪辑 → 加入队列（自动配文案）→ 发布。

哪些步骤要跑在 config 的 pipeline.steps 里设；正式发布只有 pipeline.auto_publish_live = true 才会发，
否则只做「演练」（上传、填好文案，停在发布按钮前），由人在面板里确认后再发。
"""
import itertools, subprocess, sys

from . import core
from .core import log


def mix_caption(parts, n, rng):
    """文案裂变：开头一句 + 表情 + 结尾问题 + 标签（必带的 + 随机挑几个），每次随机组合"""
    pick = lambda k: rng.choice([x for x in parts.get(k) or [] if x.strip()] or [""])
    head = " ".join(x for x in (pick("openers").replace("{n}", str(n)), pick("emojis"), pick("questions")) if x)
    fixed = [t for t in parts.get("tags_fixed") or [] if t.strip()]
    pool = [t for t in parts.get("tags_pool") or [] if t.strip() and t not in fixed]
    k = min(int(parts.get("tags_count", 3)), len(pool))
    tags = fixed + rng.sample(pool, k)
    if parts.get("shuffle_tags", True):
        rng.shuffle(tags)
    return head + ("\n" + " ".join(tags) if tags else "")


def can_mix(parts):
    return bool(parts) and any(x.strip() for x in parts.get("openers") or [])


REGION_LANG = {"TW": "zh-TW", "HK": "zh-TW", "MO": "zh-TW", "CN": "zh-CN"}
LANG_NAMES = {"en": "English", "zh-TW": "繁體中文", "zh-CN": "简体中文"}


def account_region(cfg, acc):
    """账号所在地区（两位国家代码）：tk-farm 看环境的国家，内置浏览器看 IP 库检测到的国家"""
    try:
        if (acc.get("backend") or "local") == "tkfarm":
            from . import browsers
            env = next((e for e in browsers.tkfarm_envs(cfg) if e["name"] == acc.get("profile")), None)
            return ((env or {}).get("country") or "").upper()[:2]
        if acc.get("proxy_id"):
            from . import proxies
            px = proxies.get(acc["proxy_id"]) or {}
            return ((px.get("check") or {}).get("cc") or "").upper()
    except Exception:
        pass
    return ""


def caption_lang(cfg, acc):
    """账号的文案语言：账号里选了就用；「自动」按地区（台湾/香港/澳门 → 繁体，大陆 → 简体，其他 → 英文）"""
    lang = (acc or {}).get("caption_lang") or "auto"
    if lang != "auto":
        return lang
    return REGION_LANG.get(account_region(cfg, acc or {}), "en")


def caption_for(cfg, preset, account, k):
    """整句模板（文案模板页 / 预设 captions）和文案裂变词库（预设 caption_parts）都有时，
    大约 7 成用裂变组合、3 成用整句模板；最近 50 条用过的文案不再用。"""
    import random
    acc = next((a for a in cfg.get("accounts") or [] if a.get("name") == account), {})
    lang = caption_lang(cfg, acc)
    pack = (preset.get("i18n") or {}).get(lang) if lang != (preset.get("caption_lang") or "en") else None
    if pack:          # 这个语言有专门的词库：整句、裂变、置顶评论都用它
        caps = [c for c in pack.get("captions") or [] if c.strip()]
        pins = [c for c in pack.get("pinned_comments") or [] if c.strip()]
        parts = pack.get("caption_parts") or {}
    else:
        if lang != (preset.get("caption_lang") or "en"):
            log(f"  题材「{preset.get('title') or ''}」没有{LANG_NAMES.get(lang, lang)}文案库，{account} 先用默认文案")
        caps = [c for c in (cfg.get("caption_templates") or preset.get("captions") or []) if c.strip()]
        pins = [c for c in (cfg.get("pinned_comments") or preset.get("pinned_comments") or []) if c.strip()]
        parts = preset.get("caption_parts") or {}
    from . import publisher
    q = publisher.load_queue()
    n = sum(1 for it in q if it.get("account") == account) + 1      # 「part N」接着往下编
    used = {(it.get("caption") or "").split("\n\n🎵")[0] for it in q[-50:]}   # 去掉配乐署名再比
    rng = random.Random()
    ratio = float(parts.get("mix_ratio", 0.7))
    cap = ""
    if can_mix(parts) and (not caps or rng.random() < ratio):
        for _ in range(40):
            cap = mix_caption(parts, n, rng)
            if cap not in used:
                break
    else:
        for c in caps[k % len(caps):] + caps[:k % len(caps)] if caps else []:
            cap = c.replace("{n}", str(n))
            if cap not in used:
                break
    recent_pins = [it.get("pinned_comment") for it in q[-3:]]
    pin = ""
    if pins:
        order = pins[(n + k) % len(pins):] + pins[:(n + k) % len(pins)]
        pin = next((p for p in order if p.replace("{n}", str(n + 1)) not in recent_pins), order[0]).replace("{n}", str(n + 1))
    return cap, pin

def caption_for_account(cfg, account, k=0):
    """按账号绑定的题材和文案语言出一条文案（手动加入队列时用）"""
    acc = next((a for a in cfg.get("accounts") or [] if a.get("name") == account), {})
    name = acc.get("preset") or cfg.get("default_preset") or cfg.get("preset") or "piglet"
    try:
        preset = core.read_json(core.preset_file(name), {})
    except Exception:
        preset = core.load_preset(cfg)
    return caption_for(cfg, preset, account, k)


def queue_new(cfg, preset, files):
    from . import publisher
    accs = core.topic_accounts(cfg)
    if not accs:
        log(f"没有绑定题材「{core.active_topic()}」的启用账号，成片先不进队列")
        return 0
    rr = itertools.cycle(accs)
    n = 0
    for k, f in enumerate(files):
        acc = next(rr)
        cap, pin = caption_for(cfg, preset, acc["name"], k)
        n += publisher.add_to_queue([f], acc["name"], cap, pin)
        log(f"  {f} → {acc['name']}：{cap.splitlines()[0] if cap else '（没有文案模板，需手动写）'}")
    return n


def publish_subprocess(cfg, live):
    """tk-farm 账号要用 tk-farm 自己的 Python；其他用当前 Python"""
    from .browsers import farm_python
    py = sys.executable
    if any(a.get("enabled") and a.get("backend") == "tkfarm" for a in cfg.get("accounts", [])):
        py = farm_python(cfg) or py
    args = [py, "-m", "autopilot", "publish"] + (["--live"] if live else [])
    log(f"发布步骤：{'正式发布' if live else '演练'}")
    r = subprocess.run(args, cwd=str(core.ROOT), creationflags=core.NOWIN)
    return r.returncode


def topics_to_run(cfg):
    """启用账号绑定的题材（默认题材排第一）；一个账号都没有就只跑默认题材"""
    d = cfg["default_preset"]
    ts = []
    for a in cfg.get("accounts", []):
        t = core.account_topic(cfg, a)
        if a.get("enabled") and t not in ts:
            ts.append(t)
    ts = [t for t in ts if t in core.list_presets()] or [d]
    return sorted(ts, key=lambda t: t != d)


def run_topic(steps, pc):
    cfg = core.load_cfg()
    preset = core.load_preset(cfg)
    made = []
    skip = set(preset.get("skip_steps") or [])       # 比如自己拍素材的题材不需要搜集、下载
    for step in steps:
        if step in skip:
            continue
        try:
            if step == "collect":
                from . import collect
                collect.run()
            elif step == "download":
                from . import download
                download.run()
            elif step == "analyze":
                from . import materials
                materials.analyze()
            elif step == "make":
                from . import editor
                made = editor.run().get("made", [])
            elif step == "variants" and made:
                from . import variants
                done = variants.daily(made, pc.get("auto_queue", True) and "queue" in steps)
                made = [f for f in made if f not in done]      # 已经按版本入队的原片，「进队列」步骤不再重复放
            elif step == "queue" and pc.get("auto_queue", True) and made:
                queue_new(cfg, preset, made)
        except SystemExit:
            raise
        except Exception as e:
            log(f"[{core.active_topic()}] 步骤 {step} 失败：{e}")
            core.alert("流水线", f"{core.active_topic()} · {step} 失败：{str(e).splitlines()[0][:150]}")


def run(only=None, topic=None):
    cfg = core.load_cfg(raw=True)
    pc = cfg.get("pipeline") or {}
    steps = only or pc.get("steps") or []
    topics = [topic] if topic else topics_to_run(cfg)
    log(f"===== 每日流水线：{' → '.join(steps)}　题材：{'、'.join(topics)} =====")
    with core.Lock("每日流水线"):
        for t in topics:
            with core.topic(t):
                log(f"--- 题材：{t}（{core.load_preset().get('title', '')}）---")
                run_topic([s for s in steps if s != "publish"], pc)
    if "publish" in steps:
        publish_subprocess(cfg, bool(pc.get("auto_publish_live")))
    log("===== 流水线结束 =====")