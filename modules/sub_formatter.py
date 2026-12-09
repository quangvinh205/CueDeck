import re
import os
import unicodedata
from functools import lru_cache
from PIL import ImageFont
from pathlib import Path
from typing import List, Dict, Optional
import pysubs2

def format_line_breaks(text: str, max_chars: int = 42) -> str:
    """
    Wraps long subtitle lines into at most 2 lines at natural word boundaries.
    """
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return text

    words = text.split(" ")
    if len(words) < 2:
        return text
    mid_point = len(text) // 2
    best_split = -1
    best_diff = float("inf")
    current_len = 0

    for i, word in enumerate(words[:-1]):
        current_len += len(word) + 1
        diff = abs(current_len - mid_point)
        if diff < best_diff:
            best_diff = diff
            best_split = i

    line1 = " ".join(words[:best_split + 1])
    line2 = " ".join(words[best_split + 1:])
    return f"{line1}\n{line2}"

def wrap_subtitle_text(text: str, max_chars: int = 42) -> str:
    """Wrap subtitle text to a target width while preserving manual line breaks."""
    max_chars = max(1, int(max_chars))
    wrapped_lines = []

    for source_line in str(text).replace("\\N", "\n").splitlines() or [""]:
        words = source_line.split()
        if not words:
            wrapped_lines.append("")
            continue

        line = ""
        for word in words:
            # Split overlong unspaced text (common in Chinese) into readable chunks.
            chunks = [word[i:i + max_chars] for i in range(0, len(word), max_chars)]
            for chunk in chunks:
                candidate = f"{line} {chunk}".strip()
                if line and len(candidate) > max_chars:
                    wrapped_lines.append(line)
                    line = chunk
                else:
                    line = candidate
        if line:
            wrapped_lines.append(line)

    return "\n".join(wrapped_lines)

def create_translation_batches(segments: List[Dict], batch_size: int = 25) -> List[List[Dict]]:
    """
    Splits segments into manageable chunks for LLM translation.
    Each chunk contains a list of {'id': id, 'text': text}.
    """
    batches = []
    for i in range(0, len(segments), batch_size):
        chunk = [
            {"id": seg["id"], "text": seg["text"]}
            for seg in segments[i : i + batch_size]
        ]
        batches.append(chunk)
    return batches

@lru_cache(maxsize=16)
def _measurement_font(font_name: str, bold: bool):
    filename = {"Segoe UI": "segoeuib.ttf" if bold else "segoeui.ttf",
                "Arial": "arialbd.ttf" if bold else "arial.ttf"}.get(font_name, font_name)
    win_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for candidate in (filename, str(win_fonts / filename), "arialbd.ttf" if bold else "arial.ttf",
                      str(win_fonts / ("arialbd.ttf" if bold else "arial.ttf"))):
        try:
            return ImageFont.truetype(candidate, 100)
        except OSError:
            continue
    return ImageFont.load_default()


def single_line_text(text: str) -> str:
    """Remove ASS overrides and flatten manual breaks without losing Vietnamese marks."""
    text = re.sub(r"\{\\[^}]*\}", "", str(text))
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", text.replace(r"\N", " ").replace(r"\n", " ")).strip())


def measure_subtitle_line(text: str, font_size: float = 20, font_name: str = "Segoe UI", bold: bool = True, spacing: float = -0.3) -> float:
    """Measure one line in ASS coordinates, including the configured letter spacing."""
    return _measurement_font(font_name, bold).getlength(text) / 100 * font_size + max(0, len(text) - 1) * spacing


def layout_subtitle_lines(text: str, max_width: float, font_size: float = 20, font_name: str = "Segoe UI", bold: bool = True, spacing: float = -0.3) -> List[str]:
    """Wrap to measured width without reducing the user's selected font size."""
    text = re.sub(r"< *\/? *[a-zA-Z][^>]*>", "", str(text))
    text = re.sub(r"\{\\[^}]*\}", "", text)
    text = unicodedata.normalize("NFC", text.replace(r"\N", "\n").replace(r"\n", "\n"))
    max_width = max(1.0, float(max_width))
    result = []

    def fits(value):
        return measure_subtitle_line(value, font_size, font_name, bold, spacing) <= max_width

    for source_line in text.splitlines() or [""]:
        words = source_line.split()
        if not words:
            result.append("")
            continue
        paragraph_start = len(result)
        line = ""
        for word in words:
            candidate = f"{line} {word}" if line else word
            if fits(candidate):
                line = candidate
                continue
            if line:
                result.append(line)
                line = ""
            # Unspaced source text and long URLs also need to fit the box.
            for char in word:
                if line and not fits(line + char):
                    result.append(line)
                    line = ""
                line += char
        if line:
            result.append(line)
        # Avoid a nearly full first line followed by a single orphan word.
        # Keep long-token splitting unchanged and balance natural two-line text only.
        if len(result) - paragraph_start == 2 and len(words) > 1 and all(fits(word) for word in words):
            best_lines = result[paragraph_start:]
            best_difference = float("inf")
            for split in range(1, len(words)):
                left = " ".join(words[:split])
                right = " ".join(words[split:])
                left_width = measure_subtitle_line(left, font_size, font_name, bold, spacing)
                right_width = measure_subtitle_line(right, font_size, font_name, bold, spacing)
                difference = abs(left_width - right_width)
                if left_width <= max_width and right_width <= max_width and difference < best_difference:
                    best_lines = [left, right]
                    best_difference = difference
            result[paragraph_start:] = best_lines
    return result


def build_ass_file(
    segments: List[Dict],
    output_ass: str | Path,
    font_name: str = "Segoe UI",
    font_size: int = 20,
    text_color: str = "white", # 'yellow' or 'white'
    pos_x_pct: float = 50.0,
    pos_y_pct: float = 82.0,
    box_width_pct: float = 100.0,
    box_padding_px: float = 2.5,
    margin_v: int = 32,
    bold: bool = True
) -> Path:
    """
    Builds a styled ASS (Advanced SubStation Alpha) subtitle file.
    Gives crisp rendering on top of video with black outline/shadow.
    """
    subs = pysubs2.SSAFile()
    subs.info["PlayResX"] = 1920
    subs.info["PlayResY"] = 1080
    subs.info["WrapStyle"] = 2
    subs.info["ScaledBorderAndShadow"] = "yes"

    # Define default style
    style = pysubs2.SSAStyle()
    style.fontname = font_name
    style.fontsize = font_size

    if text_color == "yellow" or "vàng" in str(text_color).lower():
        style.primarycolor = pysubs2.Color(255, 235, 20, 0) # TikTok vibrant yellow
    else:
        style.primarycolor = pysubs2.Color(255, 255, 255, 0) # Classic crisp white

    style.outlinecolor = pysubs2.Color(0, 0, 0, 0)        # Deep black outline
    style.backcolor = pysubs2.Color(0, 0, 0, 140)         # Light, close black shadow
    style.bold = bold
    style.borderstyle = 1
    style.outline = max(0.0, float(box_padding_px))
    style.shadow = 0.7
    style.spacing = -0.3
    style.alignment = 2 # Bottom-center
    style.marginv = margin_v # Margin from bottom

    subs.styles["Default"] = style

    pos_x = int(1920 * (pos_x_pct / 100.0))
    pos_y = int(1080 * (pos_y_pct / 100.0))
    pos_tag = f"{{\\an2\\pos({pos_x},{pos_y})}}"
    available_width = 1920 * min(100.0, max(1.0, float(box_width_pct))) / 100 - 2 * (style.outline + style.shadow)

    for seg in segments:
        start_ms = round(seg["start"] * 1000)
        end_ms = round(seg["end"] * 1000)
        lines = layout_subtitle_lines(seg["text"], available_width, font_size, font_name, bold, style.spacing)
        # Escape each line before adding trusted ASS hard breaks.
        formatted_text = r"\N".join(line.replace("{", r"\{").replace("}", r"\}") for line in lines)
        event_tag = pos_tag + f"{{\\q2\\fs{float(font_size):.2f}}}"
        subs.append(pysubs2.SSAEvent(start=start_ms, end=end_ms, text=f"{event_tag}{formatted_text}", style="Default"))

    output_path = Path(output_ass).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    subs.save(str(output_path), encoding="utf-8")
    return output_path
