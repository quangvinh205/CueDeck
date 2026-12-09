import os
import sys
from pathlib import Path
from typing import List, Dict, Optional, Generator

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# Setup NVIDIA CUDA runtime DLL directories on Windows (cublas64_12.dll, cudnn64_9.dll)
def _setup_cuda_dlls():
    try:
        site_pkg = Path(sys.executable).parent.parent / "Lib" / "site-packages"
        nvidia_dir = site_pkg / "nvidia"
        if nvidia_dir.is_dir():
            for bin_dir in nvidia_dir.glob("*/bin"):
                if bin_dir.is_dir():
                    try:
                        os.add_dll_directory(str(bin_dir))
                    except Exception:
                        pass
                    current_path = os.environ.get("PATH", "")
                    if str(bin_dir) not in current_path:
                        os.environ["PATH"] = str(bin_dir) + os.pathsep + current_path
    except Exception as e:
        print(f"[Transcriber] Warning setting up CUDA DLLs: {e}")

_setup_cuda_dlls()

# Patch PyAV 19 compatibility for faster-whisper
try:
    import av
    _orig_av_open = av.open
    def _safe_av_open(*args, **kwargs):
        try:
            return _orig_av_open(*args, **kwargs)
        except TypeError as e:
            if "metadata_errors" in str(e):
                kwargs.pop("metadata_errors", None)
                return _orig_av_open(*args, **kwargs)
            raise
    av.open = _safe_av_open
except ImportError:
    pass

from faster_whisper import WhisperModel
import pysubs2
from tqdm import tqdm
from modules.job_state import check_cancelled

class Transcriber:
    def __init__(self, model_size: str = "small", device: str = "cuda", compute_type: str = "float16"):
        self.model_size = model_size
        self.device = device
        if self.device == "cpu" and compute_type == "float16":
            self.compute_type = "int8"
        else:
            self.compute_type = compute_type
        self.model = None
        self._init_model()

    def _init_model(self):
        print(f"[Transcriber] Loading faster-whisper model '{self.model_size}' on {self.device} ({self.compute_type})...")
        try:
            self.model = WhisperModel(
                self.model_size,
                device=self.device,
                compute_type=self.compute_type
            )
            print(f"[Transcriber] Model loaded successfully on {self.device}!")
        except Exception as e:
            if self.device == "cuda":
                print(f"[Transcriber] CUDA initialization failed ({e}). Falling back to CPU with int8...")
                self.device = "cpu"
                self.compute_type = "int8"
                self.model = WhisperModel(
                    self.model_size,
                    device=self.device,
                    compute_type=self.compute_type
                )
                print(f"[Transcriber] Model loaded on CPU successfully!")
            else:
                raise e

    def transcribe(
        self,
        audio_path: str | Path,
        language: Optional[str] = None,
        vad_filter: bool = True
    ) -> List[Dict]:
        """
        Transcribes audio with faster-whisper and Silero VAD.
        Returns a list of subtitle segments: [{'id': 1, 'start': 0.0, 'end': 2.5, 'text': '...'}]
        """
        audio_str = str(Path(audio_path).resolve())
        print(f"[Transcriber] Transcribing {Path(audio_str).name} (VAD: {vad_filter}, Lang: {language or 'auto'}, Device: {self.device})...")

        # Handle runtime CUDA errors gracefully
        try:
            segments, info = self.model.transcribe(
                audio_str,
                language=language,
                task="transcribe",
                beam_size=5,
                vad_filter=vad_filter,
                vad_parameters=dict(min_silence_duration_ms=500)
            )
            # Fetch first segment to verify CUDA pipeline doesn't raise DLL/OOM errors
            seg_list = []
            for seg in segments:
                check_cancelled()
                seg_list.append(seg)
                print(f"[Transcriber] Đã nhận diện đến {seg.end:.1f}/{info.duration:.1f} giây ({len(seg_list)} câu)", flush=True)
        except InterruptedError:
            raise
        except Exception as e:
            if self.device == "cuda":
                print(f"[Transcriber] CUDA runtime execution error ({e}). Falling back to CPU...")
                self.device = "cpu"
                self.compute_type = "int8"
                self.model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
                segments, info = self.model.transcribe(
                    audio_str,
                    language=language,
                    task="transcribe",
                    beam_size=5,
                    vad_filter=vad_filter,
                    vad_parameters=dict(min_silence_duration_ms=500)
                )
                seg_list = []
                for seg in segments:
                    check_cancelled()
                    seg_list.append(seg)
                    print(f"[Transcriber CPU] Đã nhận diện đến {seg.end:.1f}/{info.duration:.1f} giây ({len(seg_list)} câu)", flush=True)
            else:
                raise e

        detected_lang = info.language
        self.detected_language = detected_lang
        lang_prob = info.language_probability
        duration = info.duration
        print(f"[Transcriber] Detected language: '{detected_lang}' (Confidence: {lang_prob:.2f}), Audio duration: {duration:.1f}s")

        results = []
        for segment in seg_list:
            text = segment.text.strip()
            if text:
                results.append({
                    "id": len(results) + 1,
                    "start": segment.start,
                    "end": segment.end,
                    "text": text
                })

        print(f"[Transcriber] Extracted {len(results)} subtitle segments.")
        return results, detected_lang

    @staticmethod
    def save_to_srt(segments: List[Dict], output_srt: str | Path) -> Path:
        """Saves segments to standard SRT file using pysubs2."""
        subs = pysubs2.SSAFile()
        for seg in segments:
            start_ms = round(seg["start"] * 1000)
            end_ms = round(seg["end"] * 1000)
            subs.append(pysubs2.SSAEvent(start=start_ms, end=end_ms, text=seg["text"]))

        output_path = Path(output_srt).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        subs.save(str(output_path), encoding="utf-8")
        print(f"[Transcriber] Saved SRT file to: {output_path}")
        return output_path
