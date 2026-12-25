# TK Autopilot 一键安装（Windows 10/11）
# 用法：在 PowerShell 里粘贴一行
#   [Net.ServicePointManager]::SecurityProtocol='Tls12'; irm https://raw.githubusercontent.com/katon4612-spec/tk-autopilot/main/setup.ps1 | iex
# 默认装到 D:\tk-autopilot（没有 D 盘就装到用户目录）。想换位置：先运行 $env:TK_DIR='E:\tk-autopilot'
# 已经装过再运行一次 = 更新代码和依赖，data\ 里的账号、素材、设置不受影响。

& {
$ErrorActionPreference = "Continue"   # git/pip 往 stderr 写进度，不能当错误；每步自己检查结果
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Repo = "https://github.com/katon4612-spec/tk-autopilot"
$Dir = if ($env:TK_DIR) { $env:TK_DIR } elseif (Test-Path "D:\") { "D:\tk-autopilot" } else { Join-Path $env:USERPROFILE "tk-autopilot" }
$Test = [bool]$env:TK_SETUP_TEST          # 测试用：不建桌面快捷方式、不启动面板
$Tmp = Join-Path $env:TEMP "tk-autopilot-setup"
New-Item -ItemType Directory -Force $Tmp | Out-Null

function Step($m) { Write-Host "`n==== $m ====" -ForegroundColor Cyan }
function Ok($m) { Write-Host "  √ $m" -ForegroundColor Green }
function Warn($m) { Write-Host "  ! $m" -ForegroundColor Yellow }
function Has($c) { [bool](Get-Command $c -ErrorAction SilentlyContinue) }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function Get-File($url, $out) {
    Write-Host "  下载 $url"
    $wc = New-Object Net.WebClient
    $wc.DownloadFile($url, $out)
}
function Winget-Install($id) {
    if (-not (Has winget)) { return $false }
    Write-Host "  winget 安装 $id（几分钟）"
    winget install -e --id $id --silent --accept-source-agreements --accept-package-agreements | Out-Host
    Refresh-Path
    return $true
}
function Find-Python {
    $cands = @()
    if (Has py) { $cands += , @("py", "-3") }
    $p = Get-Command python -ErrorAction SilentlyContinue
    if ($p -and $p.Source -notlike "*WindowsApps*") { $cands += , @($p.Source) }   # WindowsApps 里的是应用商店的假 python
    foreach ($d in @("$env:LOCALAPPDATA\Programs\Python\Python312", "$env:ProgramFiles\Python312")) {
        if (Test-Path "$d\python.exe") { $cands += , @("$d\python.exe") }
    }
    foreach ($c in $cands) {
        try {
            $exe = $c[0]; $rest = @($c | Select-Object -Skip 1)
            $v = & $exe @rest -c "import sys;print(sys.version_info[:2]>=(3,10))" 2>$null
            if ($v -eq "True") { return , $c }
        } catch {}
    }
    return $null
}

Write-Host "TK Autopilot 一键安装 → $Dir" -ForegroundColor Magenta

# ---------- 1. Python ----------
Step "1/7 检查 Python"
$py = Find-Python
if (-not $py) {
    if (-not (Winget-Install "Python.Python.3.12")) {
        $exe = Join-Path $Tmp "python-3.12.8-amd64.exe"
        Get-File "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe" $exe
        Write-Host "  安装 Python 3.12（静默，约 1 分钟）"
        Start-Process $exe -ArgumentList "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_launcher=1" -Wait
        Refresh-Path
    }
    $py = Find-Python
    if (-not $py) { throw "Python 没装上。请手动到 python.org 安装 3.12（勾选 Add python.exe to PATH），再重新运行这条命令。" }
}
Ok ("Python：" + ($py -join " "))

# ---------- 2. Git ----------
Step "2/7 检查 Git"
if (-not (Has git)) { Winget-Install "Git.Git" | Out-Null; foreach ($d in @("$env:ProgramFiles\Git\cmd")) { if (Test-Path "$d\git.exe") { $env:Path += ";$d" } } }
if (Has git) { Ok "Git 已就绪" } else { Warn "没有 Git，改用压缩包下载代码（以后更新要重新运行这条命令）" }

# ---------- 3. 代码 ----------
Step "3/7 下载代码到 $Dir"
if (Test-Path (Join-Path $Dir ".git")) {
    if (Has git) { cmd /c "git -C `"$Dir`" pull --ff-only -q 2>&1" | Out-Host; Ok "已更新到最新" }
} elseif ((Has git) -and -not (Test-Path $Dir)) {
    cmd /c "git clone -q $Repo.git `"$Dir`" 2>&1" | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "git clone 失败，检查网络能不能打开 github.com" }
    Ok "代码已下载"
} else {
    $zip = Join-Path $Tmp "src.zip"; $ex = Join-Path $Tmp "src"
    $got = $false   # codeload 是 GitHub 的下载服务器，github.com 慢或连不上时它常常还能用
    $zips = @("https://codeload.github.com/katon4612-spec/tk-autopilot/zip/refs/heads/main", "$Repo/archive/refs/heads/main.zip")
    foreach ($u in ($zips + $zips + $zips)) {      # 网络不稳：两个地址轮流试，各三次
        if ($got -eq $false -and (Test-Path $zip)) { Remove-Item $zip -Force; Start-Sleep 3 }
        try { Get-File $u $zip; $got = $true; break } catch { Warn "这个地址下载失败，换下一个：$($_.Exception.InnerException.Message)" }
    }
    if (-not $got) { throw "代码下载失败：连不上 GitHub，检查网络后重新运行这条命令" }
    try {         # 下载不完整、解压失败都要停下，不能当成功继续往下装
        if (Test-Path $ex) { Remove-Item $ex -Recurse -Force }
        Expand-Archive $zip $ex -Force -ErrorAction Stop
        $src = Get-ChildItem $ex -Directory | Select-Object -First 1
        if (-not $src) { throw "压缩包是空的" }
        New-Item -ItemType Directory -Force $Dir | Out-Null
        Copy-Item (Join-Path $src.FullName "*") $Dir -Recurse -Force -ErrorAction Stop      # data\ 不在压缩包里，不会被覆盖
    } catch {
        Write-Host "  × 代码没更新成功：$($_.Exception.Message)" -ForegroundColor Red
        throw "代码下载或解压失败（多半是网络断了），原来的软件没动。过几分钟重新运行这条命令"
    }
    try {   # 记下版本号，面板「检查更新」用
        $sha = ""
        try {
            $refs = (Invoke-WebRequest "$Repo.git/info/refs?service=git-upload-pack" -UseBasicParsing -TimeoutSec 20 -Headers @{ "User-Agent" = "TK-Autopilot-setup" }).Content
            if ($refs -is [byte[]]) { $refs = [Text.Encoding]::ASCII.GetString($refs) }
            if ($refs -match "([0-9a-f]{40}) refs/heads/main") { $sha = $Matches[1] }
        } catch {}
        if (-not $sha) {
            $r = (Invoke-WebRequest "https://api.github.com/repos/katon4612-spec/tk-autopilot/commits/main" -UseBasicParsing -TimeoutSec 20 -Headers @{ "User-Agent" = "TK-Autopilot-setup"; "Accept" = "application/vnd.github.sha" }).Content
            if ($r -is [byte[]]) { $r = [Text.Encoding]::ASCII.GetString($r) }
            if ($r -match "^[0-9a-f]{40}$") { $sha = $r }
        }
        if ($sha) { [IO.File]::WriteAllText((Join-Path $Dir ".version"), $sha) }
    } catch { Warn "没取到版本号（不影响使用）" }
    Ok "代码已下载（压缩包）"
}
Set-Location $Dir

# ---------- 4. Python 环境和依赖 ----------
Step "4/7 安装 Python 依赖和浏览器内核"
$vpy = Join-Path $Dir ".venv\Scripts\python.exe"
if (-not (Test-Path $vpy)) {
    $exe = $py[0]; $rest = @($py | Select-Object -Skip 1)
    & $exe @rest -m venv (Join-Path $Dir ".venv")
    if (-not (Test-Path $vpy)) { throw "创建虚拟环境失败" }
}
& $vpy -m pip install --upgrade pip -q 2>$null | Out-Null
& $vpy -m pip install -r requirements.txt -q
if ($LASTEXITCODE -ne 0) {
    Warn "官方源失败，改用清华镜像重试"
    & $vpy -m pip install -r requirements.txt -q -i https://pypi.tuna.tsinghua.edu.cn/simple
    if ($LASTEXITCODE -ne 0) { throw "Python 依赖安装失败，检查网络后重新运行" }
}
Ok "依赖已安装"
& $vpy -m playwright install chromium
if ($LASTEXITCODE -ne 0) { Warn "浏览器内核下载失败，重试一次"; & $vpy -m playwright install chromium }
if ($LASTEXITCODE -ne 0) { throw "浏览器内核下载失败，检查网络后重新运行" }
Ok "浏览器内核已就绪"

# ---------- 5. ffmpeg ----------
Step "5/7 检查 ffmpeg"
if (-not (Has ffmpeg)) { Winget-Install "Gyan.FFmpeg" | Out-Null }
if (Has ffmpeg) {
    Ok "ffmpeg 已就绪"
} else {
    $fdir = Join-Path $Dir "tools\ffmpeg"
    $fexe = Get-ChildItem $fdir -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $fexe) {
        $zip = Join-Path $Tmp "ffmpeg.zip"
        $got = $false
        foreach ($u in @("https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip",
                         "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
                         "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip")) {
            try { Get-File $u $zip; $got = $true; break } catch { Warn "这个地址下载失败，换下一个：$($_.Exception.InnerException.Message)" }
        }
        if (-not $got) { throw "ffmpeg 几个下载地址都失败了，检查网络后重新运行" }
        Expand-Archive $zip $fdir -Force -ErrorAction Stop
        $fexe = Get-ChildItem $fdir -Recurse -Filter ffmpeg.exe | Select-Object -First 1
    }
    if (-not $fexe) { throw "ffmpeg 没装上" }
    $bin = $fexe.Directory.FullName
    # 写进 data\config.json 的 tools，程序就能找到
    & $vpy -c "import sys,json,pathlib;p=pathlib.Path('data/config.json');p.parent.mkdir(exist_ok=True);c=json.loads(p.read_text(encoding='utf-8')) if p.exists() else {};c.setdefault('tools',{}).update(ffmpeg=sys.argv[1]+r'\ffmpeg.exe',ffprobe=sys.argv[1]+r'\ffprobe.exe');p.write_text(json.dumps(c,ensure_ascii=False,indent=2),encoding='utf-8')" $bin
    Ok "ffmpeg 放在 $bin"
}

# ---------- 6. tk-farm（指纹环境管理器） ----------
Step "6/7 安装 tk-farm"
# 装在软件旁边（如 D:\tk-farm）；已经装过（旁边或「文档」里）就只更新程序文件，环境、Cookie、代理都不动
$Farm = if ($env:TK_FARM_DIR) { $env:TK_FARM_DIR } else { Join-Path (Split-Path $Dir -Parent) "tk-farm" }
$docFarm = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "tk-farm"
if (-not $env:TK_FARM_DIR -and -not (Test-Path (Join-Path $Farm "tkfarm.py")) -and (Test-Path (Join-Path $docFarm "tkfarm.py"))) { $Farm = $docFarm }
try {
    New-Item -ItemType Directory -Force $Farm | Out-Null
    Copy-Item (Join-Path $Dir "tkfarm\*") $Farm -Force -ErrorAction Stop       # 仓库里只有程序文件
    $fpy = Join-Path $Farm ".venv\Scripts\python.exe"
    if (-not (Test-Path $fpy)) {
        $exe = $py[0]; $rest = @($py | Select-Object -Skip 1)
        & $exe @rest -m venv (Join-Path $Farm ".venv")
        if (-not (Test-Path $fpy)) { throw "tk-farm 虚拟环境创建失败" }
    }
    & $fpy -m pip install --upgrade pip -q 2>$null | Out-Null
    & $fpy -m pip install "camoufox[geoip]==0.5.9" "python-socks==3.2.1" "playwright==1.62.0" -q
    if ($LASTEXITCODE -ne 0) {
        Warn "官方源失败，改用清华镜像重试"
        & $fpy -m pip install "camoufox[geoip]==0.5.9" "python-socks==3.2.1" "playwright==1.62.0" -q -i https://pypi.tuna.tsinghua.edu.cn/simple
        if ($LASTEXITCODE -ne 0) { throw "tk-farm 依赖安装失败" }
    }
    if (-not (Test-Path (Join-Path $Farm ".ready"))) {
        Write-Host "  下载 Camoufox 浏览器内核（第一次，几分钟）"
        & $fpy -m camoufox fetch
        if ($LASTEXITCODE -ne 0) { & $fpy -m camoufox fetch }
        if ($LASTEXITCODE -ne 0) { throw "Camoufox 内核下载失败" }
        [IO.File]::WriteAllText((Join-Path $Farm ".ready"), "ok")
    }
    if (-not $Test) {
        $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath("Desktop")) "TK Farm.lnk"))
        $s.TargetPath = Join-Path $Farm "start.bat"; $s.WorkingDirectory = $Farm
        $s.IconLocation = Join-Path $Farm "tkfarm.ico"; $s.WindowStyle = 7; $s.Description = "TK Farm"; $s.Save()
    }
    Ok "tk-farm 已就绪：$Farm（桌面「TK Farm」，面板 http://127.0.0.1:8765）"
} catch {
    Warn "tk-farm 没装好：$($_.Exception.Message)。不影响 TK Autopilot，检查网络后重新运行这条命令即可"
}

# ---------- 7. 检查、快捷方式、启动 ----------
Step "7/7 环境检查"
$oldEnc = [Console]::OutputEncoding
[Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONIOENCODING = "utf-8"   # 不然中文输出是乱码
& $vpy -m autopilot doctor | Out-Host
[Console]::OutputEncoding = $oldEnc
if (-not $Test) {
    $lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "TK Autopilot.lnk"
    $pub = Join-Path $env:PUBLIC "Desktop\TK Autopilot.lnk"
    if ((Test-Path $pub) -and -not (Test-Path $lnk)) { $lnk = $pub }      # 已经有公共桌面的快捷方式，就更新那个，不再多建一个
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
    $s.TargetPath = Join-Path $Dir ".venv\Scripts\pythonw.exe"
    $s.Arguments = "-m autopilot panel"
    $s.WorkingDirectory = $Dir
    $s.Description = "TK Autopilot 面板"
    $s.Save()
    Ok "桌面已建快捷方式「TK Autopilot」：$lnk（看不到就在桌面按 F5 刷新）"
    Start-Process (Join-Path $Dir ".venv\Scripts\pythonw.exe") -ArgumentList "-m", "autopilot", "panel" -WorkingDirectory $Dir
    Ok "面板正在打开：http://127.0.0.1:8767"
}
Write-Host "`n安装完成！以后双击桌面「TK Autopilot」打开面板。缺配乐、缺账号是正常的，按说明文档「第一次使用」配置。" -ForegroundColor Magenta
}
