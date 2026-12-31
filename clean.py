#!/usr/bin/env python3
"""AudioClean — 独立音频清理工具（去噪、去背景音乐、清晰化）。

处理链（与已验证的 VoiceStudio 预处理流程一致，完全独立实现）：
  1. 取最安静的 3 秒窗口（RMS 最低的 5 个）拼接作为噪声样本；
  2. noisereduce 两轮频谱门限降噪：stationary=True + y_noise，再 stationary=False；
  3. ffmpeg 后处理：highpass=f=70、温和清晰化 EQ、loudnorm=I=-19:TP=-3:LRA=7、
     aresample=24000，输出 24kHz 单声道 PCM_16 WAV。
可选 --music：先以 Demucs (htdemucs) 分离人声，再执行降噪链路。

用法：
  venv/bin/python clean.py input.mp3 -o output.wav [--denoise 0.75] [--music] [--clarity]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

TARGET_SR = 24000
NOISE_WIN_S = 3.0
NOISE_HOP_S = 0.5
NOISE_N_WINDOWS = 5

ProgressCB = Callable[[str, int], None]


def _ffmpeg_bin() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if Path(candidate).is_file():
            return candidate
    raise RuntimeError("未找到 ffmpeg，请先安装或将其加入 PATH（本机推荐 /opt/homebrew/bin/ffmpeg）")


def _run(cmd: list[str], *, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=False, capture_output=capture, text=True)


def _log(msg: str, cb: ProgressCB | None, pct: int | None = None) -> None:
    p = pct if pct is not None else 0
    if cb is not None:
        cb(msg, p)
    if os.environ.get("AUDIOCLEAN_PROGRESS") == "1":
        # 供网页服务读取的结构化进度（stdout 留给 --json）
        print(f"[{p:3d}%] {msg}", file=sys.stderr, flush=True)
    elif cb is None:
        print(msg, file=sys.stderr, flush=True)


def decode_to_wav(src: Path, dst: Path, sr: int = TARGET_SR, channels: int = 1) -> None:
    """用 ffmpeg 解码任意可读格式到浮点 WAV（统一采样率与声道）。"""
    cmd = [
        _ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src), "-vn", "-map", "0:a:0",
        "-ac", str(channels), "-ar", str(sr),
        "-c:a", "pcm_f32le", str(dst),
    ]
    res = _run(cmd)
    if res.returncode != 0 or not dst.is_file():
        raise RuntimeError(f"无法读取音频 {src.name}：{res.stderr.strip() or 'ffmpeg 解码失败'}")


def load_mono(path: Path, sr: int = TARGET_SR) -> np.ndarray:
    """读取 WAV 为 float32 单声道，必要时以 soxr 重采样。"""
    import librosa

    y, file_sr = sf.read(str(path), dtype="float32", always_2d=True)
    y = y.mean(axis=1)
    if file_sr != sr:
        y = librosa.resample(y, orig_sr=file_sr, target_sr=sr, res_type="soxr_hq")
    return np.nan_to_num(y.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)


def estimate_noise(y: np.ndarray, sr: int,
                   win_s: float = NOISE_WIN_S,
                   hop_s: float = NOISE_HOP_S,
                   n_windows: int = NOISE_N_WINDOWS) -> np.ndarray:
    """取 RMS 最低的 5 个 3 秒窗口拼接，作为稳态噪声样本。"""
    win = int(win_s * sr)
    hop = int(hop_s * sr)
    if len(y) < win:
        return y.copy()

    candidates: list[tuple[float, int]] = []
    for start in range(0, len(y) - win + 1, hop):
        seg = y[start:start + win]
        rms = float(np.sqrt(np.mean(seg * seg)))
        candidates.append((rms, start))
    candidates.sort(key=lambda item: item[0])

    # 优先选择互不重叠的安静窗口，避免重复拼接同一段噪声
    picked: list[int] = []
    used: list[tuple[int, int]] = []
    for _, start in candidates:
        end = start + win
        if any(not (end <= s or start >= e) for s, e in used):
            continue
        picked.append(start)
        used.append((start, end))
        if len(picked) == n_windows:
            break
    # 极短音频可能凑不够 5 个不重叠窗口，按最低 RMS 补齐
    if len(picked) < n_windows:
        for _, start in candidates:
            if start in picked:
                continue
            picked.append(start)
            if len(picked) == n_windows:
                break

    noise = np.concatenate([y[s:s + win] for s in sorted(picked)]).astype(np.float32)
    return noise


def denoise_audio(y: np.ndarray, sr: int, strength: float,
                  cb: ProgressCB | None = None) -> np.ndarray:
    """两轮温和频谱门限降噪：strength=1.0 对应原验证参数 0.85 / 0.6。"""
    strength = max(0.0, min(1.0, float(strength)))
    if strength <= 0.001:
        _log("跳过降噪（强度 0）", cb, 45)
        return y

    import noisereduce as nr

    noise = estimate_noise(y, sr)
    _log(f"噪声估计完成：取 {len(noise) / sr:.1f} 秒最安静片段", cb, 30)

    # 第一轮：稳态噪声，使用安静窗口的噪声谱
    p1 = 0.85 * strength
    _log(f"第 1 轮降噪（稳态，强度 {p1:.2f}）...", cb, 38)
    out = nr.reduce_noise(
        y=y, sr=sr, stationary=True, y_noise=noise,
        prop_decrease=p1, n_std_thresh_stationary=1.5,
        freq_mask_smooth_hz=500, time_mask_smooth_ms=50,
        use_torch=False, n_jobs=1,
    )
    # 第二轮：非稳态噪声，轻柔收尾
    p2 = 0.60 * strength
    _log(f"第 2 轮降噪（非稳态，强度 {p2:.2f}）...", cb, 55)
    out = nr.reduce_noise(
        y=out.astype(np.float32), sr=sr, stationary=False,
        prop_decrease=p2, time_constant_s=2.0,
        freq_mask_smooth_hz=500, time_mask_smooth_ms=50,
        use_torch=False, n_jobs=1,
    )
    return np.asarray(out, dtype=np.float32)


def demucs_available() -> tuple[bool, str]:
    """检查本机 Demucs 与 htdemucs 模型缓存是否可用（离线）。"""
    cache = Path.home() / ".cache" / "huggingface" / "hub" / "models--adefossez--HTDemucs"
    snapshots = cache / "snapshots"
    has_weights = snapshots.is_dir() and any(
        p.suffix in {".safetensors", ".th"} for p in snapshots.rglob("*")
    )
    torch_cache = Path.home() / ".cache" / "torch" / "hub" / "checkpoints" / "955717e8-8726e21a.th"
    if not (has_weights or torch_cache.is_file()):
        return False, (
            "未找到 Demucs htdemucs 模型缓存（~/.cache/huggingface/hub/models--adefossez--HTDemucs）。"
            "请联网后运行一次 demucs 以下载模型，或使用「标准降噪 / 强力降噪」模式。"
        )
    try:
        import demucs  # noqa: F401
        import torch  # noqa: F401
        import torchaudio  # noqa: F401
    except Exception as exc:
        return False, f"Demucs 运行环境不可用：{exc}"
    return True, ""


def strip_music(src_wav: Path, work_dir: Path,
                cb: ProgressCB | None = None) -> Path:
    """用 Demucs 双stem分离，仅保留人声。src_wav 需为ffmpeg解码后的标准WAV。"""
    ok, reason = demucs_available()
    if not ok:
        raise RuntimeError(reason)

    # 离线模式：只使用本机缓存，不触发外网下载
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    _log("Demucs 正在分离背景音乐（CPU，可能需要数十秒）...", cb, 12)

    from demucs import separate

    out_dir = work_dir / "demucs_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        separate.main([
            "--two-stems=vocals", "-n", "htdemucs", "-d", "cpu",
            "-j", "1", "--out", str(out_dir), str(src_wav),
        ])
    except SystemExit as exc:
        if exc.code not in (0, None):
            raise RuntimeError(f"Demucs 分离失败（退出码 {exc.code}）") from exc
    except Exception as exc:
        raise RuntimeError(f"Demucs 分离失败：{exc}") from exc

    vocals = next(out_dir.rglob("vocals.wav"), None)
    if vocals is None:
        raise RuntimeError("Demucs 未生成 vocals.wav，请检查模型缓存是否完整")
    _log("人声分离完成", cb, 25)
    return vocals


def build_post_filter(clarity: bool) -> str:
    """温和后处理：70Hz 高通 + 可选清晰化 EQ + 响度归一化 + 24k 重采样。"""
    parts = ["highpass=f=70"]
    if clarity:
        # 削减浑浊低频、轻微提升 3kHz 清晰度与 6.5kHz 空气感（总幅度 ≤ 2dB，避免人声发硬）
        parts.append(
            "equalizer=f=240:width_type=q:width=1.0:g=-1.0,"
            "equalizer=f=3000:width_type=q:width=1.0:g=1.5,"
            "equalizer=f=6500:width_type=q:width=1.0:g=0.6"
        )
    parts.append("loudnorm=I=-19:TP=-3:LRA=7")
    parts.append("aresample=24000")
    return ",".join(parts)


def post_process(y: np.ndarray, dst: Path,
                 clarity: bool, cb: ProgressCB | None = None) -> None:
    """将降噪后的音频写过 ffmpeg 后处理链，输出 24kHz 单声道 PCM_16 WAV。"""
    _log(f"后处理：高通 / {'清晰化 / ' if clarity else ''}响度归一化 / 24kHz ...", cb, 72)
    with tempfile.TemporaryDirectory(prefix="audioclean-pre-") as td:
        pre = Path(td) / "pre.wav"
        sf.write(str(pre), np.clip(y, -0.999, 0.999), TARGET_SR, subtype="FLOAT")
        cmd = [
            _ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(pre), "-af", build_post_filter(clarity),
            "-ac", "1", "-ar", str(TARGET_SR), "-c:a", "pcm_s16le", str(dst),
        ]
        res = _run(cmd)
        if res.returncode != 0 or not dst.is_file():
            # 极短音频 loudnorm 可能失败，退回到峰值安全归一化
            peak = float(np.max(np.abs(y))) if len(y) else 0.0
            gain = min(1.0, 0.7 / max(peak, 1e-9))
            fallback = build_post_filter(clarity).replace(
                "loudnorm=I=-19:TP=-3:LRA=7", f"volume={gain:.4f},alimiter=limit=0.89"
            )
            cmd = [
                _ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(pre), "-af", fallback,
                "-ac", "1", "-ar", str(TARGET_SR), "-c:a", "pcm_s16le", str(dst),
            ]
            res = _run(cmd)
            if res.returncode != 0 or not dst.is_file():
                raise RuntimeError(f"ffmpeg 后处理失败：{res.stderr.strip()}")


def measure(path: Path) -> dict:
    """计算 RMS(dBFS) / 峰值(dBFS) / 综合响度(LUFS) / 时长 / 采样率。"""
    data, sr = sf.read(str(path), dtype="float64", always_2d=True)
    mono = data.mean(axis=1)
    rms = float(np.sqrt(np.mean(mono * mono))) if len(mono) else 0.0
    peak = float(np.max(np.abs(mono))) if len(mono) else 0.0
    duration = len(mono) / sr if sr else 0.0

    def db(x: float) -> float:
        return round(20.0 * math.log10(max(x, 1e-9)), 2)

    lufs = None
    res = _run([
        _ffmpeg_bin(), "-hide_banner", "-nostats", "-i", str(path),
        "-filter_complex", "ebur128=peak=true", "-f", "null", "-",
    ])
    blocks = re.findall(r"Integrated loudness:\s*\n\s*I:\s*([-\d.]+) LUFS", res.stderr)
    if blocks:
        lufs = float(blocks[-1])

    return {
        "rms_dbfs": db(rms),
        "peak_dbfs": db(peak),
        "lufs": lufs,
        "duration_s": round(duration, 3),
        "sample_rate": sr,
        "channels": int(data.shape[1]),
    }


def clean_file(src: Path, dst: Path,
               denoise: float = 0.75,
               music: bool = False,
               clarity: bool = True,
               cb: ProgressCB | None = None) -> dict:
    """完整清理流程，返回处理前后指标字典。"""
    src = Path(src).expanduser().resolve()
    dst = Path(dst).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"输入文件不存在：{src}")
    if not 0.0 <= denoise <= 1.0:
        raise ValueError("--denoise 必须在 0..1 之间")
    dst.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="audioclean-") as td:
        work = Path(td)
        _log(f"读取音频：{src.name}", cb, 5)

        # 解码为 44.1kHz 立体声（供 Demucs）或直接 24kHz 单声道
        decode_sr = 44100 if music else TARGET_SR
        decode_ch = 2 if music else 1
        decoded = work / "decoded.wav"
        decode_to_wav(src, decoded, sr=decode_sr, channels=decode_ch)
        before = measure(decoded)

        current = decoded
        if music:
            current = strip_music(decoded, work, cb)

        y = load_mono(current, TARGET_SR)
        y = denoise_audio(y, TARGET_SR, denoise, cb)

        tmp_out = work / "post.wav"
        post_process(y, tmp_out, clarity, cb)
        # 原子替换到目标路径
        shutil.copyfile(tmp_out, dst)

    after = measure(dst)
    _log("处理完成", cb, 100)
    return {"input": before, "output": after, "denoise": denoise,
            "music": music, "clarity": clarity}


def format_metrics(result: dict) -> str:
    a, b = result["input"], result["output"]
    lufs_in = f"{a['lufs']:.1f}" if a["lufs"] is not None else "N/A"
    lufs_out = f"{b['lufs']:.1f}" if b["lufs"] is not None else "N/A"
    lines = [
        "────────── 处理指标 ──────────",
        f"时长      : {b['duration_s']:.2f} s",
        f"输出格式  : {b['sample_rate']} Hz / {b['channels']} 声道 / PCM_16 WAV",
        f"RMS       : {a['rms_dbfs']:.2f} dBFS  →  {b['rms_dbfs']:.2f} dBFS",
        f"峰值      : {a['peak_dbfs']:.2f} dBFS  →  {b['peak_dbfs']:.2f} dBFS",
        f"综合响度  : {lufs_in} LUFS  →  {lufs_out} LUFS",
        f"降噪强度  : {result['denoise']:.2f} | 去背景音乐: {'是' if result['music'] else '否'} | 清晰化: {'是' if result['clarity'] else '否'}",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="音频清理：温和降噪、去背景音/杂音、清晰化，输出 24kHz 单声道 WAV"
    )
    parser.add_argument("input", help="输入音频文件（mp3/m4a/wav/mp4 等 ffmpeg 可读格式）")
    parser.add_argument("-o", "--output", required=True, help="输出 WAV 路径")
    parser.add_argument("--denoise", type=float, default=0.75,
                        help="降噪强度 0..1（默认 0.75；1.0 = 原验证参数 0.85/0.6）")
    parser.add_argument("--music", action="store_true",
                        help="先用 Demucs 分离人声，去除背景音乐（需要本机模型缓存）")
    parser.add_argument("--clarity", dest="clarity", action="store_true", default=True,
                        help="启用温和清晰化 EQ（默认开启）")
    parser.add_argument("--no-clarity", dest="clarity", action="store_false",
                        help="关闭清晰化 EQ，仅做降噪与响度归一化")
    parser.add_argument("--json", action="store_true", help="仅输出 JSON 结果（便于程序调用）")
    args = parser.parse_args(argv)

    if not 0.0 <= args.denoise <= 1.0:
        parser.error("--denoise 必须在 0..1 之间")

    def cb(msg: str, pct: int) -> None:
        if not args.json:
            print(f"[{pct:3d}%] {msg}", flush=True)

    try:
        result = clean_file(
            args.input, args.output,
            denoise=args.denoise, music=args.music,
            clarity=args.clarity, cb=cb,
        )
    except Exception as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"处理失败：{exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"ok": True, "output": str(Path(args.output).resolve()),
                          "metrics": result}, ensure_ascii=False))
    else:
        print(format_metrics(result))
        print(f"已输出：{Path(args.output).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
