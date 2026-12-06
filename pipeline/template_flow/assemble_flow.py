"""Google Flow 純雲端版成片組裝腳本（無本機 ComfyUI／無本機配音）：
直接採用 Google Flow 生成之影片與原生聲音（<shot_id>/flow_raw.mp4），
燒錄底部置中字幕、單次濾鏡串接（消除分段 AAC -c copy 的 0.125s 時間洞與頓挫）、
統一 1920x1080 @ 24fps CFR 與 -16 LUFS 響度，輸出 1080p 成片、手機版與 1fps 審查圖。

用法：
  python assemble_flow.py shots.json --work-dir . --out-dir ./cut [--font path/to/font.otf] [--title 片名]
         [--intro card_intro.png --intro-sec 2.5] [--outro card_outro.png --outro-sec 6.0]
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

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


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


_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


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


def _append_video_segment_filter(
    fc_lines: list[str],
    input_idx: int,
    seg_idx: int,
    exact_dur: float,
    has_audio: bool,
    drawtext_expr: str = "",
    fade_in_out: tuple[float, float] | None = None,
) -> None:
    """把一段影片串流規格化並鎖齊精確音畫長度，寫入 filter_complex 片段。"""
    vf_parts = [
        "scale=1920:1080:force_original_aspect_ratio=decrease",
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2",
        "fps=24",
        "format=yuv420p",
    ]
    if fade_in_out is not None:
        fin, fout = fade_in_out
        if fin > 0:
            vf_parts.append(f"fade=t=in:st=0:d={fin:.3f}")
        if fout > 0 and exact_dur > fout:
            vf_parts.append(f"fade=t=out:st={exact_dur - fout:.3f}:d={fout:.3f}")
    if drawtext_expr:
        vf_parts.append(drawtext_expr)
    vf_parts.append("setpts=PTS-STARTPTS")
    fc_lines.append(f"[{input_idx}:v:0]{','.join(vf_parts)}[v{seg_idx}]")

    if has_audio:
        fade_out_st = max(0.0, exact_dur - 0.025)
        fc_lines.append(
            f"[{input_idx}:a:0]"
            "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            "asetpts=PTS-STARTPTS,"
            f"atrim=0:{exact_dur:.6f},apad=whole_dur={exact_dur:.6f},"
            f"afade=t=in:st=0:d=0.015,afade=t=out:st={fade_out_st:.6f}:d=0.025"
            f"[a{seg_idx}]"
        )
    else:
        fc_lines.append(f"anullsrc=r=48000:cl=stereo:d={exact_dur:.6f}[a{seg_idx}]")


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


def _add_card_or_clip(
    path: Path,
    dur_sec: float,
    ffmpeg_inputs: list[str],
    fc_lines: list[str],
    input_idx: int,
    seg_idx: int,
    fade_out_sec: float,
) -> int:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"找不到片頭／片尾素材: {resolved}")
    if resolved.suffix.lower() in _IMAGE_EXTS:
        frames = max(1, round(dur_sec * 24.0))
        exact_dur = frames / 24.0
        ffmpeg_inputs.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", str(resolved)])
        _append_video_segment_filter(
            fc_lines, input_idx, seg_idx, exact_dur, has_audio=False, fade_in_out=(0.3, fade_out_sec)
        )
    else:
        exact_dur, _, has_audio = _probe_video_info(resolved)
        ffmpeg_inputs.extend(["-i", str(resolved)])
        _append_video_segment_filter(
            fc_lines, input_idx, seg_idx, exact_dur, has_audio=has_audio
        )
    return input_idx + 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Google Flow 純雲端版成片組裝（單次濾鏡無縫 concat）")
    parser.add_argument("shots_json", type=Path, help="shots.json 分鏡檔路徑")
    parser.add_argument("--work-dir", type=Path, required=True, help="各鏡資料夾所在的根目錄（包含 <shot_id>/flow_raw.mp4）")
    parser.add_argument("--out-dir", type=Path, required=True, help="成片輸出目錄")
    parser.add_argument("--font", help="字幕字型檔路徑（預設自動尋找源石黑體或系統粗黑體）")
    parser.add_argument("--title", help="輸出片名（預設取 shots.json 的 project 欄位）")
    parser.add_argument("--intro", type=Path, help="選配片頭字卡（圖片或影片）")
    parser.add_argument("--intro-sec", type=float, default=2.5, help="片頭圖片顯示秒數（預設 2.5）")
    parser.add_argument("--outro", type=Path, help="選配片尾考點卡（圖片或影片）")
    parser.add_argument("--outro-sec", type=float, default=6.0, help="片尾圖片顯示秒數（預設 6.0）")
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

    with tempfile.TemporaryDirectory(prefix="assemble_flow_") as tmp_str:
        tmp = Path(tmp_str)
        font_name: str | None = None
        if font_path:
            local_font = tmp / f"sub_font{font_path.suffix}"
            shutil.copy2(font_path, local_font)
            font_name = local_font.name

        ffmpeg_inputs: list[str] = []
        fc_lines: list[str] = []
        in_idx = 0
        seg_idx = 0

        if args.intro:
            in_idx = _add_card_or_clip(args.intro, args.intro_sec, ffmpeg_inputs, fc_lines, in_idx, seg_idx, 0.3)
            seg_idx += 1

        for idx, shot in enumerate(shots, 1):
            sid = _validate_safe_filename(str(shot.get("shot_id") or shot.get("id") or f"S{idx:02d}"), "shot_id")
            dialogue = str(shot.get("dialogue") or "").strip()
            raw_mp4 = work_dir / sid / "flow_raw.mp4"
            if not raw_mp4.is_file():
                raise FileNotFoundError(f"{sid}: 找不到 Google Flow 原始影片檔 {raw_mp4}")

            exact_dur, _, has_audio = _probe_video_info(raw_mp4)
            drawtext_expr = ""
            if dialogue and font_name:
                sub_txt = tmp / f"{sid}_sub.txt"
                sub_txt.write_text(dialogue, encoding="utf-8")
                # Windows ffmpeg drawtext 遇到含中文或非 ASCII 絕對路徑容易發生存取違規 (0xC0000005)，
                # 因此在 tmp_dir 下以純 ASCII 相對檔名呼叫字型與字幕文字檔。
                drawtext_expr = (
                    f"drawtext=fontfile='{font_name}':"
                    f"textfile='{sub_txt.name}':"
                    "fontsize=52:fontcolor=white:borderw=4:bordercolor=black@0.85:"
                    "box=1:boxcolor=black@0.45:boxborderw=14:"
                    "x=(w-text_w)/2:y=h-th-64"
                )

            ffmpeg_inputs.extend(["-i", str(raw_mp4)])
            _append_video_segment_filter(
                fc_lines, in_idx, seg_idx, exact_dur, has_audio=has_audio, drawtext_expr=drawtext_expr
            )
            in_idx += 1
            seg_idx += 1

        if args.outro:
            in_idx = _add_card_or_clip(args.outro, args.outro_sec, ffmpeg_inputs, fc_lines, in_idx, seg_idx, 0.5)
            seg_idx += 1

        concat_inputs = "".join(f"[v{i}][a{i}]" for i in range(seg_idx))
        fc_lines.append(f"{concat_inputs}concat=n={seg_idx}:v=1:a=1[vout][aout]")
        fc_graph = ";".join(fc_lines)

        raw_concat = tmp / "raw_concat.mp4"
        out_1080 = out_dir / f"{title}_1080p.mp4"
        out_phone = out_dir / f"{title}_phone.mp4"
        out_grid = out_dir / "review_1fps.jpg"

        _run([
            "ffmpeg", "-y",
            *ffmpeg_inputs,
            "-filter_complex", fc_graph,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-crf", "17", "-preset", "medium",
            "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
            raw_concat.name,
        ], cwd=tmp)

        _normalize_final_loudness(raw_concat, out_1080)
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
