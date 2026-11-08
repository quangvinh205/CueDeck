"""Final decode/stream checks before promoting a render to latest."""
import json
import subprocess
from modules.video_burner import run_ffmpeg_with_logs
from modules.job_state import write_json


def validate_video(path, expected_duration, require_audio=False):
    probe = subprocess.run(['ffprobe', '-v', 'error', '-show_format', '-show_streams',
                            '-of', 'json', str(path)], capture_output=True, text=True, check=True)
    metadata = json.loads(probe.stdout)
    streams = metadata.get('streams', [])
    duration = float(metadata.get('format', {}).get('duration', 0))
    issues = []
    if not any(s['codec_type'] == 'video' for s in streams):
        issues.append('Thiếu luồng video')
    if require_audio and not any(s['codec_type'] == 'audio' for s in streams):
        issues.append('Thiếu luồng âm thanh')
    for stream in streams:
        if stream['codec_type'] == 'video' or (require_audio and stream['codec_type'] == 'audio'):
            stream_duration = stream.get('duration')
            if stream_duration is not None and float(stream_duration) < expected_duration - .25:
                issues.append(f"Luồng {stream['codec_type']} kết thúc sớm")
    if abs(duration - expected_duration) > max(.25, expected_duration * .005):
        issues.append('Thời lượng đầu ra khác video gốc')
    result = run_ffmpeg_with_logs(['ffmpeg', '-v', 'error', '-xerror', '-i', str(path),
                                   '-map', '0:v:0', '-map', '0:a?', '-f', 'null', '-'])
    if result.returncode:
        issues.append('Không giải mã được toàn bộ video/âm thanh')
    report = {'duration': duration, 'issues': issues, 'valid': not issues}
    write_json(path.with_suffix('.validation.json'), report)
    if issues:
        raise RuntimeError('Kiểm tra sau render: ' + '; '.join(issues))
    return report
