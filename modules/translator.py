import sys
import os
import json
import re
import time
import random
import urllib.request
import urllib.parse
import urllib.error
from typing import List, Dict, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from google import genai
from google.genai import types
from deep_translator import GoogleTranslator, MyMemoryTranslator
from tqdm import tqdm

from modules.sub_formatter import create_translation_batches, format_line_breaks
from modules.context_translation import ContextTranslator, ollama_generator, custom_ai_generator, DIRECT_TRANSLATION_INSTRUCTION
from modules.context_translation import ZH_VI_INSTRUCTION, TIKTOK_WORDING_INSTRUCTION, _sleep_cancellable
from modules.job_state import check_cancelled


def _parse_json_response(text: str):
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned).strip()
    return json.loads(cleaned)

SYSTEM_INSTRUCTION = """Bạn là biên tập viên lời thoại và thuyết minh tiếng Việt chuyên nghiệp.
Hãy dịch phụ đề sang tiếng Việt tự nhiên để vừa dễ đọc trên màn hình, vừa nghe mượt khi chuyển thành giọng đọc.

YÊU CẦU QUAN TRỌNG:
1. Dịch theo ý và ngữ cảnh của cả danh sách, không dịch từng dòng một cách máy móc. Các dòng liền nhau có thể là những mảnh của cùng một câu.
2. Viết như lời thuyết minh tiếng Việt tự nhiên: câu có chủ vị rõ ràng khi cần, nhịp câu dễ đọc thành tiếng, dùng từ đúng ngữ cảnh.
3. Không bịa thêm thông tin, không làm sai tên riêng, địa danh, nguyên liệu, thao tác hoặc số liệu. Nếu không chắc về thuật ngữ, chọn cách diễn đạt phổ thông và trung tính.
4. Giữ ý ngắn gọn để khớp thời lượng phụ đề. Chỉ đặt dấu kết câu ở cuối câu trọn ý; đừng thêm dấu chấm vào mảnh câu còn nối sang ID kế tiếp.
5. Giữ thứ tự và ID. Mỗi ID phải có một mục riêng; không gộp hoặc bỏ dòng.
6. CẤU TRÚC ĐẦU RA: Bắt buộc trả về đúng định dạng JSON theo schema:
[
  {"id": <giữ nguyên id tương ứng>, "vietsub": "<câu dịch tiếng Việt>"}
]
Tuyệt đối không bỏ sót bất kỳ ID nào trong danh sách.
"""

# Rotating pool of official Google Translation mirrors to avoid HTTP 429 rate limits
GOOGLE_TRANSLATE_MIRRORS = [
    ("dict-chrome-ex", "https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl={sl}&tl=vi&q={q}"),
    ("dict-chrome-ex", "https://clients1.google.com/translate_a/t?client=dict-chrome-ex&sl={sl}&tl=vi&q={q}"),
    ("dict-chrome-ex", "https://clients2.google.com/translate_a/t?client=dict-chrome-ex&sl={sl}&tl=vi&q={q}"),
    ("dict-chrome-ex", "https://clients3.google.com/translate_a/t?client=dict-chrome-ex&sl={sl}&tl=vi&q={q}"),
    ("dict-chrome-ex", "https://clients4.google.com/translate_a/t?client=dict-chrome-ex&sl={sl}&tl=vi&q={q}"),
    ("at", "https://clients1.google.com/translate_a/single?client=at&sl={sl}&tl=vi&dt=t&q={q}"),
    ("gtx", "https://translate.googleapis.com/translate_a/single?client=gtx&sl={sl}&tl=vi&dt=t&q={q}"),
]

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:129.0) Gecko/20100101 Firefox/129.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"
]

def _translate_google_robust(text: str, source_lang: str = "auto", timeout: int = 10) -> Optional[str]:
    """
    Translates text using rotating Google Translate mirror endpoints.
    Automatically handles HTTP 429 (Too Many Requests) by switching to unaffected mirrors.
    """
    if not text or not text.strip():
        return ""

    sl = source_lang if source_lang and source_lang != "auto" else "auto"
    if sl.lower() in ("zh-cn", "zh"):
        sl = "zh-CN"
    elif sl.lower() in ("zh-tw", "zh-hk"):
        sl = "zh-TW"

    encoded_q = urllib.parse.quote(text)

    # Shuffle mirrors for load-balancing while keeping dict-chrome-ex first
    mirrors = list(GOOGLE_TRANSLATE_MIRRORS)
    random.shuffle(mirrors)

    for mode, url_template in mirrors:
        url = url_template.format(sl=sl, q=encoded_q)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": random.choice(USER_AGENTS),
                "Accept": "*/*"
            }
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                raw_body = response.read().decode("utf-8")
                payload = json.loads(raw_body)

                # Parse dict-chrome-ex format: [["Translated text", "zh-CN"]]
                if mode == "dict-chrome-ex":
                    if isinstance(payload, list) and len(payload) > 0:
                        first = payload[0]
                        if isinstance(first, list) and len(first) > 0 and isinstance(first[0], str):
                            return first[0].strip()
                        elif isinstance(first, str):
                            return first.strip()

                # Parse single/gtx/at format: [[["Translated text", "source", ...]]]
                elif isinstance(payload, list) and payload and isinstance(payload[0], list):
                    translated = "".join([part[0] for part in payload[0] if part and len(part) > 0 and part[0]])
                    if translated:
                        return translated.strip()

        except urllib.error.HTTPError as he:
            if he.code == 429:
                # Rate limited on this specific mirror; switch immediately to another mirror
                time.sleep(0.2)
                continue
            else:
                continue
        except Exception:
            continue

    return None


class SubtitleTranslator:
    def __init__(self, api_key: Optional[str] = None, model: str = "gemini-2.5-flash", ai_base_url="", ai_api_key="", ai_model=""):
        self.ai_base_url, self.ai_api_key, self.ai_model = ai_base_url, ai_api_key, ai_model
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")
        self.model = model
        self.client = None
        if self.api_key:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception:
                self.client = None

    def translate_with_free_services(self, text: str, source_lang: str = "auto") -> str:
        """
        Translates a single line of text with multi-tier fallback:
        1. Rotating Google Translate mirrors (bypasses 429)
        2. MyMemoryTranslator (using valid vi-VN locale code)
        """
        text = text.strip()
        if not text:
            return ""

        is_cjk = any("\u4e00" <= c <= "\u9fff" for c in text)
        effective_src = "zh-CN" if is_cjk and (not source_lang or source_lang in ["auto", "en"]) else (source_lang or "auto")

        # Tier 1: Multi-mirror Google
        res = _translate_google_robust(text, source_lang=effective_src)
        if res:
            if not is_cjk or not any("\u4e00" <= c <= "\u9fff" for c in res):
                return res

        # Tier 2: MyMemory with correct vi-VN target locale
        try:
            mymemory_src = "zh-CN" if is_cjk else effective_src
            if mymemory_src in ("en", "auto"):
                mymemory_src = "en-US"
            mm_res = MyMemoryTranslator(source=mymemory_src, target="vi-VN").translate(text)
            if mm_res and (not is_cjk or not any("\u4e00" <= c <= "\u9fff" for c in mm_res)):
                return mm_res.strip()
        except Exception as e:
            print(f"[Translator] MyMemory notice: {e}")

        return text

    def translate_batch_gemini(self, batch: List[Dict], retry_count: int = 3) -> Dict[int, str]:
        """Translates a batch using Gemini API."""
        if not self.client:
            raise ValueError("GEMINI_API_KEY chưa được cấu hình.")

        prompt = f"""Dịch danh sách phụ đề sau sang tiếng Việt để làm lời thuyết minh.
Hãy đọc các ID theo thứ tự như một đoạn thoại liên tục để hiểu ngữ cảnh, rồi dịch từng ID.
Nếu một ID là phần tiếp nối của câu trước, hãy diễn đạt sao cho khi đọc nối tiếp nghe tự nhiên.
Giữ nội dung ngắn vừa thời lượng, chỉ kết câu bằng dấu câu khi ý đã trọn vẹn, không dịch sát chữ gây tối nghĩa và không tự thêm chi tiết.
Trả về đủ ID theo schema trong hướng dẫn hệ thống.

Dữ liệu:\n{json.dumps(batch, ensure_ascii=False, indent=2)}"""

        for attempt in range(retry_count):
            check_cancelled()
            try:
                response = self.client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        response_mime_type="application/json",
                        temperature=0.3,
                    )
                )
                data = _parse_json_response(response.text)
                if isinstance(data, dict):
                    data = data.get("translations") or data.get("subtitles") or []
                if not isinstance(data, list):
                    raise ValueError("Gemini không trả về danh sách bản dịch JSON.")
                result = {}
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    item_id = item.get("id")
                    vietsub = item.get("vietsub") or item.get("text") or ""
                    if item_id is not None:
                        result[int(item_id)] = str(vietsub).strip()
                return result
            except InterruptedError:
                raise
            except Exception as e:
                print(f"[Translator] Gemini batch attempt {attempt + 1}/{retry_count} failed: {e}")
                _sleep_cancellable(1.5 * (attempt + 1))

        # Fallback to free translator if Gemini fails
        print("[Translator] Gemini batch failed, falling back to free translation for this batch.")
        return {item["id"]: self.translate_with_free_services(item["text"]) for item in batch}

    def translate_free_context_batch(self, batch: List[Dict], source_lang: str = "auto") -> Dict[int, str]:
        """
        Translates a batch of subtitle lines together using context markers
        so the translation model understands full sentences spanning multiple lines.
        """
        marked_text = "\n".join(
            f"SUBTITLEID{int(item['id']):06d}END {str(item['text']).replace(chr(10), ' ').strip()}"
            for item in batch
        )

        translated_block = _translate_google_robust(marked_text, source_lang=source_lang)
        if not translated_block:
            translated_block = self.translate_with_free_services(marked_text, source_lang=source_lang)

        result = {}
        if translated_block:
            parts = re.split(r"SUBTITLEID(\d{6})END", translated_block)
            if len(parts) >= 3:
                for idx in range(1, len(parts), 2):
                    try:
                        seg_id = int(parts[idx])
                        seg_text = parts[idx + 1].strip(" \t\r\n:：-—")
                        if seg_text and not re.search(r"[\u3400-\u9fff]|SUBTITLEID", seg_text):
                            result[seg_id] = seg_text
                    except Exception:
                        pass

        # Check if all items in batch were successfully translated
        expected_ids = {int(item["id"]) for item in batch}
        result = {key: value for key, value in result.items() if key in expected_ids}
        if set(result.keys()) == expected_ids:
            return result

        # Fallback: translate missing or failed lines individually
        for item in batch:
            check_cancelled()
            seg_id = int(item["id"])
            if seg_id not in result or not result[seg_id]:
                result[seg_id] = self.translate_with_free_services(item["text"], source_lang=source_lang)
                _sleep_cancellable(0.08)

        return result

    def translate_subtitles(
        self,
        segments: List[Dict],
        batch_size: int = 15,
        bilingual: bool = False,
        source_lang: str = "auto",
        translation_mode: str = "quality",
        tiktok_wording: bool = False,
        *,
        on_progress=None,
    ) -> List[Dict]:
        """
        Translates all subtitle segments.
        If Gemini API key is configured, uses Gemini Flash with natural Vietnamese voice acting prompt.
        If NO API key is provided, automatically uses Free Contextual Translation (100% Free, No Key needed).
        Rejects incomplete Chinese translations instead of exporting raw source.
        """
        if not segments:
            return []
        if translation_mode not in {"google", "contextual", "quality", "ollama", "custom_ai"}:
            raise ValueError(f"Chế độ dịch không hợp lệ: {translation_mode}")
        if tiktok_wording and (translation_mode == "google" or (translation_mode == "contextual" and not self.client)):
            raise ValueError("Diễn đạt phù hợp TikTok cần chế độ dịch AI. Hãy chọn AI tùy chọn, Gemini hoặc Ollama; hoặc tắt tùy chọn TikTok.")
        style_instruction = TIKTOK_WORDING_INSTRUCTION if tiktok_wording else ""

        translated_map = {}

        def report_translated(done):
            if on_progress:
                on_progress(done, len(segments))

        if translation_mode == "custom_ai":
            generate = custom_ai_generator(self.ai_base_url, self.ai_api_key, self.ai_model)
            self.last_backend = f"AI tùy chọn: {self.ai_model} (dịch trực tiếp một lượt)"
            translated_map = ContextTranslator(generate, revise=False, instruction=DIRECT_TRANSLATION_INSTRUCTION + style_instruction).translate(
                segments, batch_size=min(batch_size, 12), on_batch=report_translated)
        elif translation_mode in {"quality", "ollama"} or (translation_mode == "contextual" and self.client):
            glossary_path = os.getenv("TRANSLATION_GLOSSARY", "").strip()
            glossary = {}
            if glossary_path:
                with open(glossary_path, encoding="utf-8") as glossary_file:
                    glossary = json.load(glossary_file)
                if not isinstance(glossary, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in glossary.items()):
                    raise ValueError("Bảng thuật ngữ phải là JSON gồm các cặp Trung: Việt.")
            if self.client and translation_mode != "ollama":
                def generate(system, prompt):
                    check_cancelled()
                    response = self.client.models.generate_content(
                        model=self.model, contents=prompt,
                        config=types.GenerateContentConfig(system_instruction=system,
                            response_mime_type="application/json", temperature=0.2))
                    return _parse_json_response(response.text)
            else:
                try:
                    generate = ollama_generator()
                except Exception as error:
                    raise RuntimeError(f"Không mở được dịch AI cục bộ: {error}. Hãy mở Ollama hoặc nhập Gemini API key cho chế độ AI hai lượt.") from error
            translated_map = ContextTranslator(generate, instruction=ZH_VI_INSTRUCTION + style_instruction).translate(
                segments, batch_size=min(batch_size, 12), glossary=glossary, on_batch=report_translated)
        elif translation_mode == "google":
            print(f"[Translator] Đang dịch từng dòng trực tiếp bằng Google Translate ({len(segments)} dòng)...")
            for seg in tqdm(segments, desc="Dịch Vietsub (Google Translate)"):
                check_cancelled()
                original = str(seg.get("text", "")).strip()
                translated = _translate_google_robust(original, source_lang=source_lang)
                if not translated or (
                    any("\u4e00" <= char <= "\u9fff" for char in original)
                    and any("\u4e00" <= char <= "\u9fff" for char in translated)
                ):
                    raise RuntimeError(
                        f"Google Translate không trả được bản dịch hợp lệ cho câu phụ đề ID {seg['id']}. "
                        "Hãy thử lại sau hoặc đổi sang chế độ dịch miễn phí có ngữ cảnh."
                    )
                translated_map[seg["id"]] = translated
                report_translated(len(translated_map))
                _sleep_cancellable(0.12)
        elif self.client:
            print(f"[Translator] Đang dịch {len(segments)} dòng bằng Gemini API ({self.model})...")
            batches = create_translation_batches(segments, batch_size=batch_size)
            for batch in tqdm(batches, desc="Dịch Vietsub (Gemini)"):
                check_cancelled()
                batch_result = self.translate_batch_gemini(batch)
                translated_map.update(batch_result)
                report_translated(len(translated_map))
        else:
            print(f"[Translator] Chế độ dịch miễn phí (Free Translation) cho {len(segments)} dòng...")
            batches = create_translation_batches(segments, batch_size=batch_size)
            for batch in tqdm(batches, desc="Dịch Vietsub (Miễn phí)"):
                check_cancelled()
                batch_result = self.translate_free_context_batch(batch, source_lang=source_lang)
                translated_map.update(batch_result)
                report_translated(len(translated_map))
                _sleep_cancellable(0.25)  # Safe pause to avoid triggering Google IP block

        # Quality check & sanitize: Ensure no line was left blank or in original untranslated text
        for seg in segments:
            check_cancelled()
            seg_id = seg["id"]
            trans_text = (translated_map.get(seg_id) or "").strip()
            orig_text = str(seg.get("text", "")).strip()

            has_cjk = any("\u4e00" <= c <= "\u9fff" for c in orig_text)
            if not trans_text or (has_cjk and any("\u4e00" <= c <= "\u9fff" for c in trans_text)):
                fallback_text = self.translate_with_free_services(orig_text, source_lang=source_lang)
                if fallback_text and fallback_text != orig_text:
                    translated_map[seg_id] = fallback_text
                else:
                    raise RuntimeError(f"Chưa dịch được phụ đề ID {seg_id}. Hãy thử chế độ AI hai lượt hoặc dịch lại.")
            checked_text = translated_map.get(seg_id, "")
            if has_cjk and any("\u4e00" <= c <= "\u9fff" for c in checked_text):
                raise RuntimeError(f"Phụ đề ID {seg_id} vẫn còn chữ Trung; hãy dịch lại.")

        # Merge translations back into standard segments list
        translated_segments = []
        for seg in segments:
            seg_id = seg["id"]
            vietsub_raw = translated_map.get(seg_id, seg["text"])
            vietsub = format_line_breaks(vietsub_raw)

            if bilingual:
                original_text = format_line_breaks(seg["text"])
                new_text = f"{original_text}\n{vietsub}"
            else:
                new_text = vietsub

            translated_segments.append({
                "id": seg_id,
                "start": seg["start"],
                "end": seg["end"],
                "text": new_text,
                "original_text": seg["text"],
                "vietsub_text": vietsub
            })

        print(f"[Translator] Dịch hoàn tất thành công {len(translated_segments)} dòng phụ đề!")
        return translated_segments
