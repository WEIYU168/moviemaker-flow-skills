"""Google Flow 純雲端製片輔助工具（已暫停本機 ComfyUI／cosy_vc）：
1. stage        將本地首幀或參考圖複製到系統暫存目錄（符合 chrome-devtools-mcp 路徑限制）
2. clean        清理暫存上傳目錄
3. collect      從系統 Downloads 歸檔剛下載的 MP4 並驗證視訊、音訊與尾音是否被切斷
4. check-lines  檢查分鏡台詞字數是否適合 Flow 秒數（4 秒預設鏡建議 <= 8 字）
5. audio-check  針對單支 MP4 或整份分鏡檢查尾音斷裂與（可選）Whisper 逐字完整性
6. dub          [已暫停] 純 Flow 版全面採用 Google Flow 原生聲音，不使用本機 ComfyUI／cosy_vc
"""
from __future__ import annotations

import argparse
import errno
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

STAGE_DIR = Path(tempfile.gettempdir()) / "flow_upload"
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_WHISPER_MODEL = None


def _run(cmd: list[str], capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=capture, text=True, check=False)


def _validate_safe_filename(name: str, label: str = "檔名") -> str:
    """確保字串只代表單一安全檔名（擋路徑穿越、非法符號、尾端空白/句點及 Windows 保留名稱）。"""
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
        raise SystemExit(f"[error] 不安全的{label}（禁止路徑、尾端句點/空白、特殊字元或系統保留名稱）: {name!r}")
    return cleaned


def cmd_stage(args: argparse.Namespace) -> int:
    src = Path(args.image).expanduser().resolve()
    if not src.is_file():
        print(f"[error] 找不到圖片: {src}", file=sys.stderr)
        return 1
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    name = _validate_safe_filename(args.name or src.name, "--name")
    dst = (STAGE_DIR / name).resolve()
    if dst.parent != STAGE_DIR.resolve():
        print(f"[error] 目標路徑超出暫存目錄: {dst}", file=sys.stderr)
        return 1
    shutil.copy2(src, dst)
    print(str(dst))
    return 0


def cmd_clean(_: argparse.Namespace) -> int:
    if STAGE_DIR.exists():
        shutil.rmtree(STAGE_DIR, ignore_errors=True)
        print(f"[ok] 已清理暫存目錄: {STAGE_DIR}")
    else:
        print(f"[ok] 無須清理（目錄不存在）: {STAGE_DIR}")
    return 0


def probe_video(mp4_path: Path) -> dict:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate",
        "-of", "json", str(mp4_path),
    ]
    res = _run(cmd, capture=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe 失敗: {res.stderr.strip()}")
    return json.loads(res.stdout)


def _has_incomplete_sidecar(mp4_path: Path) -> bool:
    return any(
        Path(str(mp4_path) + ext).exists() or mp4_path.with_suffix(ext).exists()
        for ext in (".crdownload", ".part", ".tmp")
    )


def _atomic_move_file(src: Path, dst: Path, force: bool) -> None:
    """搬移檔案至 dst；預設採檔案系統層級原子防覆寫，加 --force 才經同目錄暫存檔原子替換。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if force:
        fd, tmp_name = tempfile.mkstemp(prefix=".collect_", suffix=".tmp", dir=str(dst.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            shutil.copy2(src, tmp_path)
            os.replace(tmp_path, dst)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        src.unlink()
        return

    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.EACCES):
            raise
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        fd = os.open(dst, flags, 0o644)
        try:
            with os.fdopen(fd, "wb") as out_f, src.open("rb") as in_f:
                shutil.copyfileobj(in_f, out_f, length=1024 * 1024)
            shutil.copystat(src, dst)
        except Exception:
            dst.unlink(missing_ok=True)
            raise
        src.unlink()
        return

    src.unlink()


def _clean_zh_chars(text: str) -> str:
    return re.sub(r"[\s，。！？、；：「」『』（）().,!?…—\-]", "", text)


def _rms_db(samples: tuple[int, ...]) -> float:
    if not samples:
        return -99.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0
    return 20.0 * math.log10(rms) if rms > 1e-9 else -99.0


def _get_whisper_model():
    global _WHISPER_MODEL
    if _WHISPER_MODEL is None:
        from faster_whisper import WhisperModel
        _WHISPER_MODEL = WhisperModel("small", device="cpu", compute_type="int8", local_files_only=True)
    return _WHISPER_MODEL


def analyze_audio_health(
    mp4_path: Path,
    expected_dialogue: str = "",
    run_asr: bool = False,
    tail_db_threshold: float = -30.0,
) -> dict:
    """檢查 MP4 音訊開頭前搖、末 0.25 秒尾音音量，以及（可選）Whisper 辨識完整度。"""
    raw = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(mp4_path), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
        stderr=subprocess.PIPE,
    )
    samples = struct.unpack("<" + "h" * (len(raw) // 2), raw)
    sr = 16000
    n = len(samples)
    dur = n / sr
    if n == 0:
        return {"duration_s": 0.0, "empty": True, "issues": ["EMPTY_AUDIO"]}

    mean_db = _rms_db(samples)
    tail_win = samples[max(0, n - int(sr * 0.25)):]
    tail_db = _rms_db(tail_win)

    # First window >= -34 dB (speech/active sound lead-in)
    win = int(sr * 0.15)
    lead_s = dur
    for idx in range(0, n, win):
        if _rms_db(samples[idx:idx + win]) > -34.0:
            lead_s = idx / sr
            break

    issues: list[str] = []
    if mean_db < -50.0:
        issues.append(f"NEAR_SILENT({mean_db:.1f}dB)")
    if tail_db > tail_db_threshold:
        issues.append(f"TAIL_HOT({tail_db:.1f}dB>{tail_db_threshold:.0f}dB)")

    asr_text = ""
    asr_start: float | None = None
    asr_end: float | None = None
    if run_asr:
        import numpy as np
        audio_f32 = np.array(samples, dtype=np.float32) / 32768.0
        model = _get_whisper_model()
        segs, _ = model.transcribe(audio_f32, language="zh", word_timestamps=True, vad_filter=False)
        parts = []
        for s in segs:
            txt = s.text.strip()
            if txt:
                parts.append(txt)
            if s.words:
                for w in s.words:
                    if asr_start is None:
                        asr_start = float(w.start)
                    asr_end = float(w.end)
            else:
                if asr_start is None:
                    asr_start = float(s.start)
                asr_end = float(s.end)
        asr_text = "".join(parts)

        exp_n = len(_clean_zh_chars(expected_dialogue))
        got_n = len(_clean_zh_chars(asr_text))
        if exp_n > 0:
            if got_n < max(2, int(exp_n * 0.72)):
                issues.append(f"ASR_TRUNCATED({got_n}/{exp_n}字:{asr_text})")
            elif asr_end is not None and asr_end >= dur - 0.12 and tail_db > tail_db_threshold:
                issues.append(f"ASR_AT_WALL({asr_end:.2f}s/{dur:.2f}s)")

    return {
        "duration_s": round(dur, 3),
        "mean_db": round(mean_db, 1),
        "tail_db": round(tail_db, 1),
        "lead_s": round(lead_s, 2),
        "asr_text": asr_text,
        "asr_start": round(asr_start, 2) if asr_start is not None else None,
        "asr_end": round(asr_end, 2) if asr_end is not None else None,
        "issues": issues,
    }


def cmd_collect(args: argparse.Namespace) -> int:
    raw_out = (args.out or "").strip()
    if not raw_out or raw_out.endswith(("/", "\\")):
        print(f"[error] --out 必須是具體檔案路徑，不可為目錄路徑: {args.out!r}", file=sys.stderr)
        return 1

    out_path = Path(raw_out).expanduser().resolve()
    if out_path.exists() and out_path.is_dir():
        print(f"[error] --out 不可指向已存在的目錄: {out_path}", file=sys.stderr)
        return 1
    _validate_safe_filename(out_path.name, "--out 檔名")

    target = Path(args.file).expanduser().resolve()
    if not target.is_file():
        print(f"[error] 指定的來源檔案不存在: {target}", file=sys.stderr)
        return 1
    if _has_incomplete_sidecar(target):
        print(f"[error] 偵測到下載中暫存檔，請稍候再試: {target}", file=sys.stderr)
        return 1

    size = target.stat().st_size
    if size < 50_000:
        print(f"[error] 檔案過小（{size} bytes），疑似未下載完整: {target}", file=sys.stderr)
        return 1

    info = probe_video(target)
    v_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    a_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    dur = float(info.get("format", {}).get("duration", 0))
    if not v_streams or dur <= 0:
        print(f"[error] 來源檔案不含有效視訊串流（未搬移）: {target}", file=sys.stderr)
        return 1

    try:
        _atomic_move_file(target, out_path, force=args.force)
    except FileExistsError:
        print(f"[error] 輸出檔已存在，原子拒絕覆寫（請改名或加上 --force）: {out_path}", file=sys.stderr)
        return 1

    v = v_streams[0]
    print(
        f"[ok] {out_path} | {size} bytes | {v.get('width')}x{v.get('height')} "
        f"@ {v.get('r_frame_rate')} | {dur:.2f}s | audio_streams={len(a_streams)}"
    )

    if len(a_streams) == 0:
        print("[WARN_AUDIO] 音訊串流為 0，請確認是否開啟「傳回無聲影片」", file=sys.stderr)
        return 2 if args.strict_audio else 0

    health = analyze_audio_health(out_path, expected_dialogue=args.dialogue or "", run_asr=args.asr)
    asr_note = f" | asr='{health['asr_text']}' ({health['asr_start']}–{health['asr_end']}s)" if args.asr else ""
    print(
        f"[audio] dur={health['duration_s']}s | lead={health['lead_s']}s | "
        f"mean={health['mean_db']} dB | tail_0.25s={health['tail_db']} dB{asr_note}"
    )
    if health["issues"]:
        print(f"[WARN_AUDIO_CUTOFF] {' ; '.join(health['issues'])}", file=sys.stderr)
        if args.strict_audio:
            return 2
    return 0


def _count_spoken_chars(line: str) -> int:
    return len(_clean_zh_chars(line))


def _shot_max_chars(item: dict | None, default_4s_max: int) -> tuple[float, int]:
    if not isinstance(item, dict):
        return 4.0, default_4s_max
    dur = item.get("duration") or item.get("seconds") or 4.0
    try:
        dur_f = float(dur)
    except (TypeError, ValueError):
        dur_f = 4.0
    if dur_f <= 4.1:
        return dur_f, default_4s_max
    return dur_f, max(default_4s_max, int((dur_f - 1.5) * 3.5))


def cmd_check_lines(args: argparse.Namespace) -> int:
    src = Path(args.input).expanduser().resolve()
    if not src.is_file():
        print(f"[error] 找不到檔案: {src}", file=sys.stderr)
        return 1

    entries: list[tuple[str, str, float, int]] = []
    if src.suffix.lower() == ".json":
        data = json.loads(src.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else data.get("shots", [])
        for idx, item in enumerate(items, 1):
            sid = str(item.get("shot_id") or item.get("id") or f"S{idx:02d}")
            line = item.get("dialogue") or item.get("line") or ""
            if isinstance(line, list):
                line = " ".join(str(x.get("line", "")) for x in line if isinstance(x, dict))
            dur_f, lim = _shot_max_chars(item, args.max_chars)
            entries.append((sid, str(line), dur_f, lim))
    else:
        for idx, raw_line in enumerate(src.read_text(encoding="utf-8").splitlines(), 1):
            line = raw_line.strip()
            if line and not line.startswith("#"):
                entries.append((f"L{idx:02d}", line, 4.0, args.max_chars))

    warn_count = 0
    for sid, line, dur_f, lim in entries:
        n = _count_spoken_chars(line)
        flag = "WARN_OVER_LIMIT" if n > lim else "OK"
        if n > lim:
            warn_count += 1
        print(f"[{flag}] {sid} ({dur_f:g}s, 上限{lim}字): {n} 字 | {line}")

    print(f"[summary] 總計 {len(entries)} 鏡，超過建議上限: {warn_count} 鏡（4 秒鏡預設 <= {args.max_chars} 字）")
    return 1 if (args.strict and warn_count > 0) else 0


def cmd_audio_check(args: argparse.Namespace) -> int:
    target = Path(args.input).expanduser().resolve()
    if not target.is_file():
        print(f"[error] 找不到檔案: {target}", file=sys.stderr)
        return 1

    items: list[tuple[str, Path, str]] = []
    if target.suffix.lower() == ".json":
        if not args.work_dir:
            print("[error] 傳入 shots.json 時必須提供 --work-dir", file=sys.stderr)
            return 1
        work_dir = Path(args.work_dir).expanduser().resolve()
        spec = json.loads(target.read_text(encoding="utf-8"))
        for idx, s in enumerate(spec.get("shots", []), 1):
            sid = _validate_safe_filename(str(s.get("shot_id") or s.get("id") or f"S{idx:02d}"), "shot_id")
            mp4 = work_dir / sid / "flow_raw.mp4"
            if not mp4.is_file():
                print(f"[error] {sid}: 找不到 {mp4}", file=sys.stderr)
                return 1
            items.append((sid, mp4, str(s.get("dialogue") or "").strip()))
    else:
        items.append((target.stem, target, args.dialogue or ""))

    bad = 0
    for sid, mp4, dialogue in items:
        info = probe_video(mp4)
        a_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
        if not a_streams:
            print(f"[FAIL] {sid}: audio_streams=0")
            bad += 1
            continue
        health = analyze_audio_health(mp4, expected_dialogue=dialogue, run_asr=args.asr)
        flag = "WARN" if health["issues"] else "OK"
        if health["issues"]:
            bad += 1
        asr_note = f" | asr='{health['asr_text']}' ({health['asr_start']}–{health['asr_end']}s)" if args.asr else ""
        issue_note = f" | issues={health['issues']}" if health["issues"] else ""
        print(
            f"[{flag}] {sid}: dur={health['duration_s']}s | lead={health['lead_s']}s | "
            f"tail={health['tail_db']} dB{asr_note}{issue_note}"
        )

    print(f"[summary] 檢查 {len(items)} 鏡，異常或疑似切尾音: {bad} 鏡")
    return 1 if (args.strict and bad > 0) else 0


def cmd_dub(_: argparse.Namespace) -> int:
    print(
        "[paused] 本純 Google Flow 版已暫停所有本機 ComfyUI 與本機換聲／配音工具（cosy_vc / Ming-3.0-TTS）。\n"
        "請直接在 Google Flow 提示詞生成對白、旁白與環境聲音，再以 assemble_flow.py 組裝成片。",
        file=sys.stderr,
    )
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Google Flow 純雲端製片輔助工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_stage = sub.add_parser("stage", help="複製圖片到系統暫存目錄供 chrome-devtools upload_file 使用")
    p_stage.add_argument("image", help="本地圖片路徑")
    p_stage.add_argument("--name", help="指定暫存檔名")
    p_stage.set_defaults(func=cmd_stage)

    p_clean = sub.add_parser("clean", help="清理系統暫存上傳目錄")
    p_clean.set_defaults(func=cmd_clean)

    p_collect = sub.add_parser("collect", help="先驗證再以原子方式將指定的 MP4 搬移至專案目標檔（預設不覆寫）")
    p_collect.add_argument("--file", required=True, help="下載好的來源 MP4 檔案路徑（必填）")
    p_collect.add_argument("--out", required=True, help="輸出 MP4 檔案路徑（不可為目錄）")
    p_collect.add_argument("--force", action="store_true", help="若 --out 已存在則允許替換覆寫")
    p_collect.add_argument("--dialogue", default="", help="本鏡預期台詞（搭配 --asr 比對完整性）")
    p_collect.add_argument("--asr", action="store_true", help="啟用本地 faster-whisper 檢查台詞完整性")
    p_collect.add_argument("--strict-audio", action="store_true", help="偵測無聲或尾音切斷時回傳非零退出碼")
    p_collect.set_defaults(func=cmd_collect)

    p_check = sub.add_parser("check-lines", help="檢查台詞字數是否超出 Flow 建議上限（4 秒鏡預設 8 字）")
    p_check.add_argument("input", help="分鏡 JSON 或逐行台詞檔")
    p_check.add_argument("--max-chars", type=int, default=8, help="4 秒鏡建議最高中文字數（預設 8）")
    p_check.add_argument("--strict", action="store_true", help="有超長句時回傳非零退出碼")
    p_check.set_defaults(func=cmd_check_lines)

    p_ac = sub.add_parser("audio-check", help="檢查 MP4 或整份分鏡之音訊前搖、尾音截斷與 Whisper 台詞完整性")
    p_ac.add_argument("input", help="shots.json 或單支 MP4 路徑")
    p_ac.add_argument("--work-dir", help="shots.json 對應的各鏡工作目錄（含 <shot_id>/flow_raw.mp4）")
    p_ac.add_argument("--dialogue", default="", help="單支 MP4 的預期台詞")
    p_ac.add_argument("--asr", action="store_true", help="啟用本地 faster-whisper 逐字核對台詞")
    p_ac.add_argument("--strict", action="store_true", help="有任一異常時回傳非零退出碼")
    p_ac.set_defaults(func=cmd_audio_check)

    p_dub = sub.add_parser("dub", help="[已暫停] 本版已停用本機換聲，改由 Google Flow 原生生成聲音")
    p_dub.add_argument("raw_mp4", nargs="?", help="已停用參數")
    p_dub.add_argument("--ref", help="已停用參數")
    p_dub.add_argument("--out", help="已停用參數")
    p_dub.set_defaults(func=cmd_dub)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
