"""每日流水线：搜集 → 下载 → 分析 → 剪辑 → 加入队列（自动配文案）→ 发布。

哪些步骤要跑在 config 的 pipeline.steps 里设；正式发布只有 pipeline.auto_publish_live = true 才会发，
否则只做「演练」（上传、填好文案，停在发布按钮前），由人在面板里确认后再发。
"""
import itertools, subprocess, sys

from . import core
from .core import log


def caption_for(cfg, preset, account, k):
    caps = [c for c in (cfg.get("caption_templates") or preset.get("captions") or []) if c.strip()]
    pins = [c for c in (cfg.get("pinned_comments") or preset.get("pinned_comments") or []) if c.strip()]
    from . import publisher
    q = publisher.load_queue()
    n = sum(1 for it in q if it.get("account") == account) + 1      # 「part N」接着往下编
    used = {(it.get("caption") or "").split("\n\n🎵")[0] for it in q[-20:]}   # 去掉配乐署名再比
    cap = ""
    for c in caps[k % len(caps):] + caps[:k % len(caps)] if caps else []:
        cap = c.replace("{n}", str(n))
        if cap not in used:
            break
    pin = pins[(n + k) % len(pins)].replace("{n}", str(n + 1)) if pins else ""
    return cap, pin


def queue_new(cfg, preset, files):
    from . import publisher
    accs = [a for a in cfg.get("accounts", []) if a.get("enabled")]
    if not accs:
        log("没有启用的账号，成片先不进队列")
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


def run(only=None):
    cfg = core.load_cfg()
    preset = core.load_preset(cfg)
    pc = cfg.get("pipeline") or {}
    steps = only or pc.get("steps") or []
    log(f"===== 每日流水线：{' → '.join(steps)} =====")
    made = []
    with core.Lock("每日流水线"):
        for step in steps:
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
                log(f"步骤 {step} 失败：{e}")
                core.alert("流水线", f"{step} 失败：{str(e).splitlines()[0][:150]}")
    if "publish" in steps:
        publish_subprocess(cfg, bool(pc.get("auto_publish_live")))
    log("===== 流水线结束 =====")
