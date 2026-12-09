"""Review helpers shared by the editor and rendering pipeline."""
import hashlib
import json
import re
import math
from pathlib import Path
import pysubs2
from modules.job_state import read_json, write_json


def parse_script(content):
    subs = pysubs2.SSAFile.from_string(content, format_='srt')
    if not subs:
        raise ValueError('Kịch bản SRT trống hoặc không hợp lệ.')
    return [{'id': i + 1, 'start': e.start / 1000, 'end': e.end / 1000,
             'text': e.text.replace('\\N', '\n')} for i, e in enumerate(subs)]


def cue_key(cue):
    return hashlib.sha256(json.dumps([cue['text'], cue['start'], cue['end']], ensure_ascii=False).encode()).hexdigest()


def bind_review_cue(content, number, original_srt):
    if not isinstance(number, (int, float)) or not math.isfinite(number) or int(number) != number:
        raise ValueError('Số câu phải là số nguyên.')
    cues = parse_script(content)
    index = int(number) - 1
    if not 0 <= index < len(cues):
        raise ValueError('Số câu ngoài kịch bản.')
    return {'number': int(number), 'project': original_srt or '', 'source_key': cue_key(cues[index])}


def require_review_cue(content, number, original_srt, binding):
    if not binding or binding != bind_review_cue(content, number, original_srt):
        raise ValueError('Câu hoặc kịch bản đã thay đổi. Hãy bấm Mở câu lại trước khi tiếp tục.')


def split_review_text(text, number, project=None, *, monolingual=False):
    """Preserve the exact bilingual source prefix, including line breaks."""
    path = Path(project) / 'project.json' if project else None
    state = read_json(path) if path and path.exists() else {}
    if not state.get('bilingual'):
        if not monolingual and 'bilingual' not in state and len(text.replace('\\N', '\n').strip().splitlines()) > 1:
            raise ValueError('Chưa có thông tin phân biệt tiếng gốc và bản dịch. Hãy mở dự án gốc; '
                             'nếu câu chỉ có tiếng Việt, bật tùy chọn SRT chỉ có tiếng Việt hoặc gộp thành một dòng.')
        return '', text
    sources = {s.get('id', i + 1): s['text'] for i, s in enumerate(state.get('segments', []))}
    return _split_known_source(text, sources)


def _split_known_source(text, sources):
    if not sources:
        raise ValueError('Không tìm được tiếng gốc của câu song ngữ. Hãy mở lại dự án.')
    separator = r'(?:\s|\\N)+'
    wrap = r'(?:[ \t]*(?:\r?\n|\\N)[ \t]*)*'
    boundary = r'[ \t]*(?:\r?\n|\\N)(?:\s|\\N)*'
    matches = {}
    compact_text = ''.join(text.replace('\\N', ' ').split())
    # The editable SRT can be reordered or have rows removed. Match source text,
    # not its old position in project.json; never infer language from accents.
    for source in sources.values():
        words = source.replace('\\N', ' ').split()
        if not words or not compact_text.startswith(''.join(words)):
            continue
        pattern = r'^\s*' + separator.join(wrap.join(re.escape(c) for c in word) for word in words) + boundary
        match = re.match(pattern, text)
        if match and text[match.end():].strip():
            matches[match.end()] = (text[:match.end()], text[match.end():])
    if not matches:
        raise ValueError('Câu song ngữ thiếu hoặc đã đổi tiếng gốc/bản dịch. Hãy khôi phục câu trước khi tiếp tục.')
    # A wrapped source such as "Hello\nworld" also matches a separate "Hello"
    # segment. Preserve the complete, most specific known source prefix.
    return matches[max(matches)]


def apply_cue_settings(cues, project):
    path = Path(project) / 'cue_settings.json'
    settings = read_json(path) if path.exists() else {}
    for cue in cues:
        if cue_key(cue) in settings:
            cue['speech_speed'] = settings[cue_key(cue)]
    return cues


def hydrate_spoken_script(cues, project):
    """Remove only a known bilingual source prefix, never guess by accents."""
    path = Path(project) / 'project.json'
    state = read_json(path) if path.exists() else {}
    if not state.get('bilingual'):
        return cues
    sources = {s.get('id', i + 1): s['text'] for i, s in enumerate(state.get('segments', []))}
    for cue in cues:
        try:
            _, spoken = _split_known_source(cue['text'], sources)
            cue['vietsub_text'] = re.sub(r'\s+', ' ', spoken.replace('\\N', ' ')).strip()
            continue
        except ValueError:
            if '\n' in cue['text'] or '\\N' in cue['text']:
                continue
        source = re.sub(r'\s+', ' ', sources.get(cue['id'], '').replace('\\N', ' ')).strip()
        full = re.sub(r'\s+', ' ', cue['text'].replace('\\N', ' ')).strip()
        if source and full.startswith(source + ' '):
            cue['vietsub_text'] = full[len(source):].strip()
    return cues


def save_cue_speed(cue, speed, project):
    path = Path(project) / 'cue_settings.json'
    settings = read_json(path) if path.exists() else {}
    settings[cue_key(cue)] = float(speed)
    write_json(path, settings)


def serialize_script(cues):
    subs = pysubs2.SSAFile()
    for cue in cues:
        subs.append(pysubs2.SSAEvent(start=round(cue['start'] * 1000), end=round(cue['end'] * 1000), text=cue['text']))
    return subs.to_string('srt')
