"""音乐节拍检测（只用 numpy，不加依赖）：起音强度 → 估计速度（BPM）→ 动态规划找节拍点。

给「卡点重剪」用：切点落在节拍上，并且优先落在鼓点重的拍子上。
"""
import subprocess

import numpy as np

from . import core

SR = 22050
HOP = 512
FRAME = 2048


def load_audio(cfg, path, start=0.0, length=None):
    """ffmpeg 解码成单声道 float32"""
    args = [core.tool(cfg, "ffmpeg"), "-v", "error", "-ss", f"{max(start, 0):.3f}", "-i", str(path)]
    if length:
        args += ["-t", f"{length:.3f}"]
    args += ["-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    r = subprocess.run(args, capture_output=True, creationflags=core.NOWIN)
    if r.returncode != 0:
        raise RuntimeError("音乐解码失败：" + r.stderr.decode("utf-8", "replace")[-200:])
    return np.frombuffer(r.stdout, dtype=np.float32)


def onset_envelope(y):
    """频谱通量（各频段能量的正向变化之和），每 HOP 个采样一个值"""
    if len(y) < FRAME:
        return np.zeros(1)
    n = 1 + (len(y) - FRAME) // HOP
    idx = np.arange(FRAME)[None, :] + HOP * np.arange(n)[:, None]
    frames = y[idx] * np.hanning(FRAME)[None, :]
    mag = np.log1p(np.abs(np.fft.rfft(frames, axis=1)) * 10)
    flux = np.maximum(mag[1:] - mag[:-1], 0).sum(axis=1)
    env = np.concatenate([[0.0], flux])
    env = env - np.convolve(env, np.ones(16) / 16, mode="same")    # 去掉缓慢变化，只留「冲击」
    env = np.maximum(env, 0)
    return env / (env.max() or 1)


def tempo(env, lo=70, hi=180):
    """自相关估计每拍多少帧，偏好 120 BPM 附近"""
    fps = SR / HOP
    e = env - env.mean()
    ac = np.correlate(e, e, mode="full")[len(e) - 1:]
    lags = np.arange(int(fps * 60 / hi), int(fps * 60 / lo) + 1)
    lags = lags[lags < len(ac)]
    if not len(lags):
        return fps / 2
    bpm = 60 * fps / lags
    weight = np.exp(-0.5 * (np.log2(bpm / 120) / 0.9) ** 2)
    return float(lags[np.argmax(ac[lags] * weight)])


def track(env, period, tightness=100):
    """Ellis 动态规划节拍跟踪：节拍尽量落在起音强的地方，间隔尽量接近 period"""
    n = len(env)
    score = env.astype(float).copy()
    back = -np.ones(n, dtype=int)
    lo, hi = int(round(period / 2)), int(round(period * 2))
    for t in range(n):
        a, b = t - hi, t - lo
        if b < 0:
            continue
        prev = np.arange(max(a, 0), b + 1)
        cost = -tightness * np.log((t - prev) / period) ** 2
        cand = score[prev] + cost
        k = int(np.argmax(cand))
        if cand[k] > 0:
            score[t] += cand[k]
            back[t] = prev[k]
    # 从最后一个周期里分数最高的点往回找
    tail = np.arange(max(n - int(period), 0), n)
    t = int(tail[np.argmax(score[tail])]) if len(tail) else n - 1
    beats = []
    while t >= 0:
        beats.append(t)
        t = back[t]
    return np.array(beats[::-1])


def analyze(cfg, path, start=0.0, length=60.0):
    """返回 {bpm, beats: [秒（相对 start）], strength: [每拍起音强度 0~1]}"""
    y = load_audio(cfg, path, start, length)
    env = onset_envelope(y)
    period = tempo(env)
    b = track(env, period)
    fps = SR / HOP
    # 每拍附近 ±2 帧取最大起音，作为「这一拍有多重」
    st = [float(env[max(i - 2, 0):i + 3].max()) for i in b]
    off = FRAME / 2 / SR          # 第 i 帧的中心时刻（起音落在窗中间时通量最大）
    return {"bpm": round(60 * fps / period, 1), "beats": [round(i / fps + off, 3) for i in b], "strength": st,
            "length": len(y) / SR}


def cut_points(info, total, min_shot=1.2, max_shot=3.0, rng=None):
    """在 [0, total] 里挑切点：每次在 [上一刀+min_shot, 上一刀+max_shot] 的节拍里选鼓点最重的一拍。
    返回切点列表（含 0 和 total）。"""
    rng = rng or np.random.default_rng()
    beats = np.array(info["beats"])
    strength = np.array(info["strength"])
    cuts, last = [0.0], 0.0
    while True:
        if total - last <= max_shot:          # 剩下的不长，直接收尾
            break
        mask = (beats >= last + min_shot) & (beats <= last + max_shot) & (beats <= total - min_shot)
        if not mask.any():
            if total - last <= max_shot * 1.6:   # 找不到合适的拍子，剩下的不算太长就整段收尾
                break
            nxt = last + (min_shot + max_shot) / 2
        else:
            cand, s = beats[mask], strength[mask]
            s = s + rng.random(len(s)) * 0.15        # 加点随机，同一首歌每次也不完全一样
            nxt = float(cand[np.argmax(s)])
        if nxt >= total - 0.3:
            break
        cuts.append(round(nxt, 3))
        last = nxt
    cuts.append(round(total, 3))
    return cuts
