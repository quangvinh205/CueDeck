"""Split Vietnamese narration into short cues without rewriting the script."""
import re
import math

from modules.sub_formatter import format_line_breaks

MAX_CUE_WORDS = 18
MAX_CUE_CHARS = 100

# Vietnamese words span multiple space-separated syllables. Avoid separating
# common noun phrases and grammatical particles from their following phrase.
_BOUND_PAIRS = {('căn', 'phòng'), ('một', 'cách'), ('bóng', 'tối'),
                ('không', 'còn'), ('có', 'thể'), ('bắt', 'đầu'),
                ('tiếp', 'tục'), ('nguyên', 'liệu'), ('gia', 'vị')}
_LINKING_WORDS = {'trong', 'ngoài', 'trên', 'dưới', 'bằng', 'với', 'của',
                  'từ', 'đến', 'một', 'những', 'các', 'không', 'chưa', 'rất',
                  'đang', 'sẽ', 'vẫn', 'vừa', 'được', 'bị'}


def _boundary_penalty(words, index):
    left = words[index - 1].lower().strip('"“”‘’()')
    right = words[index].lower().strip('"“”‘’()')
    if re.search(r'[,;:.!?…]$', left):
        return 0
    return (30 if (left, right) in _BOUND_PAIRS else 0) + (15 if left in _LINKING_WORDS else 0)


def split_spoken_text(text):
    words = str(text).replace('\\N', ' ').split()
    parts = []
    while words:
        if len(words) <= MAX_CUE_WORDS and len(' '.join(words)) <= MAX_CUE_CHARS:
            parts.append(' '.join(words))
            break
        limit = 1
        while (limit < len(words) and limit < MAX_CUE_WORDS
               and len(' '.join(words[:limit + 1])) <= MAX_CUE_CHARS):
            limit += 1
        # Prefer sentence endings, then breaths, without breaking numbers/URLs.
        candidates = [i for i in range(4, limit + 1) if len(words) - i >= 5
                      if re.search(r'[.!?…。！？][\"”’)]*$', words[i - 1])]
        if not candidates:
            candidates = [i for i in range(6, limit + 1) if len(words) - i >= 5
                          if re.search(r'[,;:][\"”’)]*$', words[i - 1])]
        # Balance forced cuts so a 19-word sentence doesn't become 18 + 1.
        cut = candidates[-1] if candidates else math.ceil(len(words) / math.ceil(len(words) / limit))
        if not candidates:
            # Evaluate nearby cuts, rather than selecting a conjunction that
            # happens to be the second half of "không còn".
            boundaries = [i for i in range(max(1, cut - 4), min(limit, cut + 4) + 1)
                          if len(words) - i >= min(5, len(words) - limit)
                          and len(' '.join(words[:i])) <= MAX_CUE_CHARS]
            if boundaries:
                def cost(i):
                    clause = words[i].lower() in {'và', 'nhưng', 'để', 'vì', 'khi', 'rồi', 'nên', 'còn'}
                    return _boundary_penalty(words, i) + abs(i - cut) - (2 if clause else 0)
                cut = min(boundaries, key=cost)
        parts.append(' '.join(words[:cut]))
        words = words[cut:]
    return parts


def split_long_cues(cues, *, bilingual=False):
    """Retain source prefixes and distribute the original slot by spoken words.

    Timing is an estimate, not word alignment. Never extend the original slot.
    The caller must supply vietsub_text for bilingual cues.
    """
    result = []
    for cue in cues:
        spoken = cue.get('vietsub_text', cue['text'])
        parts = split_spoken_text(spoken)
        if len(parts) <= 1:
            result.append(dict(cue))
            continue
        start, end = round(cue['start'] * 1000), round(cue['end'] * 1000)
        if end - start < len(parts):
            # SRT cannot represent more positive slots than milliseconds.
            result.append(dict(cue))
            continue
        if bilingual and not cue.get('original_text'):
            raise ValueError('Thiếu tiếng gốc để chia câu song ngữ.')
        total = sum(len(part.split()) for part in parts)
        used, cursor = 0, start
        for index, part in enumerate(parts):
            used += len(part.split())
            boundary = min(end - (len(parts) - index - 1),
                           max(cursor + 1, start + round((end - start) * used / total)))
            formatted = format_line_breaks(part)
            text = (format_line_breaks(cue['original_text']) + '\n' + formatted
                    if bilingual else formatted)
            result.append(dict(cue, start=cursor / 1000, end=boundary / 1000,
                               text=text, vietsub_text=formatted))
            cursor = boundary
    for number, cue in enumerate(result, 1):
        cue['id'] = number
    return result
