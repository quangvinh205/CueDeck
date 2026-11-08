"""Review helpers shared by the editor and rendering pipeline."""
import hashlib
import json
import re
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
