"""Google Flow 純雲端版成片組裝（無本機 ComfyUI／無本機配音）：
直接採用 Google Flow 生成之影片與原生聲音（<shot_id>/flow_raw.mp4），
燒錄底部置中字幕、單次濾鏡無縫串接（消除分段 AAC -c copy 的 0.125s 時間洞與頓挫）、
支援依場景變化與語音安全區自動或手動套用平滑轉場（xfade 柔化／跨場漸黑＋acrossfade 音場橋接）與單曲／多段劇情配樂（bgm_cues＋人聲 sidechain 自動壓低），
統一 1920x1080 @ 24fps CFR 與 -16 LUFS 響度，輸出 1080p 成片、手機版與 1fps 審查圖。

用法：
  python assemble_flow.py shots.json --work-dir . --out-dir ./cut [--font path/to/font.otf] [--title 片名]
         [--intro card_intro.png --intro-sec 2.5] [--outro card_outro.png --outro-sec 6.0]
         [--transition-mode auto|none|dissolve|fade] [--transition-sec 0.25] [--scene-fade-sec 0.50]
         [--bgm bgm.wav --bgm-vol 0.22]   # 亦可在 shots.json 頂層以 bgm_cues 依劇情片段配置多段配樂
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_VALID_XFADE = {
    "fade", "fadeblack", "fadewhite", "fadefast", "fadeslow", "fadegrays",
    "smoothleft", "smoothright", "smoothup", "smoothdown",
    "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown",
    "circleopen", "circleclose", "circlecrop", "rectcrop",
    "horzopen", "horzclose", "vertopen", "vertclose",
    "distance", "hblur", "radial", "pixelize", "zoomin",
    "coverleft", "coverright", "revealleft", "revealright",
}
_TRANSITION_ALIASES = {
    "cut": "cut",
    "none": "cut",
    "hard": "cut",
    "dissolve": "fade",
    "crossfade": "fade",
    "cross": "fade",
    "soft": "fade",
    "dip_black": "fadeblack",
    "fade_black": "fadeblack",
    "black": "fadeblack",
    "dip_white": "fadewhite",
    "fade_white": "fadewhite",
    "flash": "fadewhite",
}
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass
class _SegmentInfo:
    label: str
    path: Path
    is_image: bool
    is_card: bool
    exact_dur: float
    frames: int
    has_audio: bool
    dialogue: str
    scene: str
    explicit_transition: str | None
    explicit_transition_sec: float | None
    speech_start: float
    speech_end: float
    head_rgb: tuple[float, float, float]
    tail_rgb: tuple[float, float, float]
    head_luma: float
    tail_luma: float


@dataclass
class _BgmCue:
    path: Path | None  # None 代表該段落刻意靜音留白
    start: float
    end: float
    vol: float
    crossfade: float
    fade_in: float | None
    fade_out: float | None
    mood: str
    span_label: str
    dur: float = 0.0
    mean_db: float = -18.0


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        cwd=str(cwd) if cwd else None,
    )
    if res.returncode != 0:
        raise RuntimeError(f"指令失敗 ({res.returncode}): {' '.join(cmd)}\n{res.stderr}")


def _probe_video_info(media_path: Path) -> tuple[float, int, bool]:
    """回傳 (對齊 24fps 整數幀後的秒數, 幀數, 是否有音訊軌)。"""
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,nb_frames,duration",
            "-of", "json", str(media_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe 失敗: {res.stderr.strip()}")
    data = json.loads(res.stdout)
    v_streams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    a_streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if not v_streams:
        raise RuntimeError(f"找不到視訊串流: {media_path}")

    v0 = v_streams[0]
    fmt_dur = float(data.get("format", {}).get("duration") or v0.get("duration") or 0.0)
    nb_frames_raw = v0.get("nb_frames")
    if nb_frames_raw and str(nb_frames_raw).isdigit() and int(nb_frames_raw) > 0:
        frames = int(nb_frames_raw)
    else:
        frames = max(1, round(fmt_dur * 24.0))
    exact_dur = frames / 24.0
    return exact_dur, frames, bool(a_streams)


def _probe_duration(media_path: Path) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(media_path)],
        capture_output=True, text=True, check=False,
    )
    return float(res.stdout.strip() or 0.0)


def _probe_mean_db(media_path: Path) -> float:
    """使用 ffmpeg volumedetect 量測音訊平均響度 (dB)，失敗時回傳預設 -18.0。"""
    res = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(media_path), "-af", "volumedetect", "-f", "null", os.devnull],
        capture_output=True, text=True, check=False,
    )
    m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", res.stderr)
    return float(m.group(1)) if m else -18.0


def _render_looped_cue_wav(
    bgm_path: Path,
    bgm_dur: float,
    bgm_mean_db: float,
    cue_dur: float,
    bgm_vol: float,
    fade_in_sec: float,
    fade_out_sec: float,
    dst_wav: Path,
) -> None:
    """用獨立輸入串接無縫循環配樂（避免 asplit+acrossfade 死鎖）、修整頻段與頭尾淡入淡出，輸出單段 cue WAV。"""
    safe_dur = max(0.5, bgm_dur)
    cross_d = min(1.5, safe_dur * 0.25)
    step = max(0.5, safe_dur - cross_d)
    repeats = 1 if safe_dur >= cue_dur else max(2, math.ceil((cue_dur - cross_d) / step) + 1)

    inputs: list[str] = []
    fc_parts: list[str] = []
    for i in range(repeats):
        inputs.extend(["-i", str(bgm_path)])
        fc_parts.append(
            f"[{i}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS[bm{i}]"
        )

    if repeats == 1:
        fc_parts.append("[bm0]acopy[bgm_loop]")
    else:
        cur_b = "[bm0]"
        for i in range(1, repeats):
            out_b = "[bgm_loop]" if i == repeats - 1 else f"[bmx{i}]"
            fc_parts.append(f"{cur_b}[bm{i}]acrossfade=d={cross_d:.3f}:c1=tri:c2=tri,asetpts=PTS-STARTPTS{out_b}")
            cur_b = out_b

    # 先將配樂對齊一致底噪基準（約 -28.5 dB @ bgm_vol=0.22），避開不同音樂本身錄音大小差異過大
    target_bed_db = -28.5 + 20.0 * math.log10(max(0.05, bgm_vol / 0.22))
    gain_db = max(-36.0, min(12.0, target_bed_db - bgm_mean_db))

    fin = max(0.0, min(fade_in_sec, cue_dur * 0.45))
    fout = max(0.0, min(fade_out_sec, cue_dur * 0.45))
    if fin + fout > cue_dur > 0.05:
        scale = cue_dur / (fin + fout)
        fin *= scale
        fout *= scale

    chain = [
        f"atrim=0:{cue_dur:.6f}",
        "asetpts=PTS-STARTPTS",
        "highpass=f=70",
        "equalizer=f=2200:t=q:w=1.2:g=-3.0",
        f"volume={gain_db:.2f}dB",
    ]
    if fin >= 0.02:
        chain.append(f"afade=t=in:st=0:d={fin:.3f}:curve=tri")
    if fout >= 0.02:
        fade_out_st = max(0.0, cue_dur - fout)
        chain.append(f"afade=t=out:st={fade_out_st:.6f}:d={fout:.3f}:curve=tri")

    fc_parts.append(f"[bgm_loop]{','.join(chain)}[abgm_bed]")
    _run([
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(fc_parts),
        "-map", "[abgm_bed]", "-c:a", "pcm_s16le", "-ar", "48000", str(dst_wav),
    ])


def _prepare_bgm_bed_wav(
    bgm_cues: list[_BgmCue],
    total_dur: float,
    tmp_dir: Path,
    dst_wav: Path,
) -> bool:
    """依劇情段落組裝單段或多段平滑交接的 BGM 音床；若全片為靜音留白則回傳 False。"""
    audible = [c for c in bgm_cues if c.path is not None and c.end > c.start + 0.05]
    if not audible:
        return False

    # 計算各段前後是否緊鄰另一段有聲 BGM，決定交叉淡入淡出或獨立淡入淡出
    render_items: list[tuple[_BgmCue, float, float, float, float]] = []
    for idx, cue in enumerate(audible):
        prev_cue = audible[idx - 1] if idx > 0 else None
        next_cue = audible[idx + 1] if idx + 1 < len(audible) else None

        in_cross = 0.0
        if prev_cue is not None and abs(cue.start - prev_cue.end) <= 0.15:
            cf = min(cue.crossfade, prev_cue.crossfade)
            max_span = min(cue.end - cue.start, prev_cue.end - prev_cue.start) * 0.45
            in_cross = max(0.0, min(cf, max_span))

        out_cross = 0.0
        if next_cue is not None and abs(next_cue.start - cue.end) <= 0.15:
            cf = min(cue.crossfade, next_cue.crossfade)
            max_span = min(cue.end - cue.start, next_cue.end - next_cue.start) * 0.45
            out_cross = max(0.0, min(cf, max_span))

        ext_start = max(0.0, cue.start - in_cross * 0.5)
        ext_end = min(total_dur, cue.end + out_cross * 0.5)
        cue_len = ext_end - ext_start
        if cue_len <= 0.05:
            continue

        default_fin = 0.60 if ext_start <= 0.05 else 0.45
        default_fout = 2.20 if ext_end >= total_dur - 0.15 else 0.80
        fin = in_cross if in_cross > 0.02 else (cue.fade_in if cue.fade_in is not None else default_fin)
        fout = out_cross if out_cross > 0.02 else (cue.fade_out if cue.fade_out is not None else default_fout)
        render_items.append((cue, ext_start, cue_len, fin, fout))

    if not render_items:
        return False

    if len(render_items) == 1 and render_items[0][1] <= 0.005 and abs(render_items[0][2] - total_dur) <= 0.05:
        c0, _, clen0, fin0, fout0 = render_items[0]
        assert c0.path is not None
        _render_looped_cue_wav(c0.path, c0.dur, c0.mean_db, total_dur, c0.vol, fin0, fout0, dst_wav)
        return True

    cue_wavs: list[tuple[Path, float]] = []
    for idx, (cue, st_sec, clen, fin, fout) in enumerate(render_items):
        assert cue.path is not None
        cue_wav = tmp_dir / f"bgm_cue_{idx:02d}.wav"
        _render_looped_cue_wav(cue.path, cue.dur, cue.mean_db, clen, cue.vol, fin, fout, cue_wav)
        cue_wavs.append((cue_wav, st_sec))

    inputs: list[str] = ["-f", "lavfi", "-t", f"{total_dur:.6f}", "-i", "anullsrc=r=48000:cl=stereo"]
    fc_parts: list[str] = ["[0:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[base]"]
    mix_labels = ["[base]"]
    for idx, (cwav, st_sec) in enumerate(cue_wavs, 1):
        inputs.extend(["-i", cwav.name])
        delay_ms = max(0, round(st_sec * 1000.0))
        if delay_ms > 0:
            fc_parts.append(
                f"[{idx}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"adelay={delay_ms}|{delay_ms},apad=whole_dur={total_dur:.6f},atrim=0:{total_dur:.6f}[mc{idx}]"
            )
        else:
            fc_parts.append(
                f"[{idx}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad=whole_dur={total_dur:.6f},atrim=0:{total_dur:.6f}[mc{idx}]"
            )
        mix_labels.append(f"[mc{idx}]")

    fc_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
        f"atrim=0:{total_dur:.6f},asetpts=PTS-STARTPTS[abgm_bed]"
    )
    _run([
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(fc_parts),
        "-map", "[abgm_bed]", "-c:a", "pcm_s16le", "-ar", "48000", str(dst_wav),
    ], cwd=tmp_dir)
    return True


def _mix_bgm_with_ducking(src_mp4: Path, bgm_bed_wav: Path, dst_mp4: Path) -> None:
    """在串接完成的成片上以 stream copy 視訊方式混入 bgm_bed.wav，並以前景原音作 sidechain 自動壓低背景音樂。"""
    fc = (
        "[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asplit=2[a_fg][a_sc];"
        "[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[abgm_bed];"
        "[abgm_bed][a_sc]sidechaincompress=threshold=0.045:ratio=4.5:attack=40:release=420:makeup=1:knee=4:detection=rms[abgm_duck];"
        "[a_fg][abgm_duck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,asetpts=PTS-STARTPTS[aout]"
    )
    _run([
        "ffmpeg", "-y", "-i", str(src_mp4), "-i", str(bgm_bed_wav),
        "-filter_complex", fc,
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-ar", "48000", "-b:a", "192k", str(dst_mp4),
    ])


def _rms_db(samples: tuple[int, ...]) -> float:
    if not samples:
        return -99.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0
    return 20.0 * math.log10(rms) if rms > 1e-9 else -99.0


def _probe_audio_speech_window(media_path: Path, dur: float) -> tuple[float, float]:
    """量測音訊有效人聲／主音區間 (speech_start, speech_end)，用於保護轉場不切字。"""
    res = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(media_path), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True, check=False,
    )
    if res.returncode != 0 or len(res.stdout) < 1600:
        return dur, 0.0
    samples = struct.unpack("<" + "h" * (len(res.stdout) // 2), res.stdout[: (len(res.stdout) // 2) * 2])
    sr = 16000
    win = int(sr * 0.10)  # 100ms 視窗，過濾單點機械爆音與極輕微底噪
    if len(samples) < win:
        return dur, 0.0
    dbs = [_rms_db(samples[i:i + win]) for i in range(0, len(samples) - win + 1, win)]
    peak_db = max(dbs) if dbs else -99.0
    if peak_db < -45.0:
        return dur, 0.0
    # 以峰值往下降 13 dB（最低不低於 -32 dB）分離人聲主體與環境雨聲／機電底噪
    thr = max(-32.0, peak_db - 13.0)
    active = [idx for idx, db in enumerate(dbs) if db >= thr]
    if not active:
        return dur, 0.0
    return active[0] * 0.10, min(dur, (active[-1] + 1) * 0.10)


def _rgb_stats(raw_bytes: bytes) -> tuple[tuple[float, float, float], float]:
    if len(raw_bytes) < 3:
        return (0.0, 0.0, 0.0), 0.0
    n = len(raw_bytes) // 3
    r = sum(raw_bytes[0::3][:n]) / n
    g = sum(raw_bytes[1::3][:n]) / n
    b = sum(raw_bytes[2::3][:n]) / n
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    return (r, g, b), luma


def _probe_boundary_visuals(media_path: Path, is_image: bool) -> tuple[tuple[float, float, float], float, tuple[float, float, float], float]:
    """萃取首幀與末幀的平均 RGB 與亮度，供自動判斷跨場明暗跳轉。"""
    head_res = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(media_path), "-frames:v", "1", "-vf", "scale=16:9,format=rgb24", "-f", "rawvideo", "-"],
        capture_output=True, check=False,
    )
    frame_bytes = 16 * 9 * 3
    head_rgb, head_luma = _rgb_stats(head_res.stdout[:frame_bytes])
    if is_image:
        return head_rgb, head_luma, head_rgb, head_luma

    tail_res = subprocess.run(
        ["ffmpeg", "-v", "error", "-sseof", "-0.15", "-i", str(media_path), "-vf", "scale=16:9,format=rgb24", "-f", "rawvideo", "-"],
        capture_output=True, check=False,
    )
    tail_raw = tail_res.stdout
    if len(tail_raw) >= frame_bytes:
        tail_raw = tail_raw[-(len(tail_raw) // frame_bytes) * frame_bytes:]
        tail_raw = tail_raw[-frame_bytes:]
        tail_rgb, tail_luma = _rgb_stats(tail_raw)
    else:
        tail_rgb, tail_luma = head_rgb, head_luma
    return head_rgb, head_luma, tail_rgb, tail_luma


def _resolve_font(user_font: str | None) -> Path | None:
    candidates = []
    if user_font:
        candidates.append(Path(user_font).expanduser())
    here = Path(__file__).resolve()
    for base in (here.parents[2], Path.cwd(), Path(os.environ.get("AI_ROOT", r"C:\AI"))):
        candidates.append(base / "字型庫" / "源石黑體" / "GenSekiGothic2TW-B.otf")
        candidates.append(base / "fonts" / "GenSekiGothic2TW-B.otf")
    if os.name == "nt":
        candidates.append(Path(r"C:\Windows\Fonts\msjhbd.ttc"))
    else:
        candidates.append(Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"))
    for p in candidates:
        if p.is_file():
            return p.resolve()
    return None


def _validate_safe_filename(name: str, label: str = "名稱") -> str:
    """確保字串只代表單一安全檔名／目錄名（擋路徑穿越、尾端句點/空白、特殊字元及 Windows 保留名稱）。"""
    raw = name or ""
    cleaned = raw.strip()
    stem = cleaned.split(".")[0].upper() if cleaned else ""
    if (
        not cleaned
        or raw != cleaned
        or cleaned.endswith(".")
        or cleaned in (".", "..")
        or any(sep in cleaned for sep in ("/", "\\", "\x00"))
        or re.search(r'[<>:"|?*\x00-\x1f]', cleaned)
        or Path(cleaned).name != cleaned
        or stem in _WIN_RESERVED
    ):
        raise ValueError(f"不安全的{label}（禁止路徑、尾端句點/空白、特殊字元或系統保留名稱）: {name!r}")
    return cleaned


def _normalize_transition_name(raw: str | None) -> str | None:
    if raw is None:
        return None
    key = raw.strip().lower()
    if not key:
        return None
    mapped = _TRANSITION_ALIASES.get(key, key)
    if mapped != "cut" and mapped not in _VALID_XFADE:
        raise ValueError(f"不支援的轉場類型: {raw!r}（可用如 cut, dissolve, fadeblack, smoothleft 等）")
    return mapped


def _quantize_frames(sec: float) -> tuple[int, float]:
    frames = max(0, round(sec * 24.0))
    return frames, frames / 24.0


def _plan_transitions(
    segments: list[_SegmentInfo],
    mode: str,
    default_tr_sec: float,
    default_scene_sec: float,
) -> list[tuple[str, float, str]]:
    """為相鄰片段規劃 (xfade類型或'cut', 轉場秒數, 決策理由)。確保音畫同步且絕不切斷對白。"""
    plans: list[tuple[str, float, str]] = []
    for i in range(len(segments) - 1):
        a = segments[i]
        b = segments[i + 1]
        reason = ""

        if b.explicit_transition is not None:
            tr = b.explicit_transition
            if tr == "cut":
                req_sec = 0.0
            elif b.explicit_transition_sec is not None:
                req_sec = b.explicit_transition_sec
            else:
                req_sec = default_scene_sec if tr in ("fadeblack", "fadewhite") else default_tr_sec
            reason = "shots.json 指定"
        elif mode == "none":
            tr, req_sec, reason = "cut", 0.0, "停用轉場"
        elif mode == "dissolve":
            tr, req_sec, reason = "fade", default_tr_sec, "全域柔切"
        elif mode == "fade":
            tr, req_sec, reason = "fadeblack", default_scene_sec, "全域漸黑"
        else:
            # auto 模式：區分片頭尾字卡、跨場亮度跳轉、與同場柔順銜接
            luma_diff = abs(a.tail_luma - b.head_luma)
            rgb_dist = math.sqrt(sum((x - y) ** 2 for x, y in zip(a.tail_rgb, b.head_rgb)))
            if a.is_card or b.is_card:
                tr, req_sec = "fadeblack", min(default_scene_sec, 0.45)
                reason = "字卡銜接"
            elif (a.scene and b.scene and a.scene != b.scene) or luma_diff >= 18.0 or rgb_dist >= 32.0:
                tr, req_sec = "fadeblack", default_scene_sec
                if a.scene and b.scene and a.scene != b.scene:
                    reason = f"跨場 {a.scene}->{b.scene}"
                else:
                    reason = f"跨場明暗差 ΔY={luma_diff:.1f}"
            else:
                tr, req_sec = "fade", default_tr_sec
                reason = f"同場柔接 ΔY={luma_diff:.1f}"

        if tr == "cut" or req_sec <= 0.0:
            plans.append(("cut", 0.0, reason or "硬切"))
            continue

        # 安全重疊邊界：有對白鏡頭保護講話起訖點不進轉場重疊區；無對白/字卡保留餘韻但不過度吃鏡長
        if a.dialogue:
            avail_tail = max(0.0, a.exact_dur - a.speech_end - 0.12)
        else:
            avail_tail = min(0.65, a.exact_dur * 0.35)

        if b.dialogue:
            avail_head = max(0.0, b.speech_start - 0.10)
        else:
            avail_head = min(0.65, b.exact_dur * 0.35)

        cap_dur = min(req_sec, a.exact_dur * 0.35, b.exact_dur * 0.35, max(0.0, min(avail_tail, avail_head)))
        t_frames, t_sec = _quantize_frames(cap_dur)
        # 轉場少於 4 格（0.167s）視覺上近乎硬切且容易生半透明殘影，直接退回乾淨硬切以保對白完整
        if t_frames < 4:
            plans.append(("cut", 0.0, f"保護對白退回硬切 (安全裕度不足: {cap_dur:.2f}s)"))
        else:
            plans.append((tr, t_sec, f"{reason} ({t_frames}f)"))

    return plans


def _append_video_segment_filter(
    fc_lines: list[str],
    input_idx: int,
    seg_idx: int,
    seg: _SegmentInfo,
    drawtext_expr: str = "",
    fade_in_sec: float = 0.0,
    fade_out_sec: float = 0.0,
    audio_fade_in: float = 0.015,
    audio_fade_out: float = 0.025,
) -> None:
    """把一段影片串流規格化並鎖齊精確音畫長度，寫入 filter_complex 片段。"""
    vf_parts = [
        "scale=1920:1080:force_original_aspect_ratio=decrease",
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2",
        "fps=24",
        "format=yuv420p",
    ]
    if fade_in_sec > 0 and seg.exact_dur > fade_in_sec:
        vf_parts.append(f"fade=t=in:st=0:d={fade_in_sec:.3f}")
    if fade_out_sec > 0 and seg.exact_dur > fade_out_sec:
        vf_parts.append(f"fade=t=out:st={seg.exact_dur - fade_out_sec:.3f}:d={fade_out_sec:.3f}")
    if drawtext_expr:
        vf_parts.append(drawtext_expr)
    vf_parts.extend(["setpts=PTS-STARTPTS", "settb=1/24"])
    fc_lines.append(f"[{input_idx}:v:0]{','.join(vf_parts)}[v{seg_idx}]")

    if seg.has_audio:
        af_out_st = max(0.0, seg.exact_dur - audio_fade_out)
        fc_lines.append(
            f"[{input_idx}:a:0]"
            "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            "asetpts=PTS-STARTPTS,"
            f"atrim=0:{seg.exact_dur:.6f},apad=whole_dur={seg.exact_dur:.6f},"
            f"afade=t=in:st=0:d={audio_fade_in:.3f},afade=t=out:st={af_out_st:.6f}:d={audio_fade_out:.3f}"
            f"[a{seg_idx}]"
        )
    else:
        fc_lines.append(f"anullsrc=r=48000:cl=stereo:d={seg.exact_dur:.6f}[a{seg_idx}]")


def _normalize_final_loudness(src_mp4: Path, dst_mp4: Path) -> None:
    """兩段式 loudnorm 將串接後的成片精準校準至 -16 LUFS（僅重編碼音軌、視訊 stream copy）。"""
    probe_res = subprocess.run(
        [
            "ffmpeg", "-y", "-i", str(src_mp4),
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-f", "null", os.devnull,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    m = re.search(r"\{\s*\"input_i\"\s*:.*?\}", probe_res.stderr, re.S)
    if not m:
        shutil.copy2(src_mp4, dst_mp4)
        return
    stats = json.loads(m.group(0))
    try:
        in_i = float(stats["input_i"])
    except (KeyError, ValueError, TypeError):
        shutil.copy2(src_mp4, dst_mp4)
        return
    if not math.isfinite(in_i) or in_i <= -69.0:
        shutil.copy2(src_mp4, dst_mp4)
        return

    af = (
        f"loudnorm=I=-16:TP=-1.5:LRA=11:"
        f"measured_I={stats['input_i']}:"
        f"measured_TP={stats['input_tp']}:"
        f"measured_LRA={stats['input_lra']}:"
        f"measured_thresh={stats['input_thresh']}:"
        f"offset={stats['target_offset']}:linear=true"
    )
    _run([
        "ffmpeg", "-y", "-i", str(src_mp4),
        "-c:v", "copy", "-af", af,
        "-c:a", "aac", "-ar", "48000", "-b:a", "192k", str(dst_mp4),
    ])


def _inspect_card_or_clip(
    label: str,
    path: Path,
    dur_sec: float,
    dialogue: str = "",
    scene: str = "",
    explicit_transition: str | None = None,
    explicit_transition_sec: float | None = None,
    is_card: bool = False,
) -> _SegmentInfo:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"{label}: 找不到檔案 {resolved}")
    is_img = resolved.suffix.lower() in _IMAGE_EXTS
    if is_img:
        frames = max(1, round(dur_sec * 24.0))
        exact_dur = frames / 24.0
        has_audio = False
        sp_s, sp_e = exact_dur, 0.0
    else:
        exact_dur, frames, has_audio = _probe_video_info(resolved)
        sp_s, sp_e = _probe_audio_speech_window(resolved, exact_dur) if has_audio else (exact_dur, 0.0)
    h_rgb, h_luma, t_rgb, t_luma = _probe_boundary_visuals(resolved, is_img)
    return _SegmentInfo(
        label=label,
        path=resolved,
        is_image=is_img,
        is_card=is_card,
        exact_dur=exact_dur,
        frames=frames,
        has_audio=has_audio,
        dialogue=dialogue,
        scene=scene,
        explicit_transition=_normalize_transition_name(explicit_transition),
        explicit_transition_sec=explicit_transition_sec,
        speech_start=sp_s,
        speech_end=sp_e,
        head_rgb=h_rgb,
        tail_rgb=t_rgb,
        head_luma=h_luma,
        tail_luma=t_luma,
    )


def _resolve_bgm_path(raw_file: object, base_dir: Path) -> Path | None:
    s = str(raw_file or "").strip()
    if s.lower() in ("", "none", "off", "silence", "null"):
        return None
    cand = Path(s).expanduser()
    if not cand.is_absolute():
        cand = base_dir / cand
    resolved = cand.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"找不到背景音樂檔: {resolved}")
    return resolved


def _resolve_bgm_cues(
    spec: dict,
    shots_dir: Path,
    cli_bgm: str | None,
    cli_bgm_vol: float | None,
    segments: list[_SegmentInfo],
    boundaries: list[tuple[str, float, str]],
) -> list[_BgmCue]:
    """依據實際剪接轉場後的片段時間軸，解析單曲或多段劇情配樂 cue 區間。"""
    default_vol = float(cli_bgm_vol if cli_bgm_vol is not None else (spec.get("bgm_vol") or 0.22))
    if cli_bgm is not None:
        p = _resolve_bgm_path(cli_bgm, shots_dir)
        if p is None:
            return []
        raw_cues: list[dict] = [{"file": str(p), "vol": default_vol}]
    elif isinstance(spec.get("bgm_cues"), list) and spec["bgm_cues"]:
        raw_cues = list(spec["bgm_cues"])
    elif isinstance(spec.get("bgm"), list) and spec["bgm"]:
        raw_cues = list(spec["bgm"])
    else:
        p = _resolve_bgm_path(spec.get("bgm"), shots_dir)
        if p is None:
            return []
        raw_cues = [{"file": str(p), "vol": default_vol}]

    # 算好每段在最終輸出時間軸上的真實邊界（轉場取重疊中點為切換邊界）
    seg_starts: list[float] = []
    seg_ends: list[float] = []
    cur_t = 0.0
    for idx, seg in enumerate(segments):
        ov_out = boundaries[idx][1] if idx < len(boundaries) else 0.0
        st = cur_t
        ed = cur_t + seg.exact_dur
        seg_starts.append(st)
        seg_ends.append(ed)
        cur_t = ed - ov_out
    total_dur = max((seg_ends[-1] if seg_ends else 0.0), cur_t)

    cut_starts: list[float] = []
    cut_ends: list[float] = []
    for idx in range(len(segments)):
        ov_in = boundaries[idx - 1][1] if idx > 0 else 0.0
        ov_out = boundaries[idx][1] if idx < len(boundaries) else 0.0
        cut_starts.append(0.0 if idx == 0 else seg_starts[idx] + ov_in * 0.5)
        cut_ends.append(total_dur if idx == len(segments) - 1 else seg_ends[idx] - ov_out * 0.5)

    label_to_idx = {seg.label.upper(): idx for idx, seg in enumerate(segments)}

    def _find_idx(shot_ref: str) -> int:
        key = shot_ref.strip().upper()
        if key not in label_to_idx:
            raise ValueError(f"bgm_cues 找不到對應鏡號: {shot_ref!r}（可用：{', '.join(s.label for s in segments)}）")
        return label_to_idx[key]

    resolved_cues: list[_BgmCue] = []
    probe_cache: dict[Path, tuple[float, float]] = {}

    for c_idx, item in enumerate(raw_cues):
        if not isinstance(item, dict):
            raise ValueError(f"bgm_cues 第 {c_idx + 1} 筆格式錯誤（必須為物件）")
        raw_file = item.get("file") or item.get("path") or item.get("bgm") or item.get("src")
        cue_path = _resolve_bgm_path(raw_file, shots_dir)

        from_ref = item.get("from_shot") or item.get("from")
        to_ref = item.get("to_shot") or item.get("to")
        span_parts: list[str] = []

        if item.get("start") is not None:
            st_sec = float(item["start"])
        elif from_ref:
            i_from = _find_idx(str(from_ref))
            st_sec = cut_starts[i_from]
            span_parts.append(segments[i_from].label)
        elif resolved_cues:
            st_sec = resolved_cues[-1].end
        else:
            st_sec = 0.0

        if item.get("end") is not None:
            ed_sec = float(item["end"])
        elif to_ref:
            i_to = _find_idx(str(to_ref))
            ed_sec = cut_ends[i_to]
            span_parts.append(segments[i_to].label)
        elif len(raw_cues) == 1:
            ed_sec = total_dur
        else:
            ed_sec = -1.0  # 稍後自動補齊到下一段起點或片尾

        if from_ref and to_ref:
            span_label = f"{segments[_find_idx(str(from_ref))].label}..{segments[_find_idx(str(to_ref))].label}"
        elif from_ref:
            span_label = f"{segments[_find_idx(str(from_ref))].label}.."
        elif to_ref:
            span_label = f"..{segments[_find_idx(str(to_ref))].label}"
        else:
            span_label = f"{st_sec:.1f}s"

        cue_vol = float(item["vol"]) if item.get("vol") is not None else default_vol
        cue_cf = float(item["crossfade"]) if item.get("crossfade") is not None else 1.20
        cue_fin = float(item["fade_in"]) if item.get("fade_in") is not None else None
        cue_fout = float(item["fade_out"]) if item.get("fade_out") is not None else None
        mood = str(item.get("mood") or item.get("note") or "").strip()

        c_dur, c_db = (0.0, -18.0)
        if cue_path is not None:
            if cue_path not in probe_cache:
                probe_cache[cue_path] = (_probe_duration(cue_path), _probe_mean_db(cue_path))
            c_dur, c_db = probe_cache[cue_path]

        resolved_cues.append(_BgmCue(
            path=cue_path,
            start=max(0.0, st_sec),
            end=ed_sec,
            vol=cue_vol,
            crossfade=max(0.0, cue_cf),
            fade_in=cue_fin,
            fade_out=cue_fout,
            mood=mood,
            span_label=span_label,
            dur=c_dur,
            mean_db=c_db,
        ))

    # 依起點排序並補全未填 end 的段落（銜接下一段起點或片尾）
    resolved_cues.sort(key=lambda c: c.start)
    for idx, cue in enumerate(resolved_cues):
        if cue.end < 0.0:
            cue.end = resolved_cues[idx + 1].start if idx + 1 < len(resolved_cues) else total_dur
        cue.end = min(total_dur, max(cue.start, cue.end))

    return resolved_cues


def main() -> int:
    parser = argparse.ArgumentParser(description="Google Flow 純雲端版成片組裝（單次濾鏡無縫串接＋智能平滑轉場）")
    parser.add_argument("shots_json", type=Path, help="shots.json 分鏡檔路徑")
    parser.add_argument("--work-dir", type=Path, required=True, help="各鏡資料夾所在的根目錄（包含 <shot_id>/flow_raw.mp4）")
    parser.add_argument("--out-dir", type=Path, required=True, help="成片輸出目錄")
    parser.add_argument("--font", help="字幕字型檔路徑（預設自動尋找源石黑體或系統粗黑體）")
    parser.add_argument("--title", help="輸出片名（預設取 shots.json 的 project 欄位）")
    parser.add_argument("--intro", type=Path, help="選配片頭字卡（圖片或影片）")
    parser.add_argument("--intro-sec", type=float, default=2.5, help="片頭圖片顯示秒數（預設 2.5）")
    parser.add_argument("--outro", type=Path, help="選配片尾考點卡（圖片或影片）")
    parser.add_argument("--outro-sec", type=float, default=6.0, help="片尾圖片顯示秒數（預設 6.0）")
    parser.add_argument(
        "--transition-mode",
        choices=("auto", "none", "dissolve", "fade"),
        default="auto",
        help="轉場模式：auto（預設，跨場漸黑＋同場安全柔切＋音訊微交疊）、none（全硬切）、dissolve、fade",
    )
    parser.add_argument("--transition-sec", type=float, default=0.25, help="同場預設轉場秒數（預設 0.25s = 6 格）")
    parser.add_argument("--scene-fade-sec", type=float, default=0.50, help="跨場漸黑預設秒數（預設 0.50s = 12 格）")
    parser.add_argument("--bgm", type=str, help="背景音樂檔路徑（單曲快速覆蓋，預設讀 shots.json 的 bgm_cues / bgm；填 none 可停用全部背景音樂）")
    parser.add_argument("--bgm-vol", type=float, help="背景音樂預設音量倍率（預設 0.22，會隨人聲自動 sidechain 壓低）")
    args = parser.parse_args()

    shots_path = args.shots_json.expanduser().resolve()
    work_dir = args.work_dir.expanduser().resolve()
    out_dir = args.out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    spec = json.loads(shots_path.read_text(encoding="utf-8"))
    shots = spec.get("shots", [])
    if not shots:
        raise SystemExit("shots.json 沒有任何鏡頭")

    title = _validate_safe_filename(str(args.title or spec.get("project") or shots_path.stem), "片名 (--title / project)")
    font_path = _resolve_font(args.font)
    print(f"[font] {font_path or '找不到字型，將略過字幕燒錄'}")

    segments: list[_SegmentInfo] = []
    if args.intro:
        segments.append(_inspect_card_or_clip("INTRO", args.intro, args.intro_sec, is_card=True))

    for idx, shot in enumerate(shots, 1):
        sid = _validate_safe_filename(str(shot.get("shot_id") or shot.get("id") or f"S{idx:02d}"), "shot_id")
        dialogue = str(shot.get("dialogue") or "").strip()
        scene = str(shot.get("scene") or "").strip()
        tr_raw = shot.get("transition_in") or shot.get("transition")
        tr_sec_raw = shot.get("transition_sec")
        tr_sec = float(tr_sec_raw) if tr_sec_raw is not None else None
        raw_mp4 = work_dir / sid / "flow_raw.mp4"
        segments.append(
            _inspect_card_or_clip(
                sid, raw_mp4, 0.0,
                dialogue=dialogue,
                scene=scene,
                explicit_transition=str(tr_raw) if tr_raw else None,
                explicit_transition_sec=tr_sec,
                is_card=False,
            )
        )

    if args.outro:
        segments.append(_inspect_card_or_clip("OUTRO", args.outro, args.outro_sec, is_card=True))

    boundaries = _plan_transitions(segments, args.transition_mode, args.transition_sec, args.scene_fade_sec)
    for i, (tr, tdur, reason) in enumerate(boundaries):
        print(f"[cut {i+1:02d}] {segments[i].label} -> {segments[i+1].label}: {tr} {tdur:.3f}s ({reason})")

    bgm_cues = _resolve_bgm_cues(spec, shots_path.parent, args.bgm, args.bgm_vol, segments, boundaries)
    for c_idx, cue in enumerate(bgm_cues, 1):
        if cue.path is None:
            print(f"[bgm-cue {c_idx:02d}] {cue.start:5.2f}s–{cue.end:5.2f}s ({cue.span_label}): <靜音留白>" + (f" [{cue.mood}]" if cue.mood else ""))
        else:
            print(
                f"[bgm-cue {c_idx:02d}] {cue.start:5.2f}s–{cue.end:5.2f}s ({cue.span_label}): {cue.path.name} "
                f"(dur={cue.dur:.1f}s, mean={cue.mean_db:.1f} dB, vol={cue.vol:.2f}, cf={cue.crossfade:.1f}s)"
                + (f" [{cue.mood}]" if cue.mood else "")
            )

    with tempfile.TemporaryDirectory(prefix="assemble_flow_") as tmp_str:
        tmp = Path(tmp_str)
        font_name: str | None = None
        if font_path:
            local_font = tmp / f"sub_font{font_path.suffix}"
            shutil.copy2(font_path, local_font)
            font_name = local_font.name

        seg_specs: list[tuple[_SegmentInfo, str, float, float, float, float]] = []
        for seg_idx, seg in enumerate(segments):
            in_overlap = boundaries[seg_idx - 1][1] if seg_idx > 0 else 0.0
            out_overlap = boundaries[seg_idx][1] if seg_idx < len(boundaries) else 0.0
            fin = 0.30 if seg_idx == 0 else 0.0
            fout = 0.50 if seg_idx == len(segments) - 1 else 0.0
            afin = 0.12 if seg_idx == 0 else 0.015
            afout = 0.45 if seg_idx == len(segments) - 1 else 0.025

            drawtext_expr = ""
            if seg.dialogue and font_name:
                sub_txt = tmp / f"{seg.label}_sub.txt"
                sub_txt.write_text(seg.dialogue, encoding="utf-8")
                sub_st = in_overlap
                sub_ed = max(sub_st + 0.25, seg.exact_dur - out_overlap)
                # Windows ffmpeg drawtext 遇到含中文或非 ASCII 絕對路徑容易發生存取違規 (0xC0000005)，
                # 因此在 tmp_dir 下以純 ASCII 相對檔名呼叫字型與字幕文字檔；並於轉場區間關閉字幕避免重影。
                drawtext_expr = (
                    f"drawtext=fontfile='{font_name}':"
                    f"textfile='{sub_txt.name}':"
                    "fontsize=52:fontcolor=white:borderw=4:bordercolor=black@0.85:"
                    "box=1:boxcolor=black@0.45:boxborderw=14:"
                    f"x=(w-text_w)/2:y=h-th-64:enable='between(t,{sub_st:.3f},{sub_ed:.3f})'"
                )
            seg_specs.append((seg, drawtext_expr, fin, fout, afin, afout))

        # 依 cut 邊界切分為獨立 xfade 子群組，避免單張圖內混用 concat+xfade 造成大量解碼緩衝與高記憶體停頓
        groups: list[tuple[int, int]] = []
        g_start = 0
        for i, (tr, tdur, _) in enumerate(boundaries):
            if tr == "cut" or tdur <= 0.0:
                groups.append((g_start, i + 1))
                g_start = i + 1
        groups.append((g_start, len(segments)))

        def _render_group(s_idx: int, e_idx: int, dst_file: Path, intermediate: bool) -> None:
            g_inputs: list[str] = []
            g_fc: list[str] = []
            count = e_idx - s_idx
            for local_i, global_i in enumerate(range(s_idx, e_idx)):
                seg, d_expr, fin, fout, afin, afout = seg_specs[global_i]
                if seg.is_image:
                    g_inputs.extend(["-loop", "1", "-t", f"{seg.exact_dur:.6f}", "-i", str(seg.path)])
                else:
                    g_inputs.extend(["-i", str(seg.path)])
                _append_video_segment_filter(
                    g_fc, local_i, local_i, seg,
                    drawtext_expr=d_expr,
                    fade_in_sec=fin,
                    fade_out_sec=fout,
                    audio_fade_in=afin,
                    audio_fade_out=afout,
                )
            if count == 1:
                g_fc.append("[v0]copy[vout]")
                g_fc.append("[a0]acopy[aout]")
            else:
                cur_v, cur_a = "[v0]", "[a0]"
                cur_dur = segments[s_idx].exact_dur
                for local_i in range(count - 1):
                    tr, tdur, _ = boundaries[s_idx + local_i]
                    nxt_v, nxt_a = f"[v{local_i+1}]", f"[a{local_i+1}]"
                    nxt_dur = segments[s_idx + local_i + 1].exact_dur
                    is_last = local_i == count - 2
                    out_v = "[vout]" if is_last else f"[xv{local_i}]"
                    out_a = "[aout]" if is_last else f"[xa{local_i}]"
                    offset = max(0.0, cur_dur - tdur)
                    g_fc.append(
                        f"{cur_v}{nxt_v}xfade=transition={tr}:duration={tdur:.6f}:offset={offset:.6f},settb=1/24{out_v}"
                    )
                    g_fc.append(
                        f"{cur_a}{nxt_a}acrossfade=d={tdur:.6f}:c1=tri:c2=tri,asetpts=PTS-STARTPTS{out_a}"
                    )
                    cur_dur = cur_dur + nxt_dur - tdur
                    cur_v, cur_a = out_v, out_a

            if intermediate:
                _run([
                    "ffmpeg", "-y", *g_inputs,
                    "-filter_complex", ";".join(g_fc),
                    "-map", "[vout]", "-map", "[aout]",
                    "-c:v", "libx264", "-crf", "12", "-preset", "fast",
                    "-c:a", "pcm_s16le", "-ar", "48000", dst_file.name,
                ], cwd=tmp)
            else:
                _run([
                    "ffmpeg", "-y", *g_inputs,
                    "-filter_complex", ";".join(g_fc),
                    "-map", "[vout]", "-map", "[aout]",
                    "-c:v", "libx264", "-crf", "17", "-preset", "medium",
                    "-c:a", "aac", "-ar", "48000", "-b:a", "192k", dst_file.name,
                ], cwd=tmp)

        raw_concat = tmp / "raw_concat.mp4"
        out_1080 = out_dir / f"{title}_1080p.mp4"
        out_phone = out_dir / f"{title}_phone.mp4"
        out_grid = out_dir / "review_1fps.jpg"

        if len(groups) == 1:
            _render_group(groups[0][0], groups[0][1], raw_concat, intermediate=False)
        else:
            part_files: list[Path] = []
            for g_idx, (gs, ge) in enumerate(groups):
                part = tmp / f"part_{g_idx:02d}.mkv"
                _render_group(gs, ge, part, intermediate=True)
                part_files.append(part)
            join_inputs: list[str] = []
            join_streams = []
            for p_idx, p_path in enumerate(part_files):
                join_inputs.extend(["-i", p_path.name])
                join_streams.append(f"[{p_idx}:v:0][{p_idx}:a:0]")
            join_fc = f"{''.join(join_streams)}concat=n={len(part_files)}:v=1:a=1[vout][aout]"
            _run([
                "ffmpeg", "-y", *join_inputs,
                "-filter_complex", join_fc,
                "-map", "[vout]", "-map", "[aout]",
                "-c:v", "libx264", "-crf", "17", "-preset", "medium",
                "-c:a", "aac", "-ar", "48000", "-b:a", "192k", raw_concat.name,
            ], cwd=tmp)

        audio_src_mp4 = raw_concat
        if bgm_cues:
            actual_dur = _probe_duration(raw_concat)
            bgm_bed = tmp / "bgm_bed.wav"
            if _prepare_bgm_bed_wav(bgm_cues, actual_dur, tmp, bgm_bed):
                mixed_mp4 = tmp / "mixed_bgm.mp4"
                _mix_bgm_with_ducking(raw_concat, bgm_bed, mixed_mp4)
                audio_src_mp4 = mixed_mp4

        _normalize_final_loudness(audio_src_mp4, out_1080)
        _run([
            "ffmpeg", "-y", "-i", str(out_1080),
            "-vf", "scale=1280:720", "-c:v", "libx264", "-crf", "23", "-preset", "medium",
            "-c:a", "aac", "-b:a", "128k", str(out_phone),
        ])
        total_dur = max(1, math.ceil(_probe_duration(out_1080)))
        rows = max(1, math.ceil(total_dur / 4))
        _run([
            "ffmpeg", "-y", "-i", str(out_1080),
            "-vf", f"fps=1,scale=384:-1,tile=4x{rows}",
            "-frames:v", "1", str(out_grid),
        ])

    print(f"[ok] 1080p 成片: {out_1080} ({out_1080.stat().st_size} bytes)")
    print(f"[ok] 手機版:    {out_phone} ({out_phone.stat().st_size} bytes)")
    print(f"[ok] 1fps 審查: {out_grid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
