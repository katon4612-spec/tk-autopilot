"""Windows 计划任务：每天定时跑流水线（python -m autopilot daily）。"""
import base64, json, pathlib, subprocess, sys

from . import core

TASK = "TKAutopilotDaily"


def ps(script):
    script = "$ProgressPreference='SilentlyContinue';" + script
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=core.NOWIN)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def state():
    if sys.platform != "win32":
        return {"enabled": False, "time": "", "note": "只支持 Windows 计划任务；其他系统请用 cron 跑 python -m autopilot daily"}
    code, out = ps(f"$t=Get-ScheduledTask -TaskName {TASK} -ErrorAction SilentlyContinue; if($t){{$i=$t|Get-ScheduledTaskInfo;"
                   f"[pscustomobject]@{{state=[string]$t.State;at=$t.Triggers[0].StartBoundary;next=[string]$i.NextRunTime;last=[string]$i.LastRunTime;result=$i.LastTaskResult}}|ConvertTo-Json}}")
    try:
        d = json.loads(out.split("#< CLIXML")[0].strip())
        d["time"] = (d.get("at") or "")[11:16]
        d["enabled"] = d.get("state") != "Disabled"
        return d
    except Exception:
        return {"enabled": False, "time": ""}


def set_daily(t, enabled):
    if not enabled:
        ps(f"Unregister-ScheduledTask -TaskName {TASK} -Confirm:$false -ErrorAction SilentlyContinue")
        return "已关闭每日自动运行"
    if len(t) != 5 or t[2] != ":":
        raise ValueError("时间格式是 HH:MM")
    exe = pathlib.Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    exe = w if w.exists() else exe
    script = (f"$a=New-ScheduledTaskAction -Execute '{exe}' -Argument '-m autopilot daily' -WorkingDirectory '{core.ROOT}';"
              f"$tr=New-ScheduledTaskTrigger -Daily -At '{t}';"
              f"$s=New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 5);"
              f"Register-ScheduledTask -TaskName {TASK} -Action $a -Trigger $tr -Settings $s -Force | Out-Null; 'ok'")
    code, out = ps(script)
    if "ok" not in out:
        raise RuntimeError("设置计划任务失败：" + out.strip()[-300:])
    return f"已设为每天 {t} 自动运行流水线"
