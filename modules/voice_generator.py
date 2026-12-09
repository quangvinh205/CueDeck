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
from tempfile import TemporaryDirectory
from threading import Lock
from modules.video_burner import run_ffmpeg_with_logs
from modules.job_state import check_cancelled, write_json
from modules.cue_splitter import MAX_CUE_WORDS, MAX_CUE_CHARS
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

PIPER_VOICES = {
    "vi_VN-vais1000-medium": "VAIS1000",
    "vi_VN-25hours_single-low": "25hours Single",
    "vi_VN-vivos-x_low": "VIVOS",
}
PERSONAL_VOICE_DIR = Path(__file__).resolve().parents[1] / "data" / "voice_profiles"
PERSONAL_VOICES = {
    "voice-1": "VieNeu Nano — Giọng của tôi (mẫu 1)",
    "voice-2": "VieNeu Nano — Giọng của tôi (mẫu 2)",
    "voice-turbo": "VieNeu Turbo — Giọng của tôi (nam miền Tây)",
    "voice-turbo-bright": "VieNeu Turbo — Giọng của tôi (nam miền Tây, bổng hơn)",
    "voice-review-food": "VieNeu Turbo — Review đồ ăn (nam miền Tây, tươi sáng)",
    "voice-review-wildlife": "VieNeu Turbo — Kể chuyện động vật (nam miền Tây, điềm rõ)",
}
PERSONAL_VOICE_SOURCES = {
    "voice-turbo-bright": "voice-turbo",
    "voice-review-food": "voice-turbo",
    "voice-review-wildlife": "voice-turbo",
}
# These are delivery variants of the enrolled speaker, not different speakers.
# Turbo ignores style prompts; use restrained sampling, pacing and pause changes.
REVIEW_VOICE_SETTINGS = {
    "voice-review-food": {
        "sampling": {"temperature": .75, "top_p": .92},
        "tempo": 1.04, "pause_min": .38, "pause_keep": .22,
    },
    "voice-review-wildlife": {
        "sampling": {"temperature": .65, "top_p": .88},
        "tempo": .96, "pause_min": .5, "pause_keep": .32,
    },
}
TURBO_BRIGHT_PITCH = 2 ** (.75 / 12)  # A small lift reduces pitch-shifting artifacts.
# Avoid stacking strong presence EQ, compression and limiting on cloned speech.
TURBO_BRIGHT_CLARITY_FILTER = (
    "highpass=f=70,"
    "equalizer=f=280:t=q:w=1:g=-1,"
    "equalizer=f=2800:t=q:w=1:g=1.2"
)
_piper_lock = Lock()
_vieneu_lock = Lock()
# Keep the enrolled reference: Turbo derives accent and delivery from its codes.
# A little less sampling variation and repetition pressure favors steady narration.
TURBO_NARRATION_SETTINGS = {
    "temperature": 0.7,
    "top_k": 25,
    "top_p": 0.9,
    "repetition_penalty": 1.1,
    "use_ref_codes": True,
}


def prepare_turbo_text(text: str) -> str:
    """Keep the script intact, with an explicit sentence ending for subtitle cues."""
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()
    if text and text[-1] not in '.!?…:;。！？\"\u201d\u2019':
        text += "."
    return text


def personal_voice_path(voice: str) -> Path:
    return PERSONAL_VOICE_DIR / f"{PERSONAL_VOICE_SOURCES.get(voice, voice)}.npz"


def smooth_turbo_pauses(audio: np.ndarray, sample_rate: int, min_gap=.42, keep_gap=.26) -> np.ndarray:
    """Shorten only sustained quiet gaps; keep speech and both gap edges intact."""
    audio = np.asarray(audio)
    win = max(1, int(sample_rate * .01))
    count = len(audio) // win
    if not count:
        return audio
    rms = np.sqrt(np.mean(audio[:count * win].reshape(count, win).astype(np.float64) ** 2, axis=1))
    threshold = max(1e-5, float(rms.max()) * .015)
    quiet = rms < threshold
    edges = np.diff(np.r_[False, quiet, False].astype(np.int8))
    parts, cursor = [], 0
    for first, last in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
        # Leave normal breaths alone. Never remove the beginning/end of speech.
        if first == 0 or last == count or (last - first) * win < sample_rate * min_gap:
            continue
        start, end = first * win, last * win
        keep = int(sample_rate * keep_gap / 2)
        parts.append(audio[cursor:start + keep])
        cursor = end - keep
    if not parts:
        return audio
    parts.append(audio[cursor:])
    return np.concatenate(parts)


def group_narration_cues(cues, speed):
    """Read neighboring subtitle lines together, within a bounded timing slot."""
    groups = []
    for cue in cues:
        text = extract_spoken_text_from_segment(cue)
        item = dict(cue, text=text, vietsub_text=text, cue_ids=[cue.get('id', len(groups) + 1)])
        if groups:
            prev = groups[-1]
            gap = float(cue['start']) - float(prev['end'])
            joined = prev['text'] + ' ' + text
            if (text and prev['text'] and 0 <= gap <= .2
                    and len(joined) <= MAX_CUE_CHARS
                    and len(joined.split()) <= MAX_CUE_WORDS
                    and float(cue['end']) - float(prev['start']) <= 6
                    and float(cue.get('speech_speed', speed)) == float(prev.get('speech_speed', speed))):
                prev.update(text=joined, vietsub_text=joined, end=cue['end'])
                prev['cue_ids'].extend(item['cue_ids'])
                continue
        groups.append(item)
    return groups


def normalize_voice_level(audio: np.ndarray) -> np.ndarray:
    """Use constant gain with peak headroom, without pumping or hard limiting."""
    audio = np.asarray(audio, dtype=np.float32)
    if not np.all(np.isfinite(audio)):
        raise ValueError('Audio có mẫu không hợp lệ.')
    peak = float(np.max(np.abs(audio))) if audio.size else 0
    if peak <= 1e-8:
        return audio
    rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))
    gain = min(.18 / max(rms, 1e-8), .89 / peak, 4.0)
    return audio * gain


def raise_voice_pitch(input_path: Path, output_path: Path) -> None:
    """Apply a small pitch lift, then constant gain without a formant shifter."""
    process_voice_audio(input_path, output_path, (
        f"rubberband=tempo=1:pitch={TURBO_BRIGHT_PITCH:.8f}:formant=shifted:pitchq=quality,"
        + TURBO_BRIGHT_CLARITY_FILTER
    ))


def process_voice_audio(input_path: Path, output_path: Path, filters: str) -> None:
    """Render a delivery variant with pitch-safe tempo and clean level adjustment."""
    result = subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", str(input_path),
        "-af", filters,
        "-ar", "48000", "-ac", "1", "-f", "f32le", "pipe:1",
    ], check=True, capture_output=True)
    audio = normalize_voice_level(np.frombuffer(result.stdout, dtype='<f4'))
    if not audio.size:
        raise ValueError('Không có audio sau khi xử lý giọng.')
    with wave.open(str(output_path), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(48000)
        wav.writeframes((audio * 32767).astype('<i2').tobytes())


@lru_cache(maxsize=1)
def get_piper_voice(name):
    from piper import PiperVoice
    from piper.download_voices import download_voice

    if name not in PIPER_VOICES:
        raise ValueError(f"Giọng Piper không hợp lệ: {name}")
    directory = Path(__file__).resolve().parents[1] / "data" / "piper"
    directory.mkdir(parents=True, exist_ok=True)
    model = directory / f"{name}.onnx"
    config = directory / f"{name}.onnx.json"
    if not (model.is_file() and config.is_file()):
        with TemporaryDirectory(dir=directory) as staging:
            download_voice(name, Path(staging))
            for target in (config, model):
                (Path(staging) / target.name).replace(target)
    return PiperVoice.load(str(model))


def synthesize_piper_tts(text, name, rate, output_path):
    from piper import SynthesisConfig

    speed_pct = int(str(rate or "0").strip().rstrip("%") or 0)
    speed = max(0.25, min(4.0, 1.0 + speed_pct / 100.0))
    with _piper_lock:
        voice = get_piper_voice(name)
        with wave.open(str(output_path), "wb") as audio:
            voice.synthesize_wav(text, audio, syn_config=SynthesisConfig(length_scale=1 / speed))


@lru_cache(maxsize=1)
def get_vieneu_nano():
    try:
        from vieneu import Vieneu
    except ImportError as exc:
        raise RuntimeError("Voice VieNeu cần cài package miễn phí bằng lệnh: pip install vieneu") from exc
    return Vieneu(mode="v3nano")


@lru_cache(maxsize=1)
def get_vieneu_turbo():
    from vieneu import Vieneu

    return Vieneu(mode="v3turbo", device="cpu", threads=4)


def synthesize_vieneu_tts(text: str, voice: str, output_path: Path) -> None:
    """Run VieNeu locally; the first call downloads its model weights."""
    # Shared CPU engines have mutable inference state; preview and export must
    # not interleave requests on the cached model.
    with _vieneu_lock:
        source_voice = PERSONAL_VOICE_SOURCES.get(voice, voice)
        tts = get_vieneu_turbo() if source_voice == "voice-turbo" else get_vieneu_nano()
        preset = voice
        if voice in PERSONAL_VOICES:
            with np.load(personal_voice_path(voice), allow_pickle=False) as profile:
                preset = dict(profile)
        if source_voice == "voice-turbo":
            review = REVIEW_VOICE_SETTINGS.get(voice, {})
            sampling = {**TURBO_NARRATION_SETTINGS, **review.get('sampling', {})}
            audio = tts.infer(prepare_turbo_text(text), voice=preset, **sampling)
            audio = smooth_turbo_pauses(
                audio, tts.sample_rate, review.get('pause_min', .42), review.get('pause_keep', .26)
            )
        else:
            audio = tts.infer(text, voice=preset)
        if voice == "voice-turbo-bright" or voice in REVIEW_VOICE_SETTINGS:
            with TemporaryDirectory(dir=output_path.parent) as staging:
                raw_path = Path(staging) / "original.wav"
                tts.save(audio, str(raw_path))
                if voice == "voice-turbo-bright":
                    raise_voice_pitch(raw_path, output_path)
                else:
                    process_voice_audio(raw_path, output_path, f"atempo={REVIEW_VOICE_SETTINGS[voice]['tempo']},highpass=f=65")
        else:
            if source_voice == "voice-turbo":
                audio = normalize_voice_level(audio)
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


def _normalize_edge_rate(rate: Optional[str]) -> str:
    """Ensure rate always matches Edge TTS's required '[+-]N%' format."""
    raw = str(rate or "+0%").strip().rstrip("%")
    try:
        pct = int(round(float(raw)))
    except ValueError:
        pct = 0
    pct = max(-90, min(200, pct))
    return f"{pct:+d}%"


def _sanitize_edge_text(text: str) -> str:
    """Normalize Unicode and remove invisible/control characters that trigger Edge TTS errors."""
    cleaned = unicodedata.normalize("NFC", str(text or ""))
    cleaned = re.sub(r"[\u200b-\u200f\ufeff]", "", cleaned)
    cleaned = re.sub(r"[\x00-\x1f\x7f]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def get_edge_tts_variations(text: str) -> list[str]:
    """
    Generates alternative punctuation and formatting variants when Edge TTS
    triggers its internal Azure backend bug (NoAudioReceived) on certain Vietnamese phrases.
    """
    cleaned = _sanitize_edge_text(text)
    if not cleaned:
        return []
    variants = [cleaned]

    # Variation 1: Simplify internal/trailing punctuation so the very next attempt
    # after NoAudioReceived avoids the exact punctuation pattern that failed.
    v_plain = re.sub(r"[,;:]+", " ", cleaned)
    v_plain = re.sub(r"\s+", " ", v_plain).strip().rstrip(".!?,;:… ")
    if v_plain and v_plain not in variants:
        variants.append(v_plain)

    # Variation 2: If text contains commas, replace with period + space (new clause)
    if "," in cleaned:
        v1 = re.sub(r",\s*", ". ", cleaned)
        if v1 not in variants:
            variants.append(v1)

    # Variation 3: Strip trailing punctuation
    v2 = cleaned.rstrip(".!?,;: ")
    if v2 and v2 not in variants:
        variants.append(v2)

    # Variation 4: Toggle trailing period
    if cleaned.endswith("."):
        v3 = cleaned[:-1]
        if v3 and v3 not in variants:
            variants.append(v3)
    else:
        v3 = cleaned + "."
        if v3 not in variants:
            variants.append(v3)

    # Variation 5: Trailing ellipsis
    v4 = cleaned.rstrip(".!?,;: ") + "..."
    if v4 != "..." and v4 not in variants:
        variants.append(v4)

    return variants


class VoiceServiceError(RuntimeError):
    """The selected service failed repeatedly; stop the batch for user action."""
    def __init__(self, voice, details):
        self.voice = voice
        self.report = None
        self.report_path = None
        super().__init__(
            f'Dịch vụ Edge TTS không tạo được audio cho giọng {voice}: {details}. '
            'Máy chủ Edge TTS miễn phí của Microsoft đang đóng kết nối/không trả audio cho các câu tiếng Việt chưa có sẵn trong cache. '
            'Đã dừng để tránh thử lại toàn bộ kịch bản. Hãy thử lại sau hoặc chuyển sang giọng offline trên máy (Piper / VieNeu) hoặc Google TTS.'
        )


async def generate_single_clip(
    text: str,
    voice: str,
    output_path: Path,
    rate: str = "+0%",
    google_tts_api_key: Optional[str] = None,
    max_retries: int = 3,
    keep_voice: bool = True,
    progress_callback=None,
    service_failure_limit: int = 2,
) -> bool:
    """
    Generates one audio clip using the selected provider and voice consistently.
    Does not switch providers after a failure because that would mix voices.
    """
    text = _sanitize_edge_text(text)
    if not text:
        return False

    if voice.startswith(("google:", "local:", "piper:")):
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
                elif voice.startswith('piper:'):
                    await asyncio.to_thread(synthesize_piper_tts, text, voice.removeprefix('piper:'), rate, output_path)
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
    if not any(ch.isalnum() for ch in text):
        return False
    edge_rate = _normalize_edge_rate(rate)
    failure_limit = max(2, int(service_failure_limit))
    last_error = "Edge TTS không trả về audio."
    candidates = get_edge_tts_variations(text)
    service_failures = 0

    for cand_idx, candidate in enumerate(candidates):
        retries_for_cand = max_retries if cand_idx == 0 else 2
        for attempt in range(retries_for_cand):
            check_cancelled()
            if progress_callback:
                progress_callback(f"Đang thử lại lần {attempt + 1}" if attempt else "Đang yêu cầu giọng đã chọn")
            try:
                # Never let a partial file from a failed request count as a valid clip.
                output_path.unlink(missing_ok=True)
                communicate = edge_tts.Communicate(candidate, voice, rate=edge_rate)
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
                service_failures += 1
                if service_failures >= failure_limit:
                    output_path.unlink(missing_ok=True)
                    raise VoiceServiceError(voice, last_error) from e
                # Move directly to the next text variation instead of retrying
                # the identical failing string before the fast-fail limit hits.
                if cand_idx + 1 < len(candidates):
                    output_path.unlink(missing_ok=True)
                    await asyncio.sleep(0.8)
                    check_cancelled()
                    break
            except Exception as e:
                last_error = f"{type(e).__name__}: {e}"
                # Transport outages cannot be repaired by changing punctuation.
                if isinstance(e, (TimeoutError, ConnectionError)) or type(e).__module__.startswith('aiohttp'):
                    service_failures += 1
                    if service_failures >= failure_limit:
                        output_path.unlink(missing_ok=True)
                        raise VoiceServiceError(voice, last_error) from e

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
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", check=True)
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
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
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

    # App bilingual SRTs place the translated Vietnamese line after the source.
    cjk_lines = [line for line in lines if any("\u4e00" <= char <= "\u9fff" for char in line)]
    if cjk_lines:
        non_cjk_lines = [line for line in lines if line not in cjk_lines]
        if non_cjk_lines:
            return " ".join(non_cjk_lines)

    # With no reliable language marker, keep the complete script rather than
    # dropping wrapped lines or guessing which one the user intended.
    return " ".join(lines)


_file_hash_cache: Dict[tuple, str] = {}
_file_hash_lock = Lock()


def _file_sha256_cached(path: Path) -> str:
    """Hash a file at most once per (path, mtime_ns, size) to avoid repeated disk I/O."""
    stat = path.stat()
    cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _file_hash_lock:
        digest = _file_hash_cache.get(cache_key)
    if digest is not None:
        return digest
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with _file_hash_lock:
        if len(_file_hash_cache) > 512:
            _file_hash_cache.clear()
        _file_hash_cache[cache_key] = digest
    return digest


def _sec_to_samples(seconds: float) -> int:
    """Convert seconds to PCM sample index consistently across validation and export."""
    return int(round(float(seconds) * SAMPLE_RATE))


class VoiceTimingError(RuntimeError):
    """A completed voice check that needs editing, rather than a render crash."""
    def __init__(self, report, report_path):
        self.report = report
        self.report_path = report_path
        bad = [r for r in report['segments'] if r['issues']]
        numbers = ', '.join(str(r['id']) for r in bad[:8])
        super().__init__(f'{len(bad)} nhóm câu chưa khớp thời gian (câu {numbers}). '
                         'Xem bảng kiểm tra giọng đọc để rút gọn hoặc chỉnh tốc độ.')


def schedule_small_overflows(rows, total_duration, max_shift=.15):
    """Borrow a little following slack without changing subtitle timestamps.

    Commit only when the complete chain fits. All calculations use PCM sample
    positions, so validation and export cannot disagree through float rounding.
    """
    timing_issues = {'Lời đọc lấn sang câu tiếp theo', 'Chồng tiếng với câu trước'}
    if not rows or any(r.get('status') == 'error' or
                       any(issue not in timing_issues for issue in r['issues']) for r in rows):
        return False
    starts, previous_end = [], 0
    allowance = round(max_shift * SAMPLE_RATE)
    total_samples = _sec_to_samples(total_duration)
    for row in rows:
        original = _sec_to_samples(row['start'])
        actual = max(original, previous_end)
        if actual - original > allowance:
            return False
        starts.append(actual)
        previous_end = actual + round(row['duration'] * SAMPLE_RATE)
    if previous_end > total_samples:
        return False
    for i, (row, start) in enumerate(zip(rows, starts)):
        next_start = starts[i + 1] if i + 1 < len(starts) else total_samples
        orig_start = _sec_to_samples(row['start'])
        row.update(audio_start=start / SAMPLE_RATE,
                   schedule_shift_seconds=(start - orig_start) / SAMPLE_RATE,
                   borrowed_slack_seconds=(starts[i + 1] - _sec_to_samples(rows[i + 1]['start'])) / SAMPLE_RATE if i + 1 < len(starts) else 0,
                   available_duration=(next_start - start) / SAMPLE_RATE,
                   spoken_end=(start + round(row['duration'] * SAMPLE_RATE)) / SAMPLE_RATE)
        row['issues'] = [issue for issue in row['issues'] if issue not in timing_issues]
        row['status'] = 'ready' if not row['issues'] else 'needs_edit'
    return True


class VoiceGenerator:
    """
    Flowing Narration Voiceover Generator.
    Guarantees continuous, natural speech rhythm without awkward dead gaps,
    while keeping pace strictly aligned with video events!
    """
    def __init__(self, voice: str = "vi-VN-HoaiMyNeural", temp_dir: Optional[Path] = None, google_tts_api_key: Optional[str] = None, keep_voice: bool = True, progress_callback=None, *, auto_fit=False, max_speed=1.5):
        self.voice = voice
        self.keep_voice = keep_voice
        self.progress_callback = progress_callback
        self.google_tts_api_key = google_tts_api_key
        self.auto_fit = bool(auto_fit)
        self.max_speed = float(max_speed)
        if not math.isfinite(self.max_speed) or not .5 <= self.max_speed <= 2:
            raise ValueError('Giới hạn tốc độ phải từ 0.5x đến 2x.')
        self.temp_dir = temp_dir or Path("temp")
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir = Path(__file__).resolve().parent.parent / "temp" / "tts_cache_v2"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cached_clip(self, text: str, extension: str) -> Path:
        """Cache only complete, decodable clips; credentials never enter the key."""
        text = re.sub(r"\s+", " ", text).strip()
        synthesis_version = "v3nano"
        voice_id = self.voice.removeprefix('local:')
        if self.voice.startswith('local:') and PERSONAL_VOICE_SOURCES.get(voice_id, voice_id) == 'voice-turbo':
            turbo_profile = PERSONAL_VOICE_DIR / "voice-turbo.npz"
            if not turbo_profile.is_file():
                raise FileNotFoundError(f"Không tìm thấy hồ sơ giọng VieNeu Turbo: {turbo_profile}")
            synthesis_version = [
                "v3turbo-narration-v4-flowing-clean-level", TURBO_NARRATION_SETTINGS,
                _file_sha256_cached(turbo_profile),
            ]
            if self.voice == "local:voice-turbo-bright":
                synthesis_version += [
                    "rubberband-light-pitch-constant-gain-v3", TURBO_BRIGHT_PITCH,
                    TURBO_BRIGHT_CLARITY_FILTER,
                ]
            if voice_id in REVIEW_VOICE_SETTINGS:
                synthesis_version += ['review-delivery-v1', REVIEW_VOICE_SETTINGS[voice_id]]
        elif self.voice.startswith('local:') and voice_id in PERSONAL_VOICES:
            nano_profile = personal_voice_path(voice_id)
            if not nano_profile.is_file():
                raise FileNotFoundError(f"Không tìm thấy hồ sơ giọng VieNeu Nano: {nano_profile}")
            synthesis_version = ["v3nano", _file_sha256_cached(nano_profile)]
        key = hashlib.sha256(json.dumps(["strict-v2", self.voice, text, "+0%", SAMPLE_RATE, synthesis_version], ensure_ascii=False).encode()).hexdigest()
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
                keep_voice=self.keep_voice, progress_callback=self.progress_callback,
                service_failure_limit=4,
            ))
            samples = np.frombuffer(decode_audio_pcm(pending), dtype=np.int16) if ok else np.array([], dtype=np.int16)
            if not len(samples) or not np.any(np.abs(samples.astype(np.int32)) > 250):
                raise RuntimeError(f"Không tạo được audio hợp lệ bằng {self.voice}.")
            pending.replace(cached)
            # Short polite pause after a fresh remote generation to prevent tripping Edge TTS rate limits
            if not self.voice.startswith(("local:", "piper:")):
                import time
                time.sleep(0.35)
        finally:
            pending.unlink(missing_ok=True)
        return cached

    def _tempo_clip(self, raw, speed):
        speed = round(float(speed), 3)
        if abs(speed - 1) <= .001:
            return raw
        check_cancelled()
        key = hashlib.sha256(f"{_file_sha256_cached(Path(raw))}:{speed}:tempo-v1".encode()).hexdigest()
        final = self.cache_dir / f'{key}.wav'
        if valid_audio_clip(final):
            return final
        pending = final.with_name(f'{key}.{uuid.uuid4().hex}.wav')
        try:
            result = subprocess.run(['ffmpeg', '-y', '-i', str(raw), '-af', build_atempo_filter(speed), str(pending)], capture_output=True)
            if result.returncode:
                err_tail = (result.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
                detail = f" ({err_tail[-1]})" if err_tail else ""
                raise RuntimeError(f'Không chỉnh được tốc độ giọng.{detail}')
            if not valid_audio_clip(pending):
                raise RuntimeError('Audio sau khi chỉnh tốc độ không hợp lệ.')
            pending.replace(final)
        finally:
            pending.unlink(missing_ok=True)
        return final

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
        source_count = len(cues)
        source_cues = {cue.get("id", i + 1): cue for i, cue in enumerate(cues)}
        voice_id = self.voice.removeprefix('local:')
        if self.voice.startswith('local:') and PERSONAL_VOICE_SOURCES.get(voice_id, voice_id) == 'voice-turbo':
            cues = group_narration_cues(cues, speed)
        report = {"voice": self.voice, "speed": speed, "auto_fit": self.auto_fit,
                  "max_speed": self.max_speed, "segments": [], "ready": False}
        prepared = []
        started = __import__('time').monotonic()
        original_callback = self.progress_callback
        checked_count = 0
        for i, cue in enumerate(cues):
            check_cancelled()
            label = f"câu {i + 1}/{len(cues)}"
            elapsed = __import__('time').monotonic() - started
            eta = f" · còn khoảng {elapsed / i * (len(cues) - i):.0f}s (ước tính)" if i else ""
            if original_callback:
                original_callback(f"Đang tạo giọng {label}{eta}")
            self.progress_callback = (lambda msg, label=label: original_callback(f"{label}: {msg}")) if original_callback else None
            cue_speed = round(float(cue.get('speech_speed', speed)), 3)
            if not .5 <= cue_speed <= 2:
                raise ValueError('Tốc độ câu ngoài giới hạn.')
            row = {"id": cue.get('id', i + 1), "text": extract_spoken_text_from_segment(cue),
                   "start": float(cue['start']), "end": float(cue['end']), "speed": cue_speed, "issues": []}
            next_start = float(cues[i + 1]['start']) if i + 1 < len(cues) else total_duration
            slot_end = min(total_duration, next_start) if self.auto_fit else min(row['end'], next_start)
            available = max(0, slot_end - row['start'])
            row.update(requested_speed=cue_speed, available_duration=available, auto_fitted=False)
            row['cue_ids'] = cue.get('cue_ids', [row['id']])
            try:
                if not row['text']:
                    raise ValueError("Câu không có lời đọc.")
                raw = self._cached_clip(row['text'], 'wav' if self.voice.startswith(('local:', 'piper:')) else 'mp3')
                final = self._tempo_clip(raw, cue_speed)
                pcm = trim_silence_pcm(decode_audio_pcm(final))
                duration = len(pcm) / 2 / SAMPLE_RATE
                if self.auto_fit and available > .06:
                    for _ in range(4):
                        if duration <= available + 1 / SAMPLE_RATE or cue_speed >= self.max_speed:
                            break
                        check_cancelled()
                        cue_speed = min(self.max_speed, math.ceil(cue_speed * duration / (available - .04) * 1000) / 1000)
                        final = self._tempo_clip(raw, cue_speed)
                        pcm = trim_silence_pcm(decode_audio_pcm(final))
                        duration = len(pcm) / 2 / SAMPLE_RATE
                    row.update(speed=cue_speed, auto_fitted=cue_speed > row['requested_speed'] + .001)
                # A long combined synthesis can contain excessive pauses or
                # repetitions. Retry its original sentences before asking the
                # user to edit or forcing a much faster reading.
                if self.auto_fit and duration > available + 1 / SAMPLE_RATE and len(row['cue_ids']) > 1:
                    children = [source_cues[number] for number in row['cue_ids']]
                    cues[i + 1:i + 1] = children
                    if original_callback:
                        original_callback(f"Đang tách lại nhóm câu {row['id']} để khớp lời đọc...")
                    continue
                samples = np.frombuffer(pcm, dtype=np.int16)
                if not len(samples) or not np.any(np.abs(samples.astype(np.int32)) > 250):
                    raise ValueError("Audio rỗng hoặc im lặng.")
                duration = len(samples) / SAMPLE_RATE
                row.update(audio=str(final), duration=duration, spoken_end=row['start'] + duration,
                           overflow_seconds=max(0, duration - (row['end'] - row['start'])),
                           truncated_at_video_end=_sec_to_samples(row['start']) + len(samples) > _sec_to_samples(total_duration))
                row['suggested_speed'] = math.ceil(cue_speed * duration / max(.01, available - .04) * 100) / 100
                if not self.auto_fit and row['overflow_seconds'] > .02:
                    row['issues'].append('Lời đọc dài hơn thời gian phụ đề')
                elif _sec_to_samples(row['start']) + len(samples) > _sec_to_samples(slot_end):
                    row['issues'].append('Lời đọc lấn sang câu tiếp theo')
                if row['truncated_at_video_end']:
                    row['issues'].append('Lời đọc vượt cuối video')
                prepared.append((row, samples))
            except InterruptedError:
                raise
            except VoiceServiceError as exc:
                row.update(status='error', issues=[str(exc)])
                report['segments'].append(row)
                report.update(failed_fast=True, service_error=str(exc), ready=False)
                exc.report, exc.report_path = report, report_path
                if report_path:
                    write_json(report_path, report)
                if on_checked:
                    on_checked(checked_count + len(row['cue_ids']), source_count)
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
                checked_count += len(row['cue_ids'])
                on_checked(checked_count, source_count)
        if self.auto_fit:
            schedule_small_overflows(report['segments'], total_duration)
        active_end = 0
        for row in report['segments']:
            start_sample = _sec_to_samples(row.get('audio_start', row['start']))
            if start_sample < active_end:
                row['issues'].append('Chồng tiếng với câu trước')
                if row.get('status') != 'error':
                    row['status'] = 'needs_edit'
            active_end = max(active_end, start_sample + round(row.get('duration', 0) * SAMPLE_RATE))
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
            raise VoiceTimingError(report, report_path)
        check_cancelled()
        timeline = np.zeros(_sec_to_samples(total_duration), dtype=np.int16)
        previous_end = 0
        for row, samples in prepared:
            start = _sec_to_samples(row.get('audio_start', row['start']))
            end = start + len(samples)
            if start < previous_end or end > len(timeline):
                raise RuntimeError('Audio chưa khớp timeline; hãy kiểm tra lại trước khi xuất.')
            timeline[start:end] = samples
            previous_end = end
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
