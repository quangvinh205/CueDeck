import sys
import os
import re
import gc
import shutil
import argparse
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from config import (
    TEMP_DIR,
    OUTPUT_DIR,
    DEFAULT_WHISPER_MODEL,
    DEFAULT_DEVICE,
    DEFAULT_COMPUTE_TYPE,
    GEMINI_API_KEY
)
from modules.audio_extractor import extract_audio, get_media_duration
from modules.transcriber import Transcriber
from modules.sub_formatter import build_ass_file
from modules.translator import SubtitleTranslator
from modules.video_burner import burn_subtitles
from modules.voice_generator import VoiceGenerator, merge_voiceover_into_video, adjust_original_audio_volume
from modules.context_translation import custom_ai_generator
from modules.job_state import check_cancelled, write_json, read_json
from modules.media_quality import validate_video
from modules.script_review import apply_cue_settings, parse_script, hydrate_spoken_script
from modules.cue_splitter import split_long_cues


VIETNAM_TIMEZONE = timezone(timedelta(hours=7))


def vietnam_now():
    return datetime.now(VIETNAM_TIMEZONE)


def create_output_job_dir(base_name, created_at=None):
    """Keep every render together under output/YYYY-MM-DD/job-name/."""
    created_at = created_at or vietnam_now()
    job_dir = OUTPUT_DIR / created_at.strftime("%Y-%m-%d") / base_name
    job_dir.mkdir(parents=True, exist_ok=True)
    return job_dir


def finalize_rendered_video(video_path, job_dir=None):
    """Name the finished MP4 by completion time in Vietnam (UTC+7)."""
    video_path = Path(video_path)
    finished_at = vietnam_now()
    filename = f"video_{finished_at:%Y-%m-%d_%H-%M-%S-%f}_{uuid.uuid4().hex[:6]}.mp4"
    job_dir = Path(job_dir) if job_dir else create_output_job_dir(video_path.stem, finished_at)
    job_dir.mkdir(parents=True, exist_ok=True)
    destination = job_dir / filename
    shutil.move(str(video_path), str(destination))
    validation = video_path.with_suffix('.validation.json')
    if validation.exists():
        shutil.move(str(validation), str(destination.with_suffix('.validation.json')))
    return destination


def run_vietsub_pipeline(
    video_path: str | Path,
    gemini_api_key: Optional[str] = None,
    whisper_model: str = DEFAULT_WHISPER_MODEL,
    device: str = DEFAULT_DEVICE,
    compute_type: str = DEFAULT_COMPUTE_TYPE,
    source_lang: Optional[str] = None,
    bilingual: bool = False,
    translation_mode: str = "quality",
    burn_mode: str = "hardsub", # 'hardsub', 'softsub', or 'none'
    enable_voiceover: bool = False,
    voice_name: str = "vi-VN-HoaiMyNeural",
    google_tts_api_key: Optional[str] = None,
    original_volume: Optional[float] = None,
    voice_volume: float = 1.30,
    speech_speed: float = 1.0,
    mask_config: Optional[Dict] = None,
    sub_color: str = "white",
    sub_font_size: int = 48,
    sub_box_width_pct: float = 100.0,
    sub_box_padding_px: float = 2.5,
    sub_pos_x: float = 50.0,
    sub_pos_y: float = 82.0,
    use_gpu: bool = True,
    progress_callback = None,
    ai_base_url: str = "",
    ai_api_key: str = "",
    ai_model: str = "",
    tiktok_wording: bool = False,
    prepare_only: bool = False,
    project_dir: Optional[str | Path] = None,
    keep_voice: bool = True,
    auto_fit_voice: bool = True,
    max_voice_speed: float = 2.0,
) -> Dict[str, str]:
    """
    Executes the end-to-end Vietsub pipeline for any video (especially long ones).
    Can run 100% FREE without any Gemini API key using open-source GitHub libraries!
    """
    def report_progress(pct, message):
        check_cancelled()
        print(f"[Pipeline {pct:.0%}] {message}", flush=True)
        if progress_callback:
            progress_callback(pct, message)

    video_path = Path(video_path).resolve()
    if not video_path.exists():
        raise FileNotFoundError(f"Không tìm thấy file video: {video_path}")
    if translation_mode == "custom_ai":
        custom_ai_generator(ai_base_url, ai_api_key, ai_model)
    if tiktok_wording and (translation_mode == "google" or
                           (translation_mode == "contextual" and not (gemini_api_key or GEMINI_API_KEY))):
        raise ValueError("Diễn đạt phù hợp TikTok cần chế độ dịch AI; hãy đổi chế độ hoặc tắt tùy chọn TikTok.")
    if original_volume is None:
        original_volume = 0.0 if enable_voiceover else 1.0

    # 1. Calculate duration and create unique session folder
    total_duration = get_media_duration(video_path)
    # Timestamp plus random suffix prevents same-millisecond renders from
    # reusing output and temporary filenames.
    started_at = vietnam_now()
    timestamp_id = f"{started_at:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}"

    clean_base = re.sub(r'[^a-zA-Z0-9_\-]+', '_', video_path.stem).strip('_')
    prefix = clean_base[:25] if clean_base else "video"
    base_name = f"{prefix}_{timestamp_id}"
    job_dir = Path(project_dir).resolve() if project_dir else create_output_job_dir(base_name, started_at)
    job_dir.mkdir(parents=True, exist_ok=True)
    state_path = job_dir / 'project.json'
    state = read_json(state_path) if state_path.exists() else {}
    if state and state.get('source') and os.path.normcase(str(Path(state['source']).resolve())) != os.path.normcase(str(video_path)):
        raise ValueError('Video không khớp dự án đã lưu.')
    state.update(source=str(video_path), base_name=state.get('base_name', base_name), stage='preparing')
    base_name = state['base_name']
    write_json(state_path, state)

    # Isolated workspace for this specific run
    session_dir = TEMP_DIR / base_name
    session_dir.mkdir(parents=True, exist_ok=True)

    if 'segments' not in state:
        report_progress(0.05, "Đang trích xuất âm thanh từ video...")
        audio_wav = extract_audio(video_path, session_dir / "audio_16k.wav")
        report_progress(0.20, f"Đang nhận diện giọng nói bằng Faster-Whisper ({whisper_model})...")
        transcriber = Transcriber(model_size=whisper_model, device=device, compute_type=compute_type)
        try:
            segments, detected_lang = transcriber.transcribe(audio_wav, language=source_lang, vad_filter=True)
        finally:
            # Release Whisper VRAM/RAM before translation and NVENC video encoding.
            del transcriber
            gc.collect()
        if not segments:
            raise ValueError("Không tìm thấy tiếng nói trong video.")
        state.update(segments=segments, language=source_lang or detected_lang, stage='transcribed')
        write_json(state_path, state)
    segments = state['segments']
    effective_source = state['language']

    # Save original transcript
    original_srt = job_dir / f"{base_name}_original.srt"
    Transcriber.save_to_srt(segments, original_srt)

    # 3. Translation
    apiKey = gemini_api_key or GEMINI_API_KEY
    mode_str = f"AI: {ai_model}" if translation_mode == "custom_ai" else translation_mode
    if 'translated_segments' not in state:
        def translation_progress(done, total):
            if done < total:
                message = f"Đã dịch {done}/{total} câu · đang chờ kết quả ({mode_str})"
            else:
                message = f"Đã nhận bản dịch {done}/{total} câu · đang kiểm tra nội dung"
            report_progress(0.45 + 0.18 * done / max(1, total), message)

        translation_progress(0, len(segments))
        translator = SubtitleTranslator(api_key=apiKey, ai_base_url=ai_base_url, ai_api_key=ai_api_key, ai_model=ai_model)
        translated_segments = translator.translate_subtitles(
            segments,
            batch_size=25,
            bilingual=bilingual,
            source_lang=effective_source,
            translation_mode=translation_mode,
            tiktok_wording=tiktok_wording,
            on_progress=translation_progress,
        )
        translated_segments = split_long_cues(translated_segments, bilingual=bilingual)
        state.update(translated_segments=translated_segments, bilingual=bilingual, stage='review')
        write_json(state_path, state)
    translated_segments = state['translated_segments']
    if state.get('edited_srt') and Path(state['edited_srt']).exists():
        translated_segments = parse_script(Path(state['edited_srt']).read_text(encoding='utf-8'))
        translated_segments = hydrate_spoken_script(apply_cue_settings(translated_segments, job_dir), job_dir)

    # Save translated files
    report_progress(0.64, "Đang lưu kịch bản để duyệt")
    vietsub_srt = job_dir / f"{base_name}_vietsub.srt"
    Transcriber.save_to_srt(translated_segments, vietsub_srt)

    vietsub_ass = job_dir / f"{base_name}_vietsub.ass"
    build_ass_file(
        translated_segments,
        vietsub_ass,
        text_color=sub_color,
        font_size=sub_font_size,
        pos_x_pct=sub_pos_x,
        pos_y_pct=sub_pos_y,
        box_width_pct=sub_box_width_pct,
        box_padding_px=sub_box_padding_px
    )

    if prepare_only:
        report_progress(1.0, "Đã lưu kịch bản")
        return {"original_video": str(video_path), "original_srt": str(original_srt),
                "vietsub_srt": str(vietsub_srt), "vietsub_ass": str(vietsub_ass),
                "voiceover_audio": "", "output_video": "", "project_dir": str(job_dir), "stage": "review"}

    # 4. Voiceover / Thuyết minh lồng tiếng (100% Free via edge-tts)
    voiceover_audio = None
    if enable_voiceover:
        report_progress(0.65, f"Đang tạo giọng đọc thuyết minh ({voice_name})...")
        vg = VoiceGenerator(voice=voice_name, temp_dir=session_dir, google_tts_api_key=google_tts_api_key,
                            keep_voice=keep_voice, progress_callback=lambda msg: report_progress(.65, msg),
                            auto_fit=auto_fit_voice, max_speed=max_voice_speed)
        voiceover_audio = job_dir / f"{base_name}_voiceover.mp3"
        vg.create_synced_dubbing(translated_segments, total_duration, voiceover_audio, speech_speed=speech_speed)

    # 5. Video Burning & Merging
    output_video = None
    current_video_source = video_path

    # If voiceover was created, merge audio first
    if enable_voiceover and voiceover_audio and voiceover_audio.exists():
        report_progress(0.80, "Đang hòa trộn giọng thuyết minh vào video (Audio Ducking)...")
        dubbed_temp = session_dir / f"{base_name}_dubbed.mp4"
        merge_voiceover_into_video(
            video_path, voiceover_audio, dubbed_temp,
            original_volume=original_volume, voice_volume=voice_volume, use_gpu=use_gpu
        )
        current_video_source = dubbed_temp
    elif abs(original_volume - 1.0) > 0.001:
        adjusted_temp = session_dir / f"{base_name}_audio_adjusted.mp4"
        adjust_original_audio_volume(video_path, adjusted_temp, original_volume=original_volume)
        current_video_source = adjusted_temp

    if burn_mode != "none":
        report_progress(0.90, f"Đang xuất video phụ đề ({burn_mode})...")
        sub_to_burn = vietsub_ass if burn_mode == "hardsub" else vietsub_srt
        output_video = burn_subtitles(
            current_video_source,
            sub_to_burn,
            output_video=job_dir / f"{base_name}_final.mp4",
            mode=burn_mode,
            use_gpu=use_gpu,
            mask_config=mask_config
        )
    elif enable_voiceover and voiceover_audio:
        final_dubbed = job_dir / f"{base_name}_dubbed.mp4"
        shutil.copy2(current_video_source, final_dubbed)
        output_video = final_dubbed

    if output_video:
        report_progress(.98, "Đang kiểm tra khả năng giải mã, thời lượng và âm thanh...")
        validate_video(output_video, total_duration, require_audio=enable_voiceover)
        output_video = finalize_rendered_video(output_video, job_dir)

    state.update(stage="complete", latest=str(output_video) if output_video else "")
    write_json(state_path, state)
    report_progress(1.0, "Hoàn tất xử lý video!")

    return {
        "original_video": str(video_path),
        "original_srt": str(original_srt),
        "vietsub_srt": str(vietsub_srt),
        "vietsub_ass": str(vietsub_ass),
        "voiceover_audio": str(voiceover_audio) if voiceover_audio else "",
        "output_video": str(output_video) if output_video else "",
        "dubbed_video": str(current_video_source)
    }

def re_render_edited_video(
    source_video: str | Path,
    edited_srt_content: str,
    output_prefix: str = "video",
    original_srt: Optional[str | Path] = None,
    mask_config: Optional[Dict] = None,
    sub_color: str = "white",
    sub_font_size: int = 48,
    sub_box_width_pct: float = 100.0,
    sub_box_padding_px: float = 2.5,
    sub_pos_x: float = 50.0,
    sub_pos_y: float = 82.0,
    voiceover_audio: Optional[str | Path] = None,
    update_voiceover: bool = False,
    voice_name: str = "vi-VN-HoaiMyNeural",
    google_tts_api_key: Optional[str] = None,
    original_volume: Optional[float] = None,
    voice_volume: float = 1.30,
    speech_speed: float = 1.0,
    use_gpu: bool = True,
    keep_voice: bool = True,
    ducking: bool = True,
    progress_callback=None,
    preview_only: bool = False,
    burn_mode: str = "hardsub",
    enable_voiceover: Optional[bool] = None,
    auto_fit_voice: bool = True,
    max_voice_speed: float = 2.0,
) -> Dict[str, str]:
    """
    Instantly re-renders the video with user-edited subtitles and mask settings.
    Can also regenerate the voiceover track if the user modified the spoken script.
    """
    print("[Pipeline] Bắt đầu xuất lại video và cập nhật phụ đề...", flush=True)
    source_path = Path(source_video).resolve()
    if not source_path.exists():
        raise FileNotFoundError(f"Không tìm thấy video gốc: {source_path}")

    total_duration = get_media_duration(source_path)
    # Give every re-render its own output and temporary-file namespace.
    started_at = vietnam_now()
    timestamp_id = f"{started_at:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}"
    clean_prefix = re.sub(r'[^a-zA-Z0-9_\-]+', '_', output_prefix).strip('_')[:20] or "video"
    base_name = f"{clean_prefix}_edited_{timestamp_id}"
    job_dir = Path(original_srt).resolve().parent if original_srt else create_output_job_dir(base_name, started_at)
    job_dir.mkdir(parents=True, exist_ok=True)
    session_dir = TEMP_DIR / base_name
    session_dir.mkdir(parents=True, exist_ok=True)

    # 1. Save edited SRT
    new_srt = job_dir / f"{base_name}.srt"
    with open(new_srt, "w", encoding="utf-8") as f:
        f.write(edited_srt_content)

    # 2. Convert SRT to ASS for styling and exact positioning
    import pysubs2
    subs = pysubs2.load(str(new_srt), encoding="utf-8")
    # Preserve the user's SRT wording for TTS before adding ASS position tags
    # and display wrapping for the rendered video.
    # Normalize pysubs2 '\\N' line breaks to '\n' so cue_key() matches
    # parse_script() and per-cue speech_speed settings are preserved.
    voice_script_segments = [
        {
            "id": i + 1,
            "start": event.start / 1000.0,
            "end": event.end / 1000.0,
            "text": event.text.replace("\\N", "\n"),
        }
        for i, event in enumerate(subs.events)
    ]
    if not voice_script_segments:
        raise ValueError("Kịch bản trống hoặc SRT không hợp lệ.")
    voice_script_segments = hydrate_spoken_script(apply_cue_settings(voice_script_segments, job_dir), job_dir)
    state_path = job_dir / 'project.json'
    state = read_json(state_path) if state_path.exists() else {'source': str(source_path)}
    if state.get('source') and os.path.normcase(str(Path(state['source']).resolve())) != os.path.normcase(str(source_path)):
        raise ValueError('Video nguồn không khớp dự án.')
    state.update(stage='voice_validation', edited_srt=str(new_srt))
    write_json(state_path, state)
    new_ass = job_dir / f"{base_name}.ass"
    build_ass_file(
        voice_script_segments, new_ass,
        font_size=sub_font_size, text_color=sub_color,
        pos_x_pct=sub_pos_x, pos_y_pct=sub_pos_y,
        box_width_pct=sub_box_width_pct, box_padding_px=sub_box_padding_px,
    )

    # 3. Regenerate voiceover if requested or if script was edited
    if enable_voiceover is False:
        voiceover_audio = None
    voice_report_path = None
    if enable_voiceover is not False and (update_voiceover or voiceover_audio):
        print(f"[Pipeline] Đang tạo lại giọng đọc theo kịch bản SRT vừa chỉnh sửa...")
        vg = VoiceGenerator(voice=voice_name, temp_dir=session_dir, google_tts_api_key=google_tts_api_key,
                            keep_voice=keep_voice, progress_callback=progress_callback,
                            auto_fit=auto_fit_voice, max_speed=max_voice_speed)
        new_voice_file = job_dir / f"{base_name}_voiceover.mp3"
        vg.create_synced_dubbing(voice_script_segments, total_duration, new_voice_file, speech_speed=speech_speed)
        voiceover_audio = new_voice_file
        voice_report_path = new_voice_file.with_suffix('.timing.json')

    if original_volume is None:
        original_volume = 0.0 if voiceover_audio else 1.0

    # 4. Handle voiceover merging if present
    video_to_burn = source_path
    if voiceover_audio and Path(voiceover_audio).exists():
        dubbed_temp = session_dir / f"{base_name}_dubbed.mp4"
        merge_voiceover_into_video(
            source_path, Path(voiceover_audio), dubbed_temp,
            original_volume=original_volume, voice_volume=voice_volume, use_gpu=use_gpu, ducking=ducking
        )
        video_to_burn = dubbed_temp
    elif abs(original_volume - 1.0) > 0.001:
        dubbed_temp = session_dir / f"{base_name}_audio_adjusted.mp4"
        adjust_original_audio_volume(source_path, dubbed_temp, original_volume=original_volume)
        video_to_burn = dubbed_temp

    check_cancelled()
    if progress_callback:
        progress_callback("Đang mã hóa bản xem thử" if preview_only else "Đang mã hóa video")
    # 5. Burn mask + subtitle with GPU
    out_video = job_dir / f"{base_name}_final.mp4"
    if preview_only:
        from modules.video_burner import run_ffmpeg_with_logs
        sample = session_dir / 'preview_source.mp4'
        result = run_ffmpeg_with_logs(['ffmpeg', '-y', '-i', str(video_to_burn), '-t', '12',
                                      '-vf', 'scale=-2:480', '-c:v', 'libx264', '-preset', 'ultrafast',
                                      '-crf', '30', '-c:a', 'aac', str(sample)])
        if result.returncode:
            raise RuntimeError(result.stderr)
        video_to_burn = sample
    if burn_mode == "none":
        shutil.copy2(video_to_burn, out_video)
    else:
        burn_subtitles(
            video_to_burn,
            subtitle_file=new_ass if burn_mode == "hardsub" else new_srt,
            output_video=out_video,
            mode=burn_mode,
            use_gpu=use_gpu,
            mask_config=mask_config
        )

    check_cancelled()
    validate_video(out_video, min(12, total_duration) if preview_only else total_duration, require_audio=bool(voiceover_audio))
    out_video = finalize_rendered_video(out_video, job_dir)
    if not preview_only:
        state_path = job_dir / 'project.json'
        state = read_json(state_path) if state_path.exists() else {'source': str(source_path)}
        state.update(stage='complete', latest=str(out_video), edited_srt=str(new_srt), vietsub_ass=str(new_ass))
        write_json(state_path, state)
    print(f"[Pipeline] Hoàn tất xuất lại: {out_video}", flush=True)
    return {
        "output_video": str(out_video),
        "vietsub_srt": str(new_srt),
        "vietsub_ass": str(new_ass),
        "voiceover_audio": str(voiceover_audio) if voiceover_audio else "",
        "original_srt": str(original_srt) if original_srt else "",
        "voice_report": str(voice_report_path) if voice_report_path else ""
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Chương trình Vietsub & Lồng tiếng video tự động")
    parser.add_argument("--video", required=True, help="Đường dẫn file video đầu vào")
    parser.add_argument("--api-key", default=None, help="Google Gemini API Key (Không bắt buộc)")
    parser.add_argument("--model", default="small", help="Model Faster-Whisper")
    parser.add_argument("--bilingual", action="store_true", help="Xuất sub song ngữ")
    parser.add_argument("--translation-mode", default="quality", choices=["contextual", "google", "quality", "ollama", "custom_ai"], help="Bộ dịch; custom_ai dùng model và API tùy chọn")
    parser.add_argument("--ai-base-url", default="http://localhost:11434/v1", help="Chat Completions API base URL")
    parser.add_argument("--ai-model", default="", help="Tên model AI dịch")
    parser.add_argument("--tiktok-wording", action="store_true", help="Dùng lời thoại trung tính phù hợp TikTok, giữ cảnh báo và thông tin gốc")
    parser.add_argument("--mode", default="hardsub", choices=["hardsub", "softsub", "none"], help="Kiểu ghép sub")
    parser.add_argument("--voice", default=None, help="Bật lồng tiếng: vi-VN-HoaiMyNeural hoặc vi-VN-NamMinhNeural")

    args = parser.parse_args()
    results = run_vietsub_pipeline(
        video_path=args.video,
        gemini_api_key=args.api_key,
        whisper_model=args.model,
        bilingual=args.bilingual,
        translation_mode=args.translation_mode,
        tiktok_wording=args.tiktok_wording,
        ai_base_url=args.ai_base_url,
        ai_model=args.ai_model,
        ai_api_key=os.getenv("TRANSLATION_AI_API_KEY", ""),
        burn_mode=args.mode,
        enable_voiceover=bool(args.voice),
        voice_name=args.voice or "vi-VN-HoaiMyNeural"
    )
    print("\nKết quả hoàn thành:")
    for k, v in results.items():
        print(f"- {k}: {v}")
