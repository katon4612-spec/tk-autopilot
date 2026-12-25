"""检查更新 / 一键更新。

版本 = GitHub 上 main 分支的提交号。用 git 装的读 git；用压缩包装的，安装脚本会把提交号写进 .version。
一键更新：开一个 PowerShell 窗口重新运行 setup.ps1（装在原来的位置，data 文件夹不动），面板先退出，装完自动重新打开。
"""
import html, os, re, shutil, subprocess, threading, time

import requests

from . import core

REPO = "katon4612-spec/tk-autopilot"
SETUP_URLS = [f"https://raw.githubusercontent.com/{REPO}/main/setup.ps1",
              f"https://github.com/{REPO}/raw/main/setup.ps1",
              f"https://cdn.jsdelivr.net/gh/{REPO}@main/setup.ps1"]
UA = {"User-Agent": "TK-Autopilot-updater"}
VERSION_FILE = core.ROOT / ".version"
_cache = {"t": 0, "data": None}


def git_exe():
    g = shutil.which("git")
    if g:
        return g
    for p in (r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe"):
        if os.path.exists(p):
            return p
    return None


def local_version():
    """(提交号, 来源)"""
    if (core.ROOT / ".git").exists() and git_exe():
        r = subprocess.run([git_exe(), "-C", str(core.ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                           creationflags=core.NOWIN)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip(), "git"
    try:
        v = VERSION_FILE.read_text(encoding="utf-8").strip()
        if v:
            return v, "zip"
    except OSError:
        pass
    return "", "unknown"


def remote_head():
    """GitHub 上 main 的提交号。先走 git 协议的 refs 列表（不占 API 次数），不通再试 API，各试两次"""
    err = None
    for _ in range(2):
        try:
            r = requests.get(f"https://github.com/{REPO}.git/info/refs?service=git-upload-pack", headers=UA, timeout=25)
            r.raise_for_status()
            m = re.search(rb"([0-9a-f]{40}) refs/heads/main", r.content)
            if m:
                return m.group(1).decode()
        except Exception as e:
            err = e
        try:
            r = requests.get(f"https://api.github.com/repos/{REPO}/commits/main",
                             headers={**UA, "Accept": "application/vnd.github.sha"}, timeout=25)
            r.raise_for_status()
            sha = r.text.strip()
            if re.fullmatch(r"[0-9a-f]{40}", sha):
                return sha
        except Exception as e:
            err = e
    raise RuntimeError(f"网络超时或不稳定，稍后点「重新检查」（{str(err)[:60]}）")


def recent_commits():
    """最近 20 条提交 [(提交号, 标题, 时间)]，来自 GitHub 的提交 Atom 订阅"""
    r = requests.get(f"https://github.com/{REPO}/commits/main.atom", headers=UA, timeout=15)
    r.raise_for_status()
    out = []
    for e in re.findall(r"<entry>(.*?)</entry>", r.text, re.S):
        sha = re.search(r"Commit/([0-9a-f]{40})", e)
        title = re.search(r"<title>\s*(.*?)\s*</title>", e, re.S)
        upd = re.search(r"<updated>(.*?)</updated>", e)
        if sha:
            out.append((sha.group(1), html.unescape(title.group(1)) if title else "", upd.group(1) if upd else ""))
    return out


def local_has(sha):
    """本机 git 仓库里有这个提交 = 本机不比 GitHub 旧（开发机）"""
    g = git_exe()
    return bool(g) and subprocess.run([g, "-C", str(core.ROOT), "cat-file", "-e", sha + "^{commit}"], capture_output=True,
                                      creationflags=core.NOWIN).returncode == 0


def check(force=False):
    if not force and _cache["data"] and time.time() - _cache["t"] < 1800:
        return _cache["data"]
    local, how = local_version()
    out = {"local": local[:7], "how": how, "update": False, "commits": [], "error": ""}
    try:
        remote = remote_head()
        out["remote"] = remote[:7]
        if local != remote and not (how == "git" and local_has(remote)):
            out["update"] = True
            try:
                commits = recent_commits()
                new = []
                for sha, title, _ in commits:
                    if sha == local:
                        break
                    new.append(title)
                out["commits"] = new
                if commits:
                    out["remote_msg"], out["remote_date"] = commits[0][1], commits[0][2]
            except Exception:
                pass                       # 更新说明拿不到不影响更新
    except Exception as e:
        out["error"] = f"连不上 GitHub：{str(e)[:120]}"
    _cache.update(t=time.time(), data=out)
    return out


def update_script(root, urls=None, wait=2):
    """更新窗口里跑的 PowerShell：依次试几个地址取安装脚本，全不通就用本机自带的那份；失败了把面板重新打开"""
    q = lambda x: str(x).replace("'", "''")
    urls = SETUP_URLS if urls is None else urls
    lst = ",".join(f"'{q(u)}'" for u in urls)
    return (
        "$Host.UI.RawUI.WindowTitle='TK Autopilot 更新'; "
        f"Start-Sleep {wait}; $env:TK_DIR='{q(root)}'; $code=$null; "
        "[Net.ServicePointManager]::SecurityProtocol='Tls12'; "
        f"foreach ($u in @({lst})) {{ if ($code) {{ break }}; "
        "Write-Host ('取安装脚本：' + $u); "
        "try { $wc=New-Object Net.WebClient; $wc.Encoding=[Text.Encoding]::UTF8; $t=$wc.DownloadString($u); "
        "if ($t -like '*TK Autopilot*') { $code=$t } } "
        "catch { Write-Host '  连不上，换下一个地址' -ForegroundColor Yellow } }; "
        "$loc=Join-Path $env:TK_DIR 'setup.ps1'; "
        "try { if (-not $code) { Write-Host '用本机自带的安装脚本继续' -ForegroundColor Yellow; $code=[IO.File]::ReadAllText($loc) }; "
        "iex $code.TrimStart([char]0xFEFF); "
        "Write-Host '更新完成，这个窗口 10 秒后自动关闭' -ForegroundColor Green; Start-Sleep 10 } "
        "catch { Write-Host ('更新失败：' + $_) -ForegroundColor Red; "
        "Write-Host '多半是连 GitHub 的网络断了。面板会重新打开，过几分钟再点一次更新' -ForegroundColor Yellow; "
        "$pw=Join-Path $env:TK_DIR '.venv\\Scripts\\pythonw.exe'; "
        "if (Test-Path $pw) { Start-Process $pw -ArgumentList '-m','autopilot','panel' -WorkingDirectory $env:TK_DIR }; "
        "Read-Host '按回车关闭' }"
    )


def start_update():
    """开一个可见的 PowerShell 窗口运行安装脚本，然后让面板退出（装完脚本会重新打开面板）"""
    if core.running_info():
        raise RuntimeError("有任务正在运行（剪辑/发布/搜集），等它结束再更新")
    ps = update_script(core.ROOT)
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], cwd=str(core.ROOT),
                     creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    threading.Thread(target=lambda: (time.sleep(1.0), os._exit(0)), daemon=True).start()
    return {"msg": "正在更新：会弹出一个黑色窗口，装完面板会自动重新打开（大约 1～3 分钟）"}
