import sys
import os
import wave
import asyncio
import subprocess
import base64
import json
import urllib.error
import urllib.parse
import urllib.request
import re
import unicodedata
import hashlib
import math
import uuid
from modules.video_burner import run_ffmpeg_with_logs
from modules.job_state import check_cancelled, write_json
from functools import lru_cache
from pathlib import Path
from typing import List, Dict, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import av
import edge_tts
import numpy as np
from tqdm import tqdm

AVAILABLE_VOICES = {
    "vi-VN-HoaiMyNeural": "Nữ miền Bắc (Hoài My)",
    "vi-VN-NamMinhNeural": "Nam miền Bắc (Nam Minh)",
}

SAMPLE_RATE = 24000  # 24kHz standard for Edge TTS neural voices


@lru_cache(maxsize=1)
def get_vieneu_nano():
    try:
        from vieneu import Vieneu
    except ImportError as exc:
        raise RuntimeError("Voice VieNeu cần cài package miễn phí bằng lệnh: pip install vieneu") from exc
    return Vieneu(mode="v3nano")


def synthesize_vieneu_tts(text: str, voice: str, output_path: Path) -> None:
    """Run VieNeu Nano locally; the first call downloads its model weights."""
    tts = get_vieneu_nano()
    audio = tts.infer(text, voice=voice)
    tts.save(audio, str(output_path))


def synthesize_google_tts(text: str, voice: str, rate: str, api_key: str, output_path: Path) -> None:
    """Synthesize one Vietnamese clip with Google Cloud Text-to-Speech."""
    speed_pct = int(rate.strip().rstrip("%")) if rate else 0
    speaking_rate = max(0.25, min(2.0, 1.0 + speed_pct / 100.0))
    audio_config = {"audioEncoding": "MP3"}
    if "Chirp3-HD" not in voice:
        audio_config.update({"sampleRateHertz": SAMPLE_RATE, "speakingRate": speaking_rate})
    body = json.dumps({
        "input": {"text": text},
        "voice": {"languageCode": "vi-VN", "name": voice},
        "audioConfig": audio_config,
    }).encode("utf-8")
    url = "https://texttospeech.googleapis.com/v1/text:synthesize?" + urllib.parse.urlencode({"key": api_key})
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Google Cloud TTS API returned HTTP {error.code}: {details[:500]}") from error
    audio_content = payload.get("audioContent")
    if not audio_content:
        raise RuntimeError("Google Cloud TTS returned no audio content.")
    output_path.write_bytes(base64.b64decode(audio_content))


def build_atempo_filter(tempo: float) -> str:
    """
    Builds FFmpeg atempo filter chain to handle any tempo within [0.25, 4.0].
    FFmpeg's atempo filter accepts parameters only in the range [0.5, 2.0].
    """
    tempo = max(0.25, min(4.0, float(tempo)))
    filters = []
    while tempo > 2.0:
        filters.append("atempo=2.0")
        tempo /= 2.0
    while tempo < 0.5:
        filters.append("atempo=0.5")
        tempo /= 0.5
    filters.append(f"atempo={tempo:.6f}")
    return ",".join(filters)


def get_edge_tts_variations(text: str) -> list[str]:
    """
    Generates alternative punctuation and formatting variants when Edge TTS
    triggers its internal Azure backend bug (NoAudioReceived) on certain Vietnamese phrases.
    """
    cleaned = re.sub(r"\s+", " ", text).strip()
    variants = [cleaned]

    # Variation 1: If text contains commas, replace with period + space (new clause)
    if "," in cleaned:
        v1 = re.sub(r",\s*", ". ", cleaned)
        if v1 not in variants:
            variants.append(v1)

    # Variation 2: Strip trailing punctuation
    v2 = cleaned.rstrip(".!?,;: ")
    if v2 and v2 not in variants:
        variants.append(v2)

    # Variation 3: Toggle trailing period
    if cleaned.endswith("."):
        v3 = cleaned[:-1]
        if v3 not in variants:
            variants.append(v3)
    else:
        v3 = cleaned + "."
        if v3 not in variants:
            variants.append(v3)

    # Variation 4: Trailing ellipsis
    v4 = cleaned.rstrip(".!?,;: ") + "..."
    if v4 not in variants:
        variants.append(v4)

    return variants


async def generate_single_clip(
    text: str,
    voice: str,
    output_path: Path,
    rate: str = "+0%",
    google_tts_api_key: Optional[str] = None,
    max_retries: int = 3,
    keep_voice: bool = True,
    progress_callback=None
) -> bool:
    """
    Generates one audio clip using the selected provider and voice consistently.
    Does not switch providers after a failure because that would mix voices.
    """
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return False

    if voice.startswith(("google:", "local:")):
        if voice.startswith('google:') and not google_tts_api_key:
            raise RuntimeError("Voice Google cần Google Cloud Text-to-Speech API key.")
        for attempt in range(max_retries):
            check_cancelled()
            if progress_callback:
                progress_callback(f"Đang tạo giọng · thử lần {attempt + 1}/{max_retries}")
            output_path.unlink(missing_ok=True)
            try:
                if voice.startswith('google:'):
                    await asyncio.to_thread(synthesize_google_tts, text, voice.removeprefix('google:'), rate, google_tts_api_key, output_path)
                else:
                    await asyncio.to_thread(synthesize_vieneu_tts, text, voice.removeprefix('local:'), output_path)
                check_cancelled()
                if output_path.exists() and valid_audio_clip(output_path):
                    return True
            except InterruptedError:
                raise
            except Exception as exc:
                print(f"[VoiceGenerator] Lỗi giọng đã chọn, lần {attempt + 1}: {type(exc).__name__}")
            output_path.unlink(missing_ok=True)
            if attempt + 1 < max_retries:
                await asyncio.sleep(min(attempt + 1, 4))
        return False

    # Primary generator: Edge TTS with retry and intelligent text variation
    last_error = "Edge TTS không trả về audio."
    candidates = get_edge_tts_variations(text)

    for cand_idx, candidate in enumerate(candidates):
        retries_for_cand = max_retries if cand_idx == 0 else 2
        for attempt in range(retries_for_cand):
            check_cancelled()
            if progress_callback:
                progress_callback(f"Đang thử lại lần {attempt + 1}" if attempt else "Đang yêu cầu giọng đã chọn")
            try:
                # Never let a partial file from a failed request count as a valid clip.
                output_path.unlink(missing_ok=True)
                communicate = edge_tts.Communicate(candidate, voice, rate=rate)
                task = asyncio.create_task(communicate.save(str(output_path)))
                try:
                    deadline = asyncio.get_running_loop().time() + 45
                    while not task.done():
                        check_cancelled()
                        if asyncio.get_running_loop().time() > deadline:
                            raise TimeoutError('TTS quá thời gian chờ 45 giây.')
                        await asyncio.wait({task}, timeout=.2)
                    await task
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                if output_path.exists() and valid_audio_clip(output_path):
                    if cand_idx > 0:
                        print(f"[VoiceGenerator] Đã tạo clip thành công bằng biến thể câu: '{candidate}'")
                    return True
                last_error = "Edge TTS trả về file rỗng hoặc quá nhỏ."
            except InterruptedError:
                output_path.unlink(missing_ok=True)
                raise
            except edge_tts.exceptions.NoAudioReceived as e:
                last_error = f"Edge TTS không trả audio: {e}"
            except Exception as e:
                last_error = f"{type(e).__name__}: {e}"

            if output_path.exists():
                try:
                    output_path.unlink(missing_ok=True)
                except Exception:
                    pass

            if attempt + 1 < retries_for_cand:
                delay = min(1.0 * (1.5 ** attempt), 4.0)
                await asyncio.sleep(delay)

    # Provider/voice substitution is never implicit. Failed cues remain actionable.
    print(f"[VoiceGenerator] Tạo clip thất bại sau nhiều lần thử (voice={voice}): {last_error}")
    return False


def decode_audio_pcm(file_path: Path, target_sr: int = SAMPLE_RATE) -> bytes:
    """Decodes any audio file (MP3, WAV, AAC) to raw 16-bit signed mono PCM bytes."""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=target_sr)
    buf = bytearray()
    with av.open(str(file_path)) as container:
        for frame in container.decode(audio=0):
            for rf in resampler.resample(frame):
                buf.extend(rf.to_ndarray().tobytes())
        for rf in resampler.resample(None):
            buf.extend(rf.to_ndarray().tobytes())
    return bytes(buf)


def valid_audio_clip(path):
    try:
        samples = np.frombuffer(decode_audio_pcm(path), dtype=np.int16)
        return bool(len(samples) and np.any(np.abs(samples.astype(np.int32)) > 250))
    except Exception:
        return False


def trim_silence_pcm(
    pcm_bytes: bytes,
    target_sr: int = SAMPLE_RATE,
    threshold: int = 250,
    pad_start_ms: int = 35,
    pad_end_ms: int = 50
) -> bytes:
    """
    Trims leading and trailing silence from synthesized audio.
    Ensures voice starts promptly when the subtitle appears and avoids unnecessary speedups.
    """
    samples = np.frombuffer(pcm_bytes, dtype=np.int16)
    if len(samples) == 0:
        return pcm_bytes

    non_zero = np.where(np.abs(samples.astype(np.int32)) > threshold)[0]
    if len(non_zero) == 0:
        return pcm_bytes

    start_pad = int(pad_start_ms * target_sr / 1000)
    end_pad = int(pad_end_ms * target_sr / 1000)
    start_idx = max(0, non_zero[0] - start_pad)
    end_idx = min(len(samples), non_zero[-1] + 1 + end_pad)

    return samples[start_idx:end_idx].tobytes()


def fit_audio_clip_dynamic(input_mp3: Path, target_duration: float, output_mp3: Path) -> Path:
    """
    Dynamically adjusts audio clip pace to smoothly fill its target slot.
    - If clip is too long: gently speeds up (atempo up to 1.50x)
    - If clip is too short: gently slows down (atempo down to 0.86x) to eliminate awkward dead air
    - Preserves natural pitch and clear Vietnamese pronunciation.
    """
    if not input_mp3.exists() or input_mp3.stat().st_size <= 500:
        return input_mp3

    try:
        c = av.open(str(input_mp3))
        dur = float(c.duration) / 1000000.0 if c.duration else 0.0
        c.close()

        if dur <= 0.2:
            return input_mp3

        desired_dur = max(0.5, target_duration - 0.22)
        ratio = dur / desired_dur

        if ratio > 1.06:
            tempo = min(ratio, 1.50)
        elif ratio < 0.94 and dur >= 1.0:
            tempo = max(ratio, 0.86)
        else:
            tempo = 1.0

        if abs(tempo - 1.0) > 0.04:
            cmd = [
                "ffmpeg", "-y",
                "-i", str(input_mp3),
                "-filter:a", f"atempo={tempo:.2f}",
                str(output_mp3)
            ]
            subprocess.run(cmd, check=True, capture_output=True)
            if output_mp3.exists() and output_mp3.stat().st_size > 500:
                return output_mp3
    except Exception as e:
        print(f"[VoiceGenerator] Pace adjustment notice: {e}")

    return input_mp3


def get_media_duration(file_path: Path) -> float:
    """Gets audio/video duration in seconds using ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(file_path)
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        return float(res.stdout.strip())
    except Exception:
        return 0.0


def check_media_has_audio(file_path: Path) -> bool:
    """Checks if the video has an audio stream."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a:0",
        "-show_entries", "stream=codec_name",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(file_path)
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return bool(res.stdout.strip())
    except Exception:
        return False


def extract_spoken_text_from_segment(seg: Dict) -> str:
    r"""
    Extracts the full Vietnamese spoken script from a subtitle segment.
    Correctly joins multi-line wrapped text so NO words are dropped!
    Filters out ASS position tags ({\an2\pos...}) and foreign text if bilingual.
    """
    raw_text = seg.get("vietsub_text") or seg.get("text") or ""
    cleaned = re.sub(r"\{.*?\}", "", str(raw_text)).replace("\\N", "\n").strip()

    if not cleaned:
        return ""

    lines = [l.strip() for l in cleaned.splitlines() if l.strip()]
    if not lines:
        return ""

    if seg.get("vietsub_text"):
        return " ".join(lines)

    def has_vietnamese_marks(line: str) -> bool:
        return any(
            char in "ăâđêôơưĂÂĐÊÔƠƯ"
            or unicodedata.category(char) == "Mn"
            for char in unicodedata.normalize("NFD", line)
        )

    # App bilingual SRTs place the translated Vietnamese line after the source.
    vietnamese_lines = [line for line in lines if has_vietnamese_marks(line)]

    cjk_lines = [line for line in lines if any("\u4e00" <= char <= "\u9fff" for char in line)]
    if cjk_lines:
        non_cjk_lines = [line for line in lines if line not in cjk_lines]
        if non_cjk_lines:
            return " ".join(non_cjk_lines)

    # With no reliable language marker, keep the complete script rather than
    # dropping wrapped lines or guessing which one the user intended.
    return " ".join(lines)


class VoiceGenerator:
    """
    Flowing Narration Voiceover Generator.
    Guarantees continuous, natural speech rhythm without awkward dead gaps,
    while keeping pace strictly aligned with video events!
    """
    def __init__(self, voice: str = "vi-VN-HoaiMyNeural", temp_dir: Optional[Path] = None, google_tts_api_key: Optional[str] = None, keep_voice: bool = True, progress_callback=None):
        self.voice = voice
        self.keep_voice = keep_voice
        self.progress_callback = progress_callback
        self.google_tts_api_key = google_tts_api_key
        self.temp_dir = temp_dir or Path("temp")
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir = Path(__file__).resolve().parent.parent / "temp" / "tts_cache_v2"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cached_clip(self, text: str, extension: str) -> Path:
        """Cache only complete, decodable clips; credentials never enter the key."""
        text = re.sub(r"\s+", " ", text).strip()
        key = hashlib.sha256(json.dumps(["strict-v2", self.voice, text, "+0%", SAMPLE_RATE, "v3nano"], ensure_ascii=False).encode()).hexdigest()
        cached = self.cache_dir / f"{key}.{extension}"
        if cached.exists():
            try:
                samples = np.frombuffer(decode_audio_pcm(cached), dtype=np.int16)
                if len(samples) and np.any(np.abs(samples.astype(np.int32)) > 250):
                    return cached
            except Exception:
                pass
        pending = self.cache_dir / f"{key}.{uuid.uuid4().hex}.{extension}"
        try:
            ok = asyncio.run(generate_single_clip(
                text, self.voice, pending, rate="+0%", google_tts_api_key=self.google_tts_api_key,
                keep_voice=self.keep_voice, progress_callback=self.progress_callback
            ))
            samples = np.frombuffer(decode_audio_pcm(pending), dtype=np.int16) if ok else np.array([], dtype=np.int16)
            if not len(samples) or not np.any(np.abs(samples.astype(np.int32)) > 250):
                raise RuntimeError(f"Không tạo được audio hợp lệ bằng {self.voice}.")
            pending.replace(cached)
            # Short polite pause after a fresh remote generation to prevent tripping Edge TTS rate limits
            import time
            time.sleep(0.15)
        finally:
            pending.unlink(missing_ok=True)
        return cached

    def prepare_clips(self, segments, total_duration, speech_speed=1.0, report_path=None, *, on_checked=None):
        """Generate every cue, checkpoint each result, then block unsafe timelines."""
        speed = float(speech_speed)
        if not math.isfinite(total_duration) or total_duration <= 0 or not .5 <= speed <= 2:
            raise ValueError("Thời lượng hoặc tốc độ không hợp lệ.")
        cues = sorted((dict(s) for s in segments), key=lambda s: float(s["start"]))
        if not cues:
            raise ValueError("Kịch bản trống.")
        for cue in cues:
            start, end = float(cue['start']), float(cue['end'])
            if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= total_duration + .001):
                raise ValueError(f"Mốc thời gian câu {cue.get('id', '?')} không hợp lệ hoặc vượt video.")
        report = {"voice": self.voice, "speed": speed, "segments": [], "ready": False}
        prepared = []
        started = __import__('time').monotonic()
        original_callback = self.progress_callback
        for i, cue in enumerate(cues):
            check_cancelled()
            label = f"câu {i + 1}/{len(cues)}"
            elapsed = __import__('time').monotonic() - started
            eta = f" · còn khoảng {elapsed / i * (len(cues) - i):.0f}s (ước tính)" if i else ""
            if original_callback:
                original_callback(f"Đang tạo giọng {label}{eta}")
            self.progress_callback = (lambda msg, label=label: original_callback(f"{label}: {msg}")) if original_callback else None
            cue_speed = float(cue.get('speech_speed', speed))
            if not .5 <= cue_speed <= 2:
                raise ValueError('Tốc độ câu ngoài giới hạn.')
            row = {"id": cue.get('id', i + 1), "text": extract_spoken_text_from_segment(cue),
                   "start": float(cue['start']), "end": float(cue['end']), "speed": cue_speed, "issues": []}
            try:
                if not row['text']:
                    raise ValueError("Câu không có lời đọc.")
                raw = self._cached_clip(row['text'], 'wav' if self.voice.startswith('local:') else 'mp3')
                final = raw
                if abs(cue_speed - 1) > .001:
                    key = hashlib.sha256(raw.read_bytes() + f":{cue_speed}:tempo-v1".encode()).hexdigest()
                    final = self.cache_dir / f"{key}.wav"
                    try:
                        valid_tempo_cache = final.exists() and bool(decode_audio_pcm(final))
                    except Exception:
                        valid_tempo_cache = False
                    if not valid_tempo_cache:
                        pending = final.with_name(f"{key}.{uuid.uuid4().hex}.wav")
                        try:
                            result = subprocess.run(['ffmpeg', '-y', '-i', str(raw), '-af', build_atempo_filter(cue_speed), str(pending)], capture_output=True)
                            if result.returncode:
                                raise RuntimeError("Không chỉnh được tốc độ giọng.")
                            decode_audio_pcm(pending)
                            pending.replace(final)
                        finally:
                            pending.unlink(missing_ok=True)
                pcm = trim_silence_pcm(decode_audio_pcm(final))
                samples = np.frombuffer(pcm, dtype=np.int16)
                if not len(samples) or not np.any(np.abs(samples.astype(np.int32)) > 250):
                    raise ValueError("Audio rỗng hoặc im lặng.")
                duration = len(samples) / SAMPLE_RATE
                row.update(audio=str(final), duration=duration, spoken_end=row['start'] + duration,
                           overflow_seconds=max(0, duration - (row['end'] - row['start'])),
                           truncated_at_video_end=row['start'] + duration > total_duration + .02)
                if row['overflow_seconds'] > .02:
                    row['issues'].append('Lời đọc dài hơn thời gian phụ đề')
                if row['truncated_at_video_end']:
                    row['issues'].append('Lời đọc vượt cuối video')
                prepared.append((row, samples))
            except InterruptedError:
                raise
            except Exception as exc:
                row['issues'].append(str(exc))
                row['status'] = 'error'
            finally:
                self.progress_callback = original_callback
            row.setdefault('status', 'ready' if not row['issues'] else 'needs_edit')
            report['segments'].append(row)
            if report_path:
                write_json(report_path, report)
            if on_checked:
                on_checked(i + 1, len(cues))
        active_end = 0
        for row in report['segments']:
            if row['start'] < active_end - .02:
                row['issues'].append('Chồng tiếng với câu trước')
                row['status'] = 'needs_edit'
            active_end = max(active_end, row.get('spoken_end', row['start']))
        report['ready'] = all(not row['issues'] for row in report['segments'])
        if report_path:
            write_json(report_path, report)
        return report, prepared

    def create_synced_dubbing(self, segments, total_duration, output_audio, speech_speed=1.0):
        output_audio = Path(output_audio).resolve()
        output_audio.parent.mkdir(parents=True, exist_ok=True)
        report_path = output_audio.with_suffix('.timing.json')
        report, prepared = self.prepare_clips(segments, total_duration, speech_speed, report_path)
        if not report['ready']:
            details = '; '.join(f"Câu {r['id']}: {', '.join(r['issues'])}" for r in report['segments'] if r['issues'])
            raise RuntimeError(f"Chưa thể xuất: {details}. Sửa lời/thời gian hoặc nghe thử tốc độ trước khi xuất. Báo cáo: {report_path}")
        check_cancelled()
        timeline = np.zeros(int(total_duration * SAMPLE_RATE), dtype=np.int16)
        for row, samples in prepared:
            start = int(row['start'] * SAMPLE_RATE)
            count = min(len(samples), len(timeline) - start)
            timeline[start:start + count] = samples[:count]
        temp_wav = self.temp_dir / f"timeline_{uuid.uuid4().hex}.wav"
        try:
            with wave.open(str(temp_wav), 'wb') as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(SAMPLE_RATE)
                audio.writeframes(timeline.tobytes())
            if output_audio.suffix.lower() == '.mp3':
                subprocess.run(['ffmpeg', '-y', '-i', str(temp_wav), '-c:a', 'libmp3lame', '-b:a', '192k', str(output_audio)], check=True, capture_output=True)
            else:
                import shutil
                shutil.copy2(temp_wav, output_audio)
        finally:
            temp_wav.unlink(missing_ok=True)
        return output_audio


def merge_voiceover_into_video(
    video_path: Path,
    voiceover_path: Path,
    output_video: Path,
    original_volume: float = 0.0,
    voice_volume: float = 1.30,
    use_gpu: bool = True,
    ducking: bool = True
) -> Path:
    """
    Merges voiceover with video using Audio Ducking.
    Handles videos without native audio stream gracefully without crashing.
    """
    video_path = Path(video_path).resolve()
    voice_path = Path(voiceover_path).resolve()
    output_video = Path(output_video).resolve()
    output_video.parent.mkdir(parents=True, exist_ok=True)

    has_orig_audio = check_media_has_audio(video_path)

    if has_orig_audio and original_volume > 0.001:
        filter_complex = (
            f"[0:a]volume={max(0.0, original_volume):.4f}[a0];"
            f"[1:a]volume={max(0.0, voice_volume):.4f}[a1];"
            + ("[a1]asplit=2[sc][voice];[a0][sc]sidechaincompress=threshold=0.025:ratio=8:attack=15:release=250[bed];"
             "[bed][voice]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95:level=false:latency=true[aout]" if ducking else
             "[a0][a1]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95:level=false:latency=true[aout]")
        )
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path),
            "-i", str(voice_path),
            "-filter_complex", filter_complex,
            "-map", "0:v:0",
            "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            str(output_video)
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path),
            "-i", str(voice_path),
            "-filter:a", f"volume={max(0.0, voice_volume):.4f},alimiter=limit=0.95:level=false:latency=true",
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            str(output_video)
        ]

    print(f"[VoiceGenerator] Đang trộn giọng thuyết minh vào video (Ducking)...")
    res = run_ffmpeg_with_logs(cmd)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg audio merge failed:\n{res.stderr}")

    print(f"[VoiceGenerator] Video lồng tiếng hoàn tất: {output_video}")
    return output_video


def adjust_original_audio_volume(
    video_path: Path,
    output_video: Path,
    original_volume: float = 1.0,
) -> Path:
    """Change only the source video's audio gain while copying its video stream."""
    video_path = Path(video_path).resolve()
    output_video = Path(output_video).resolve()
    output_video.parent.mkdir(parents=True, exist_ok=True)

    has_orig_audio = check_media_has_audio(video_path)
    if not has_orig_audio:
        import shutil
        shutil.copy2(video_path, output_video)
        return output_video

    cmd = [
        "ffmpeg", "-y", "-i", str(video_path),
        "-map", "0:v:0", "-map", "0:a:0",
        "-c:v", "copy", "-af", f"volume={max(0.0, original_volume):.4f},alimiter=limit=0.95:level=false:latency=true",
        "-c:a", "aac", "-b:a", "192k", str(output_video)
    ]
    res = run_ffmpeg_with_logs(cmd)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg volume adjustment failed:\n{res.stderr}")
    return output_video
