import subprocess
import shutil
import queue
import threading
from functools import lru_cache
from modules.job_state import check_cancelled
from collections import deque
from pathlib import Path
from typing import Optional, Dict


def run_ffmpeg_with_logs(cmd):
    """Show FFmpeg activity live and retain the error tail for the UI."""
    recent_lines = deque(maxlen=200)
    with subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    ) as process:
        lines = queue.Queue()
        def read_output():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)
        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        try:
            while True:
                check_cancelled()
                try:
                    line = lines.get(timeout=.2)
                except queue.Empty:
                    continue
                if line is None:
                    break
                print(line, end="", flush=True)
                recent_lines.append(line)
            returncode = process.wait()
        except BaseException:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise
    return subprocess.CompletedProcess(cmd, returncode, stderr="".join(recent_lines))


@lru_cache(maxsize=1)
def probe_nvenc():
    """Checks if NVIDIA NVENC hardware encoder is usable in current FFmpeg build."""
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=256x256:rate=10",
           "-frames:v", "3", "-c:v", "h264_nvenc", "-f", "null", "-"]
    try:
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", check=True, timeout=15)
        return True, 'NVENC đã mã hóa thử thành công.'
    except subprocess.CalledProcessError as exc:
        reason = '\n'.join((exc.stderr or 'Không mở được encoder NVENC.').splitlines()[:3])
        return False, 'NVENC chưa dùng được; sẽ mã hóa bằng CPU.\n\n' + reason
    except Exception as exc:
        return False, f'NVENC chưa dùng được; sẽ mã hóa bằng CPU ({type(exc).__name__}).'


def is_nvenc_available() -> bool:
    return probe_nvenc()[0]

def escape_ffmpeg_filter_path(file_path: Path) -> str:
    r"""
    Escapes file path properly for FFmpeg single-quoted filtergraph values on Windows.
    Handles colons, single quotes, backslashes, and filtergraph brackets.
    """
    posix_path = file_path.as_posix()
    escaped = (
        posix_path
        .replace("\\", r"\\")
        .replace(":", r"\:")
        .replace("'", r"'\''")
        .replace("[", r"\[")
        .replace("]", r"\]")
    )
    return escaped

def build_single_mask_filter(mask_config: Dict, idx: int = 0) -> str:
    """Builds FFmpeg filter string for a single mask area."""
    style = mask_config.get("style", "black_bar")
    x_pos = float(mask_config.get("x_pos", 0.05))
    y_pos = float(mask_config.get("y_pos", 0.80))
    width = float(mask_config.get("width", 0.90))
    height = float(mask_config.get("height", 0.16))

    # Keep the entered mask geometry unrestricted, but clip its visible part to
    # the video frame so FFmpeg crop/overlay filters remain valid.
    x_end = x_pos + max(0.0, width)
    y_end = y_pos + max(0.0, height)
    x_pos = max(0.0, min(1.0, x_pos))
    y_pos = max(0.0, min(1.0, y_pos))
    width = max(0.0, min(1.0, x_end) - x_pos)
    height = max(0.0, min(1.0, y_end) - y_pos)

    if width <= 0 or height <= 0:
        return ""

    if style == "blur":
        # Professional blur that obscures original hardcoded subtitles cleanly
        v0, v1, v1_blur = f"v{idx*2}", f"v{idx*2+1}", f"v{idx*2+1}_blur"
        return (
            f"split[{v0}][{v1}];"
            f"[{v1}]crop=iw*{width:.4f}:ih*{height:.4f}:iw*{x_pos:.4f}:ih*{y_pos:.4f},"
            f"avgblur=sizeX=22:sizeY=22[{v1_blur}];"
            f"[{v0}][{v1_blur}]overlay=W*{x_pos:.4f}:H*{y_pos:.4f}"
        )
    elif style == "solid":
        # Solid opaque black bar (100% black)
        return f"drawbox=x=iw*{x_pos:.4f}:y=ih*{y_pos:.4f}:w=iw*{width:.4f}:h=ih*{height:.4f}:color=black:t=fill"
    elif style == "semi":
        # Semi-transparent black bar (60% opacity)
        return f"drawbox=x=iw*{x_pos:.4f}:y=ih*{y_pos:.4f}:w=iw*{width:.4f}:h=ih*{height:.4f}:color=black@0.60:t=fill"
    else:
        # Default: Elegant translucent black bar (85% opacity)
        return f"drawbox=x=iw*{x_pos:.4f}:y=ih*{y_pos:.4f}:w=iw*{width:.4f}:h=ih*{height:.4f}:color=black@0.85:t=fill"

def build_mask_filter(mask_config: Dict | list) -> tuple[str, bool]:
    """
    Builds FFmpeg filter for one or multiple masking/blurring regions.
    Returns (filter_string, is_complex).
    """
    if not mask_config:
        return "null", False

    configs = []
    if isinstance(mask_config, list):
        configs = [m for m in mask_config if isinstance(m, dict) and m.get("enabled", True)]
    elif isinstance(mask_config, dict):
        if "masks" in mask_config and isinstance(mask_config["masks"], list):
            configs = [m for m in mask_config["masks"] if isinstance(m, dict) and m.get("enabled", True)]
        elif mask_config.get("enabled", True):
            configs = [mask_config]

    if not configs:
        return "null", False

    filter_parts = []
    for idx, cfg in enumerate(configs):
        part = build_single_mask_filter(cfg, idx=idx)
        if part:
            filter_parts.append(part)

    if not filter_parts:
        return "null", False

    needs_complex_filter = any("split[" in part for part in filter_parts)
    return ",".join(filter_parts), needs_complex_filter

def burn_subtitles(
    input_video: str | Path,
    subtitle_file: Optional[str | Path] = None,
    output_video: Optional[str | Path] = None,
    mode: str = "hardsub", # 'hardsub' or 'softsub'
    use_gpu: bool = True,
    mask_config: Optional[Dict] = None
) -> Path:
    """
    Adds subtitles to video, with optional mask/blur to cover the original subtitle.
    """
    video_path = Path(input_video).resolve()
    if not video_path.exists():
        raise FileNotFoundError(f"Input video not found: {video_path}")

    sub_path = Path(subtitle_file).resolve() if subtitle_file else None

    if output_video is None:
        tag = "_hardsub" if mode == "hardsub" else "_softsub"
        output_path = video_path.parent / f"{video_path.stem}{tag}.mp4"
    else:
        output_path = Path(output_video).resolve()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    encoder = None

    if mode == "softsub" and sub_path:
        print(f"[VideoBurner] Generating softsub (stream copy, ultra fast)...")
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path),
            "-i", str(sub_path),
            "-c:v", "copy",
            "-c:a", "copy",
            "-c:s", "mov_text",
            "-metadata:s:s:0", "language=vie",
            "-metadata:s:s:0", "title=Tiếng Việt",
            str(output_path)
        ]
    else:
        # Hardsub with optional subtitle masking/blurring
        encoder = "libx264"
        encoder_args = ["-preset", "veryfast", "-crf", "22"]

        if use_gpu and is_nvenc_available():
            print("[VideoBurner] NVENC GPU acceleration detected! Using h264_nvenc...")
            encoder = "h264_nvenc"
            encoder_args = ["-preset", "p4", "-cq", "23"]

        # mask_config can be either one config dictionary or a list of configs.
        has_mask = bool(mask_config)
        escaped_sub = escape_ffmpeg_filter_path(sub_path) if sub_path else None

        filter_arg_name = "-vf"
        if has_mask:
            mask_filter, is_complex = build_mask_filter(mask_config)
            if mask_filter and mask_filter != "null":
                if is_complex:
                    filter_arg_name = "-filter_complex"
                    if escaped_sub:
                        vf_filter = f"{mask_filter}[v_masked];[v_masked]subtitles='{escaped_sub}'"
                    else:
                        vf_filter = mask_filter
                else:
                    if escaped_sub:
                        vf_filter = f"{mask_filter},subtitles='{escaped_sub}'"
                    else:
                        vf_filter = mask_filter
            else:
                vf_filter = f"subtitles='{escaped_sub}'" if escaped_sub else None
        else:
            if escaped_sub:
                vf_filter = f"subtitles='{escaped_sub}'"
            else:
                vf_filter = None

        if not vf_filter:
            # No sub, no mask, just copy
            shutil.copy2(video_path, output_path)
            return output_path

        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path),
            filter_arg_name, vf_filter,
            "-c:v", encoder,
            *encoder_args,
            "-c:a", "copy",
            str(output_path)
        ]

    print(f"[VideoBurner] Running FFmpeg command: {' '.join(cmd)}")
    res = run_ffmpeg_with_logs(cmd)
    if res.returncode != 0:
        if encoder == "h264_nvenc":
            print(f"[VideoBurner] NVENC encoding failed, retrying with CPU libx264...")
            fallback_cmd = [
                "ffmpeg", "-y",
                "-i", str(video_path),
                filter_arg_name, vf_filter,
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "22",
                "-c:a", "copy",
                str(output_path)
            ]
            res2 = run_ffmpeg_with_logs(fallback_cmd)
            if res2.returncode != 0:
                raise RuntimeError(f"FFmpeg hardsub failed:\n{res2.stderr}")
        else:
            raise RuntimeError(f"FFmpeg burning failed:\n{res.stderr}")

    print(f"[VideoBurner] Video successfully created: {output_path}")
    return output_path
