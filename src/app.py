import sys
import os
import time
import uuid
import shutil
import threading
import functools
import json
from hashlib import sha256
import subprocess
from urllib.parse import quote
from pathlib import Path
from html import escape

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import gradio as gr
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from pipeline import run_vietsub_pipeline, re_render_edited_video, vietnam_now
from config import GEMINI_API_KEY, DEFAULT_WHISPER_MODEL, TEMP_DIR, OUTPUT_DIR
from modules.voice_generator import AVAILABLE_VOICES, PIPER_VOICES, generate_single_clip, VoiceGenerator, get_media_duration, extract_spoken_text_from_segment
from modules.voice_generator import PERSONAL_VOICE_DIR, PERSONAL_VOICES, personal_voice_path
from modules.job_state import cancel_event, write_json, read_json
from modules.script_review import parse_script, serialize_script, apply_cue_settings, save_cue_speed, hydrate_spoken_script
from modules.script_review import bind_review_cue, require_review_cue, split_review_text
from modules.cue_splitter import split_long_cues
from modules.voice_generator import VoiceTimingError, VoiceServiceError
from modules.voice_review import voice_review_result
from modules.task_progress import begin_task, end_task, task_progress, task_snapshot
from modules.local_settings import load_settings, save_api_settings, load_api_settings_ui
from downloader import config as download_config, store as download_store
from downloader.media import MediaError, probe
from download_workflow import retry_download, run_downloader, save_download_session, submit_download
from local_security import LocalRequestGuard, MAX_SRT_CHARS, VIDEO_SUFFIXES, is_network_path

try:
    SAVED_API_SETTINGS = load_settings()
except (OSError, ValueError, RuntimeError):
    SAVED_API_SETTINGS = {}
    print("[Settings] Không mở được cấu hình đã lưu. Hãy nhập và lưu lại các key.")

VOICE_CHOICES = {
    f"🆓 Edge TTS — {label}": voice_id
    for voice_id, label in AVAILABLE_VOICES.items()
}

for model, label in PIPER_VOICES.items():
    VOICE_CHOICES[f"Piper — {label} (chạy trên máy)"] = f"piper:{model}"

for preset_voice in ["Adam", "Ái Hân", "Mỹ Duyên", "Đức Trí", "Hữu Quân", "Xuân Tiên", "Mai Anh", "Trúc Ly", "Anh Khôi", "Minh Quân", "Mạnh Dũng"]:
    VOICE_CHOICES[f"🆓 VieNeu Nano — {preset_voice} (chạy trên máy)"] = f"local:{preset_voice}"

for voice_id, label in PERSONAL_VOICES.items():
    if personal_voice_path(voice_id).is_file():
        VOICE_CHOICES[label] = f"local:{voice_id}"

GOOGLE_VI_VOICES = {
    "Achernar": "Nữ", "Achird": "Nam", "Algenib": "Nam", "Algieba": "Nam",
    "Alnilam": "Nam", "Aoede": "Nữ", "Autonoe": "Nữ", "Callirrhoe": "Nữ",
    "Charon": "Nam", "Despina": "Nữ", "Enceladus": "Nam", "Erinome": "Nữ",
    "Fenrir": "Nam", "Gacrux": "Nữ", "Iapetus": "Nam", "Kore": "Nữ",
    "Laomedeia": "Nữ", "Leda": "Nữ", "Orus": "Nam", "Puck": "Nam",
    "Pulcherrima": "Nữ", "Rasalgethi": "Nam", "Sadachbia": "Nam",
    "Sadaltager": "Nam", "Schedar": "Nam", "Sulafat": "Nữ", "Umbriel": "Nam",
    "Vindemiatrix": "Nữ", "Zephyr": "Nữ", "Zubenelgenubi": "Nam"
}
for voice_name, gender in GOOGLE_VI_VOICES.items():
    VOICE_CHOICES[f"☁️ Google Chirp 3 HD {voice_name} ({gender})"] = f"google:vi-VN-Chirp3-HD-{voice_name}"
for voice_name, gender in [("A", "Nữ"), ("D", "Nam")]:
    VOICE_CHOICES[f"☁️ Google Neural2 {voice_name} ({gender})"] = f"google:vi-VN-Neural2-{voice_name}"
for voice_name, gender in [("A", "Nữ"), ("B", "Nam"), ("C", "Nữ"), ("D", "Nam")]:
    VOICE_CHOICES[f"☁️ Google WaveNet {voice_name} ({gender})"] = f"google:vi-VN-Wavenet-{voice_name}"
for voice_name, gender in [("A", "Nữ"), ("B", "Nam"), ("C", "Nữ"), ("D", "Nam")]:
    VOICE_CHOICES[f"☁️ Google Standard {voice_name} ({gender})"] = f"google:vi-VN-Standard-{voice_name}"

MASK_STYLE_CHOICES = {
    "Thanh đen mờ 85% (Khuyên dùng)": "black_bar",
    "Làm mờ nhòe che chữ (Blur)": "blur",
    "Thanh đen đặc 100%": "solid",
    "Thanh đen mờ nhẹ 60%": "semi"
}

SUB_COLOR_CHOICES = {
    "Vàng TikTok viền đen (Nổi bật, dễ đọc)": "yellow",
    "Trắng điện ảnh viền đen": "white"
}

VISUAL_EDITOR_HTML = """
<div id="sub-visual-editor" style="width: 100%; max-width: 550px; margin: 12px auto; background: #14161b; border-radius: 10px; border: 1px solid #272b35; overflow: hidden; box-shadow: 0 8px 24px rgba(0,0,0,0.55); font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;">
    <!-- Top Bar: Mode Switcher & Resets -->
    <div class="editor-tools" style="background: #1b1e25; padding: 8px 12px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #272b35; flex-wrap: wrap; gap: 6px;">
        <div style="display: flex; gap: 5px; align-items: center; flex-wrap: wrap;">
            <button id="editor-tab-sub" type="button" style="background: #f59e0b; color: #0c0d10; border: 1px solid #d97706; font-weight: 700; padding: 5px 9px; border-radius: 6px; font-size: 11px; cursor: pointer; display: flex; align-items: center; gap: 3px; box-shadow: 0 1px 4px rgba(0,0,0,0.3); transition: all 0.15s;">
                Phụ đề
            </button>
            <button id="editor-tab-mask" type="button" style="background: #232730; color: #e5e7eb; border: 1px solid #363c4a; font-weight: 600; padding: 5px 9px; border-radius: 6px; font-size: 11px; cursor: pointer; display: flex; align-items: center; gap: 3px; transition: all 0.15s;">
                Vùng che 1
            </button>
            <button id="editor-tab-mask2" type="button" style="background: #232730; color: #e5e7eb; border: 1px solid #363c4a; font-weight: 600; padding: 5px 9px; border-radius: 6px; font-size: 11px; cursor: pointer; display: none; align-items: center; gap: 3px; transition: all 0.15s;">
                Vùng che 2
            </button>
            <button id="editor-btn-toggle-mask2" type="button" title="Bật thêm 1 vùng che (ví dụ che tiêu đề/logo ở trên đỉnh)" style="background: #2b2438; color: #e9d5ff; border: 1px solid #7c3aed; font-weight: 600; padding: 5px 10px; border-radius: 6px; font-size: 11px; cursor: pointer; display: flex; align-items: center; gap: 4px; transition: all 0.15s;">
                + Vùng che 2
            </button>
        </div>
        <details class="editor-reset-menu"><summary>Đặt lại</summary><div style="display: flex; gap: 4px;">
            <button id="editor-btn-reset-sub" type="button" title="Đưa chữ về tâm đáy (50%, 82%)" style="background: #232730; color: #f3f4f6; border: 1px solid #363c4a; padding: 4px 7px; border-radius: 6px; font-size: 10px; cursor: pointer;">
                Đặt lại chữ
            </button>
            <button id="editor-btn-reset-mask" type="button" title="Đưa dải che 1 về đáy (5%, 80%, rộng 90%, cao 16%)" style="background: #232730; color: #f3f4f6; border: 1px solid #363c4a; padding: 4px 7px; border-radius: 6px; font-size: 10px; cursor: pointer;">
                Đặt lại vùng che
            </button>
        </div></details>
    </div>

    <!-- Quick Presets Toolbar -->
    <div id="editor-quick-presets" style="background: #16181e; padding: 6px 12px; display: flex; align-items: center; gap: 6px; border-bottom: 1px solid #272b35; overflow-x: auto; font-size: 10px; color: #9ca3af;">
        <span id="preset-label" style="font-weight: 600; color: #f59e0b; white-space: nowrap;">Vị trí chữ:</span>
        <button id="preset-sub-top" type="button" style="background: #232730; color: #f3f4f6; border: 1px solid #363c4a; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">Trên</button>
        <button id="preset-sub-mid" type="button" style="background: #232730; color: #f3f4f6; border: 1px solid #363c4a; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">Giữa</button>
        <button id="preset-sub-bottom" type="button" style="background: #232730; color: #f3f4f6; border: 1px solid #363c4a; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">Dưới</button>
    </div>

    <!-- Canvas Frame Simulation (16:9 / 9:16 adaptable) -->
    <div id="editor-canvas" style="position: relative; width: 100%; height: 320px; background: radial-gradient(circle at center, #1b1e25 0%, #0c0d10 100%); overflow: hidden; user-select: none;">
        <video id="editor-live-video" preload="metadata" playsinline style="position:absolute;inset:0;width:100%;height:100%;object-fit:fill;pointer-events:none;"></video>
        <span id="editor-video-hint" style="position:absolute;inset:0;display:grid;place-content:center;text-align:center;color:#8b92a0;font-size:13px;pointer-events:none;">Dán link hoặc mở file để xem video tại đây.</span>

        <!-- Screen Center Guidelines -->
        <div style="position: absolute; left: 50%; top: 0; bottom: 0; width: 1px; border-left: 1px dashed rgba(255,255,255,0.15); pointer-events: none;"></div>
        <div style="position: absolute; top: 50%; left: 0; right: 0; height: 1px; border-top: 1px dashed rgba(255,255,255,0.15); pointer-events: none;"></div>

        <!-- Draggable/resizable original-subtitle mask 1 (Bottom) -->
        <div id="canvas-mask-bar" style="position: absolute; left: 5%; width: 90%; height: 16%; top: 80%; box-sizing: border-box; background: rgba(0,0,0,0.85); border: 2px dashed #38bdf8; outline: 1px solid rgba(255,255,255,0.7); display: block; cursor: move; touch-action: none; z-index: 10; transition: border-color 0.15s, box-shadow 0.15s;">
            <span id="canvas-mask-badge" style="position: absolute; left: 6px; top: 4px; padding: 2px 6px; border: 1px solid rgba(255,255,255,0.85); border-radius: 4px; background: rgba(15,23,42,0.92); font-size: 10px; line-height: 1.3; color: #38bdf8; font-weight: 600; text-shadow: 0 1px 3px #000; pointer-events: none;">⬛ VÙNG CHE 1</span>

            <!-- 8 Resizing Handles -->
            <span data-mask-resize="n" title="Kéo cạnh trên" style="position:absolute;left:50%;top:-6px;width:32px;height:12px;transform:translateX(-50%);background:#38bdf8;border:1px solid #fff;border-radius:3px;cursor:ns-resize;z-index:2;"></span>
            <span data-mask-resize="s" title="Kéo cạnh dưới" style="position:absolute;left:50%;bottom:-6px;width:32px;height:12px;transform:translateX(-50%);background:#38bdf8;border:1px solid #fff;border-radius:3px;cursor:ns-resize;z-index:2;"></span>
            <span data-mask-resize="w" title="Kéo cạnh trái" style="position:absolute;left:-6px;top:50%;width:12px;height:32px;transform:translateY(-50%);background:#38bdf8;border:1px solid #fff;border-radius:3px;cursor:ew-resize;z-index:2;"></span>
            <span data-mask-resize="e" title="Kéo cạnh phải" style="position:absolute;right:-6px;top:50%;width:12px;height:32px;transform:translateY(-50%);background:#38bdf8;border:1px solid #fff;border-radius:3px;cursor:ew-resize;z-index:2;"></span>
            <span data-mask-resize="nw" title="Kéo góc trên-trái" style="position:absolute;left:-6px;top:-6px;width:13px;height:13px;background:#38bdf8;border:1px solid #fff;border-radius:3px;cursor:nwse-resize;z-index:3;"></span>
            <span data-mask-resize="ne" title="Kéo góc trên-phải" style="position:absolute;right:-6px;top:-6px;width:13px;height:13px;background:#38bdf8;border:1px solid #fff;border-radius:3px;cursor:nesw-resize;z-index:3;"></span>
            <span data-mask-resize="sw" title="Kéo góc dưới-trái" style="position:absolute;left:-6px;bottom:-6px;width:13px;height:13px;background:#38bdf8;border:1px solid #fff;border-radius:3px;cursor:nesw-resize;z-index:3;"></span>
            <span data-mask-resize="se" title="Kéo góc dưới-phải" style="position:absolute;right:-6px;bottom:-6px;width:14px;height:14px;background:#facc15;border:2px solid #fff;border-radius:3px;cursor:nwse-resize;z-index:3;"></span>
        </div>

        <!-- Draggable/resizable original-subtitle mask 2 (Top/Watermark) -->
        <div id="canvas-mask-bar-2" style="position: absolute; left: 10%; width: 80%; height: 12%; top: 6%; box-sizing: border-box; background: rgba(0,0,0,0.85); border: 2px dashed #c084fc; outline: 1px solid rgba(255,255,255,0.7); display: none; cursor: move; touch-action: none; z-index: 10; transition: border-color 0.15s, box-shadow 0.15s;">
            <span id="canvas-mask2-badge" style="position: absolute; left: 6px; top: 4px; padding: 2px 6px; border: 1px solid rgba(255,255,255,0.85); border-radius: 4px; background: rgba(30,11,62,0.92); font-size: 10px; line-height: 1.3; color: #c084fc; font-weight: 600; text-shadow: 0 1px 3px #000; pointer-events: none;">🟪 VÙNG CHE 2</span>

            <!-- 8 Resizing Handles -->
            <span data-mask2-resize="n" title="Kéo cạnh trên" style="position:absolute;left:50%;top:-6px;width:32px;height:12px;transform:translateX(-50%);background:#c084fc;border:1px solid #fff;border-radius:3px;cursor:ns-resize;z-index:2;"></span>
            <span data-mask2-resize="s" title="Kéo cạnh dưới" style="position:absolute;left:50%;bottom:-6px;width:32px;height:12px;transform:translateX(-50%);background:#c084fc;border:1px solid #fff;border-radius:3px;cursor:ns-resize;z-index:2;"></span>
            <span data-mask2-resize="w" title="Kéo cạnh trái" style="position:absolute;left:-6px;top:50%;width:12px;height:32px;transform:translateY(-50%);background:#c084fc;border:1px solid #fff;border-radius:3px;cursor:ew-resize;z-index:2;"></span>
            <span data-mask2-resize="e" title="Kéo cạnh phải" style="position:absolute;right:-6px;top:50%;width:12px;height:32px;transform:translateY(-50%);background:#c084fc;border:1px solid #fff;border-radius:3px;cursor:ew-resize;z-index:2;"></span>
            <span data-mask2-resize="nw" title="Kéo góc trên-trái" style="position:absolute;left:-6px;top:-6px;width:13px;height:13px;background:#c084fc;border:1px solid #fff;border-radius:3px;cursor:nwse-resize;z-index:3;"></span>
            <span data-mask2-resize="ne" title="Kéo góc trên-phải" style="position:absolute;right:-6px;top:-6px;width:13px;height:13px;background:#c084fc;border:1px solid #fff;border-radius:3px;cursor:nesw-resize;z-index:3;"></span>
            <span data-mask2-resize="sw" title="Kéo góc dưới-trái" style="position:absolute;left:-6px;bottom:-6px;width:13px;height:13px;background:#c084fc;border:1px solid #fff;border-radius:3px;cursor:nesw-resize;z-index:3;"></span>
            <span data-mask2-resize="se" title="Kéo góc dưới-phải" style="position:absolute;right:-6px;bottom:-6px;width:14px;height:14px;background:#facc15;border:2px solid #fff;border-radius:3px;cursor:nwse-resize;z-index:3;"></span>
        </div>

        <!-- Draggable/resizable Subtitle Box -->
        <div id="canvas-sub-box" style="position: absolute; left: 50%; top: 82%; width: fit-content; max-width: 80%; box-sizing: border-box; transform: translate(-50%, -100%); cursor: grab; padding: 8px; border: 1px dashed transparent; border-radius: 0; background: transparent; z-index: 20; text-align: center; white-space: nowrap; user-select: none; touch-action: none; transition: box-shadow 0.15s, border-color 0.15s;">
            <span id="canvas-sub-move" style="position:absolute;left:50%;top:-32px;transform:translateX(-50%);width:110px;padding:5px 7px;background:#244b49;color:#d7fff2;border:1px solid #49dfba;border-radius:6px;font-size:11px;line-height:18px;white-space:nowrap;cursor:grab;touch-action:none;">↕ Di chuyển chữ</span>
            <!-- Top handle for adjusting height / font size from top -->
            <div data-sub-resize="n" title="Kéo cạnh trên để chỉnh độ cao / cỡ chữ" style="position:absolute;left:50%;top:-6px;width:30px;height:12px;transform:translateX(-50%);background:#60a5fa;border:1px solid #fff;border-radius:4px;cursor:ns-resize;z-index:2;"></div>
            <!-- Right handle for adjusting width -->
            <div data-sub-resize="e" title="Kéo để chỉnh chiều rộng" style="position:absolute;right:-6px;top:50%;width:12px;height:30px;transform:translateY(-50%);background:#60a5fa;border:1px solid #fff;border-radius:4px;cursor:ew-resize;z-index:2;"></div>
            <!-- Bottom handle for adjusting height / font size from bottom -->
            <div data-sub-resize="s" title="Kéo cạnh dưới để chỉnh độ cao / cỡ chữ" style="position:absolute;left:50%;bottom:-6px;width:30px;height:12px;transform:translateX(-50%);background:#60a5fa;border:1px solid #fff;border-radius:4px;cursor:ns-resize;z-index:2;"></div>
            <!-- Corner handle for both width & height -->
            <div data-sub-resize="se" title="Kéo góc để chỉnh cả chiều rộng và độ cao" style="position:absolute;right:-6px;bottom:-6px;width:14px;height:14px;background:#facc15;border:1px solid #fff;border-radius:3px;cursor:nwse-resize;z-index:3;"></div>
            <div id="canvas-sub-text" style="font-family: Segoe UI, Arial, sans-serif; font-size: 5.4px; line-height: 1.15; font-weight: 700; color: #fff; letter-spacing: -0.08px; -webkit-text-stroke: 0.7px #000; paint-order: stroke fill; text-shadow: 0 0.2px 0.2px #0008; white-space: nowrap;">Đây là dòng phụ đề mẫu</div>
        </div>
    </div>

    <!-- Status & Real-time Coordinates -->
    <div id="editor-playback">
        <button id="editor-play" type="button" aria-label="Phát hoặc tạm dừng video">Phát</button>
        <input id="editor-seek" type="range" min="0" max="100" step="0.01" value="0" aria-label="Tua video">
        <span id="editor-time">00:00 / 00:00</span>
        <button id="editor-mute" type="button" aria-label="Bật hoặc tắt âm thanh">Tắt tiếng</button>
    </div>
    <div style="padding: 8px 14px; background: #1b1e25; border-top: 1px solid #272b35; font-size: 11px; color: #9ca3af; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 4px;">
        <span id="canvas-mode-indicator" style="color: #f59e0b; font-weight: 600;">● Đang chỉnh: Box Chữ Vietsub</span>
        <span id="canvas-status-tip" style="color: #34d399; font-weight: 500;">X: 50% | Y: 82%</span>
    </div>
    <div id="editor-subtitle-warning" role="status"></div>
</div>
"""

DRAG_JS = r"""
() => {
    document.addEventListener("click", (event) => {
        const toggle = event.target.closest(".vini-fold-toggle");
        if (!toggle) return;
        const panel = document.getElementById(toggle.getAttribute("aria-controls"));
        if (!panel) return;
        const open = toggle.getAttribute("aria-expanded") !== "true";
        toggle.setAttribute("aria-expanded", String(open));
        panel.dataset.open = String(open);
    });

    document.addEventListener("paste", (event) => {
        const field = event.target;
        if (!field.matches("#download-link textarea, #download-link input")) return;
        const text = event.clipboardData?.getData("text/plain").trim();
        if (!text || !/https?:\/\//i.test(text)) return;
        const button = document.querySelector("#download-submit");
        if (!button || button.disabled) return;
        event.preventDefault();
        field.value = text.replace(/\s+/g, " ");
        field.dispatchEvent(new Event("input", {bubbles: true}));
        requestAnimationFrame(() => button.click());
    });

    function setupSubtitleDragger() {
        const canvas = document.getElementById("editor-canvas");
        const subBox = document.getElementById("canvas-sub-box");
        const canvasSubText = document.getElementById("canvas-sub-text");
        const subtitleWarning = document.getElementById("editor-subtitle-warning");
        const maskBar = document.getElementById("canvas-mask-bar");
        const maskBadge = document.getElementById("canvas-mask-badge");
        const maskBar2 = document.getElementById("canvas-mask-bar-2");
        const mask2Badge = document.getElementById("canvas-mask2-badge");

        const tabSub = document.getElementById("editor-tab-sub");
        const tabMask = document.getElementById("editor-tab-mask");
        const tabMask2 = document.getElementById("editor-tab-mask2");
        const btnToggleMask2 = document.getElementById("editor-btn-toggle-mask2");

        const btnResetSub = document.getElementById("editor-btn-reset-sub");
        const btnResetMask = document.getElementById("editor-btn-reset-mask");
        const modeIndicator = document.getElementById("canvas-mode-indicator");
        const statusTip = document.getElementById("canvas-status-tip");
        const presetToolbar = document.getElementById("editor-quick-presets");

        if (!canvas || !subBox) return;
        if (canvas.dataset.editorReady === "true") return;
        canvas.dataset.editorReady = "true";

        let currentMode = "sub"; // 'sub', 'mask1', 'mask2'
        let mask1State = { x: 5, y: 80, width: 90, height: 16 };
        let mask2State = { x: 10, y: 6, width: 80, height: 12 };

        // Sliders
        const getSliderInputs = (id) => {
            const inputs = Array.from(document.querySelectorAll(`#${id} input`));
            inputs.controlId = id;
            return inputs;
        };
        const inputXs = getSliderInputs("slider-pos-x");
        const inputYs = getSliderInputs("slider-pos-y");
        const boxWidthInputs = getSliderInputs("sub-box-width");
        const fontSizeInputs = getSliderInputs("sub-font-size");
        const boxThicknessInputs = getSliderInputs("sub-box-thickness");

        function setSliderValue(inputs, value) {
            const list = inputs?.controlId ? getSliderInputs(inputs.controlId) : inputs;
            list.forEach((input) => {
                const nextValue = String(Math.round(value));
                if (input.value === nextValue) return;
                input.value = nextValue;
                input.dispatchEvent(new Event("input", { bubbles: true }));
                input.dispatchEvent(new Event("change", { bubbles: true }));
            });
        }

        function readSlider(inputs, fallback) {
            const list = inputs?.controlId ? getSliderInputs(inputs.controlId) : (Array.isArray(inputs) ? inputs : (inputs ? [inputs] : []));
            const range = list.find((input) => input.type === "range") || list[0];
            if (range && range.value !== "" && !isNaN(Number(range.value))) {
                return Number(range.value);
            }
            return fallback;
        }

        function updateSubStatus() {
            if (statusTip) {
                const x = readSlider(getSliderInputs("slider-pos-x"), 50);
                const y = readSlider(getSliderInputs("slider-pos-y"), 82);
                statusTip.innerText = `Chữ: X: ${Math.round(x)}% | Y: ${Math.round(y)}%`;
            }
        }

        function updateMask1Status() {
            if (statusTip) {
                const x = mask1State.x;
                const y = mask1State.y;
                const w = mask1State.width;
                const h = mask1State.height;
                statusTip.innerText = `Che 1: X: ${Math.round(x)}% | Y: ${Math.round(y)}% | Rộng: ${Math.round(w)}% | Cao: ${Math.round(h)}%`;
            }
        }

        function updateMask2Status() {
            if (statusTip) {
                const x = mask2State.x;
                const y = mask2State.y;
                const w = mask2State.width;
                const h = mask2State.height;
                statusTip.innerText = `Che 2: X: ${Math.round(x)}% | Y: ${Math.round(y)}% | Rộng: ${Math.round(w)}% | Cao: ${Math.round(h)}%`;
            }
        }

        function renderPresets(mode) {
            if (!presetToolbar) return;
            if (mode === "sub") {
                presetToolbar.innerHTML = `
                    <span style="font-weight: 600; color: #facc15; white-space: nowrap;">Vị trí chữ:</span>
                    <button id="preset-sub-top" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">Trên</button>
                    <button id="preset-sub-mid" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">Giữa</button>
                    <button id="preset-sub-bottom" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">Dưới</button>
                `;
                document.getElementById("preset-sub-top")?.addEventListener("click", () => setSubPosition(50, 15));
                document.getElementById("preset-sub-mid")?.addEventListener("click", () => setSubPosition(50, 50));
                document.getElementById("preset-sub-bottom")?.addEventListener("click", () => setSubPosition(50, 82));
            } else if (mode === "mask1") {
                presetToolbar.innerHTML = `
                    <span style="font-weight: 600; color: #38bdf8; white-space: nowrap;">Vị trí Che 1:</span>
                    <button id="preset-mask1-bottom" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">⬇️ Đáy chuẩn (80%)</button>
                    <button id="preset-mask1-fullwidth" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">↔️ Tràn ngang 100%</button>
                    <button id="preset-mask1-mid" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">Giữa</button>
                `;
                document.getElementById("preset-mask1-bottom")?.addEventListener("click", () => renderMask1({ x: 5, y: 80, width: 90, height: 16 }, true));
                document.getElementById("preset-mask1-fullwidth")?.addEventListener("click", () => renderMask1({ x: 0, y: 80, width: 100, height: 16 }, true));
                document.getElementById("preset-mask1-mid")?.addEventListener("click", () => renderMask1({ x: 10, y: 45, width: 80, height: 14 }, true));
            } else if (mode === "mask2") {
                presetToolbar.innerHTML = `
                    <span style="font-weight: 600; color: #c084fc; white-space: nowrap;">Vị trí Che 2:</span>
                    <button id="preset-mask2-top" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">⬆️ Tiêu Đề Đỉnh (6%)</button>
                    <button id="preset-mask2-fullwidth" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">↔️ Tràn ngang Đỉnh (100%)</button>
                    <button id="preset-mask2-right" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">↗️ Logo Góc Phải</button>
                    <button id="preset-mask2-left" type="button" style="background: #27272a; color: #f4f4f5; border: 1px solid #3f3f46; padding: 3px 7px; border-radius: 4px; cursor: pointer; white-space: nowrap;">↖️ Logo Góc Trái</button>
                `;
                document.getElementById("preset-mask2-top")?.addEventListener("click", () => renderMask2({ x: 10, y: 6, width: 80, height: 12 }, true));
                document.getElementById("preset-mask2-fullwidth")?.addEventListener("click", () => renderMask2({ x: 0, y: 5, width: 100, height: 14 }, true));
                document.getElementById("preset-mask2-right")?.addEventListener("click", () => renderMask2({ x: 62, y: 5, width: 34, height: 10 }, true));
                document.getElementById("preset-mask2-left")?.addEventListener("click", () => renderMask2({ x: 4, y: 5, width: 34, height: 10 }, true));
            }
        }

        function setSubPosition(x, y) {
            subBox.style.left = `${x}%`;
            subBox.style.top = `${y}%`;
            setSliderValue(inputXs, x);
            setSliderValue(inputYs, y);
            updateSubStatus();
        }

        // Mode Switching
        function setMode(mode) {
            currentMode = mode;
            renderPresets(mode);

            // Reset tab styles
            [tabSub, tabMask, tabMask2].forEach((t) => {
                if (t) {
                    t.style.background = "#3f3f46";
                    t.style.color = "#e4e4e7";
                    t.style.borderColor = "#52525b";
                    t.style.fontWeight = "600";
                    t.style.boxShadow = "none";
                }
            });

            // Dim all elements
            if (subBox) {
                subBox.style.zIndex = "10";
                subBox.style.opacity = "0.55";
                subBox.style.border = "1px dashed transparent";
                subBox.style.boxShadow = "none";
            }
            if (maskBar) {
                maskBar.style.zIndex = "10";
                maskBar.style.border = "1px dashed rgba(56, 189, 248, 0.5)";
                maskBar.style.boxShadow = "none";
            }
            if (maskBar2) {
                maskBar2.style.zIndex = "10";
                maskBar2.style.border = "1px dashed rgba(192, 132, 252, 0.5)";
                maskBar2.style.boxShadow = "none";
            }

            if (mode === "mask1") {
                if (tabMask) {
                    tabMask.style.background = "#38bdf8";
                    tabMask.style.color = "#09090b";
                    tabMask.style.borderColor = "#0284c7";
                    tabMask.style.fontWeight = "700";
                    tabMask.style.boxShadow = "0 1px 4px rgba(0,0,0,0.3)";
                }
                if (maskBar) {
                    maskBar.style.zIndex = "30";
                    maskBar.style.border = "2px dashed #38bdf8";
                    maskBar.style.boxShadow = "0 0 16px rgba(56, 189, 248, 0.8)";
                }
                if (modeIndicator) {
                    modeIndicator.innerText = "● Đang chỉnh: Vùng Che 1 (Đáy video)";
                    modeIndicator.style.color = "#38bdf8";
                }
                updateMask1Status();
            } else if (mode === "mask2") {
                if (tabMask2) {
                    tabMask2.style.background = "#c084fc";
                    tabMask2.style.color = "#09090b";
                    tabMask2.style.borderColor = "#9333ea";
                    tabMask2.style.fontWeight = "700";
                    tabMask2.style.boxShadow = "0 1px 4px rgba(0,0,0,0.3)";
                }
                if (maskBar2) {
                    maskBar2.style.zIndex = "30";
                    maskBar2.style.border = "2px dashed #c084fc";
                    maskBar2.style.boxShadow = "0 0 16px rgba(192, 132, 252, 0.8)";
                }
                if (modeIndicator) {
                    modeIndicator.innerText = "● Đang chỉnh: Vùng Che 2 (Tiêu đề/Logo)";
                    modeIndicator.style.color = "#c084fc";
                }
                updateMask2Status();
            } else {
                if (tabSub) {
                    tabSub.style.background = "#facc15";
                    tabSub.style.color = "#18181b";
                    tabSub.style.borderColor = "#eab308";
                    tabSub.style.fontWeight = "700";
                    tabSub.style.boxShadow = "0 1px 4px rgba(0,0,0,0.3)";
                }
                if (subBox) {
                    subBox.style.zIndex = "30";
                    subBox.style.opacity = "1";
                    subBox.style.borderColor = "#facc15";
                    subBox.style.boxShadow = "0 0 14px rgba(250, 204, 21, 0.6)";
                }
                if (modeIndicator) {
                    modeIndicator.innerText = "● Đang chỉnh: Box Chữ Vietsub (Kéo cao/thấp tùy ý)";
                    modeIndicator.style.color = "#facc15";
                }
                updateSubStatus();
            }
        }

        if (tabSub) tabSub.addEventListener("click", () => setMode("sub"));
        if (tabMask) tabMask.addEventListener("click", () => setMode("mask1"));
        if (tabMask2) tabMask2.addEventListener("click", () => setMode("mask2"));

        // Toggle Mask 2
        function setMask2State(enabled) {
            if (!maskBar2) return;
            maskBar2.style.display = enabled ? "block" : "none";
            if (tabMask2) tabMask2.style.display = enabled ? "flex" : "none";
            if (btnToggleMask2) {
                btnToggleMask2.innerText = enabled ? "❌ Tắt Vùng Che 2" : "➕ Thêm Vùng Che 2";
                btnToggleMask2.style.background = enabled ? "#dc2626" : "#8b5cf6";
                btnToggleMask2.style.borderColor = enabled ? "#b91c1c" : "#7c3aed";
            }
            const check = document.querySelector("#mask2-check input");
            if (check && check.checked !== enabled) {
                check.checked = enabled;
                check.dispatchEvent(new Event("input", { bubbles: true }));
                check.dispatchEvent(new Event("change", { bubbles: true }));
            }
            if (enabled) {
                setMode("mask2");
            } else if (currentMode === "mask2") {
                setMode("sub");
            }
        }

        if (btnToggleMask2) {
            btnToggleMask2.addEventListener("click", () => {
                const isCurrentlyOn = maskBar2 && maskBar2.style.display !== "none";
                setMask2State(!isCurrentlyOn);
            });
        }

        // Mask 1 Rendering
        function getMask1Values() {
            return {
                x: readSlider(getSliderInputs("mask-pos-x"), mask1State.x),
                y: readSlider(getSliderInputs("mask-pos-y"), mask1State.y),
                width: readSlider(getSliderInputs("mask-width"), mask1State.width),
                height: readSlider(getSliderInputs("mask-height"), mask1State.height)
            };
        }

        function renderMask1(values, syncInputs = false) {
            if (!maskBar) return;
            const rawW = Number(values.width);
            const rawH = Number(values.height);
            const rawX = Number(values.x);
            const rawY = Number(values.y);
            const width = Math.max(5, Math.min(100, Number.isFinite(rawW) ? rawW : mask1State.width));
            const height = Math.max(2, Math.min(60, Number.isFinite(rawH) ? rawH : mask1State.height));
            const x = Math.max(0, Math.min(syncInputs ? 100 - width : 100, Number.isFinite(rawX) ? rawX : mask1State.x));
            const y = Math.max(0, Math.min(syncInputs ? 100 - height : 100, Number.isFinite(rawY) ? rawY : mask1State.y));

            mask1State = { x, y, width, height };

            maskBar.style.left = `${x}%`;
            maskBar.style.top = `${y}%`;
            maskBar.style.width = `${width}%`;
            maskBar.style.height = `${height}%`;

            if (syncInputs) {
                setSliderValue(getSliderInputs("mask-pos-x"), x);
                setSliderValue(getSliderInputs("mask-pos-y"), y);
                setSliderValue(getSliderInputs("mask-width"), width);
                setSliderValue(getSliderInputs("mask-height"), height);
            }
            if (currentMode === "mask1") updateMask1Status();
        }

        // Mask 2 Rendering
        function getMask2Values() {
            return {
                x: readSlider(getSliderInputs("mask2-pos-x"), mask2State.x),
                y: readSlider(getSliderInputs("mask2-pos-y"), mask2State.y),
                width: readSlider(getSliderInputs("mask2-width"), mask2State.width),
                height: readSlider(getSliderInputs("mask2-height"), mask2State.height)
            };
        }

        function renderMask2(values, syncInputs = false) {
            if (!maskBar2) return;
            const rawW = Number(values.width);
            const rawH = Number(values.height);
            const rawX = Number(values.x);
            const rawY = Number(values.y);
            const width = Math.max(5, Math.min(100, Number.isFinite(rawW) ? rawW : mask2State.width));
            const height = Math.max(2, Math.min(60, Number.isFinite(rawH) ? rawH : mask2State.height));
            const x = Math.max(0, Math.min(syncInputs ? 100 - width : 100, Number.isFinite(rawX) ? rawX : mask2State.x));
            const y = Math.max(0, Math.min(syncInputs ? 100 - height : 100, Number.isFinite(rawY) ? rawY : mask2State.y));

            mask2State = { x, y, width, height };

            maskBar2.style.left = `${x}%`;
            maskBar2.style.top = `${y}%`;
            maskBar2.style.width = `${width}%`;
            maskBar2.style.height = `${height}%`;

            if (syncInputs) {
                setSliderValue(getSliderInputs("mask2-pos-x"), x);
                setSliderValue(getSliderInputs("mask2-pos-y"), y);
                setSliderValue(getSliderInputs("mask2-width"), width);
                setSliderValue(getSliderInputs("mask2-height"), height);
            }
            if (currentMode === "mask2") updateMask2Status();
        }

        if (btnResetMask) btnResetMask.addEventListener("click", () => {
            setMode("mask1");
            renderMask1({ x: 5, y: 80, width: 90, height: 16 }, true);
        });

        if (btnResetSub) btnResetSub.addEventListener("click", () => {
            setMode("sub");
            setSubPosition(50, 82);
        });

        // Match ASS wrapping while keeping the selected font size readable.
        const textMeasure = document.createElement("canvas").getContext("2d");
        textMeasure.font = '700 100px "Segoe UI", Arial, sans-serif';
        const subtitleText = (text) => String(text).replace(/< *\/? *[a-zA-Z][^>]*>/g, "").replace(/\{\\[^}]*\}/g, "").replace(/\\[Nn]/g, " ").replace(/\s+/g, " ").trim().normalize("NFC");
        const subtitleWidth = (text, size) => textMeasure.measureText(text).width / 100 * size - Math.max(0, [...text].length - 1) * 0.3;
        function subtitleLines(source, available, size) {
            const cleaned = String(source).replace(/< *\/? *[a-zA-Z][^>]*>/g, "").replace(/\{\\[^}]*\}/g, "").replace(/\\[Nn]/g, "\n").normalize("NFC");
            const result = [];
            for (const paragraph of cleaned.replace(/\r\n?/g, "\n").split("\n")) {
                const paragraphStart = result.length;
                const words = paragraph.trim().split(/\s+/).filter(Boolean);
                let line = "";
                for (const word of words) {
                    const candidate = line ? `${line} ${word}` : word;
                    if (subtitleWidth(candidate, size) <= available) {
                        line = candidate;
                        continue;
                    }
                    if (line) { result.push(line); line = ""; }
                    for (const char of word) {
                        if (line && subtitleWidth(line + char, size) > available) {
                            result.push(line);
                            line = "";
                        }
                        line += char;
                    }
                }
                result.push(line);
                if (result.length - paragraphStart === 2 && words.length > 1 && words.every(word => subtitleWidth(word, size) <= available)) {
                    let best = null, difference = Infinity;
                    for (let split = 1; split < words.length; split++) {
                        const pair = [words.slice(0, split).join(" "), words.slice(split).join(" ")];
                        const widths = pair.map(text => subtitleWidth(text, size));
                        const delta = Math.abs(widths[0] - widths[1]);
                        if (widths.every(width => width <= available) && delta < difference) {
                            best = pair;
                            difference = delta;
                        }
                    }
                    if (best) result.splice(paragraphStart, 2, ...best);
                }
            }
            return result;
        }
        function updateSubBox(width, fontSize, thickness) {
            const clampedWidth = Math.min(100, Math.max(1, Number(width) || 80));
            const clampedFontSize = Math.max(1, Number(fontSize) || 48);
            const outline = Math.max(0, Number(thickness) || 0);
            const scaleX = canvas.clientWidth / 1920;
            const scaleY = canvas.clientHeight / 1080;
            subBox.style.width = "fit-content";
            subBox.style.maxWidth = `${clampedWidth}%`;
            subBox.style.padding = "0";
            if (canvasSubText) {
                const sourceText = canvasSubText.dataset.rawText ?? canvasSubText.innerText;
                canvasSubText.dataset.rawText = sourceText;
                const available = 1920 * clampedWidth / 100 - 2 * (outline + 0.7);
                canvasSubText.textContent = subtitleLines(sourceText, Math.max(1, available), clampedFontSize).join("\n");
                canvasSubText.style.whiteSpace = "pre";
                canvasSubText.style.fontSize = `${clampedFontSize * scaleX}px`;
                canvasSubText.style.letterSpacing = `${-0.3 * scaleX}px`;
                // CSS stroke is centered on the path; ASS outlines extend outwards.
                canvasSubText.style.webkitTextStroke = `${2 * outline * scaleY}px #000`;
                canvasSubText.style.textShadow = `${0.7 * scaleX}px ${0.7 * scaleY}px ${0.3 * scaleY}px #0007`;
                const color = document.querySelector("#sub-color-select input");
                canvasSubText.style.color = color && color.value.includes("Vàng") ? "#ffeb14" : "#fff";
            }
        }

        // Subtitle resize handles (Width, Height, Font size)
        let resizingSubBox = null;
        subBox.addEventListener("pointerdown", (e) => {
            if (!e.target.dataset.subResize) return;
            setMode("sub");
            const rect = canvas.getBoundingClientRect();
            if (!rect.width || !rect.height) return;
            resizingSubBox = {
                mode: e.target.dataset.subResize,
                startX: e.clientX,
                startY: e.clientY,
                startWidth: readSlider(boxWidthInputs, 80),
                startFontSize: readSlider(fontSizeInputs, 48),
                canvasWidth: rect.width,
                canvasHeight: rect.height
            };
            try { subBox.setPointerCapture(e.pointerId); } catch(err) {}
            e.preventDefault();
            e.stopPropagation();
        });

        window.addEventListener("pointermove", (e) => {
            if (!resizingSubBox) return;
            const dx = ((e.clientX - resizingSubBox.startX) / resizingSubBox.canvasWidth) * 100;
            const dy = ((e.clientY - resizingSubBox.startY) / resizingSubBox.canvasHeight) * 100;
            if (resizingSubBox.mode.includes("e")) {
                const width = Math.max(20, Math.min(100, Math.round(resizingSubBox.startWidth + dx)));
                setSliderValue(boxWidthInputs, width);
            }
            if (resizingSubBox.mode.includes("s") || resizingSubBox.mode.includes("n")) {
                const deltaY = resizingSubBox.mode.includes("s") ? dy : -dy;
                const fontSize = Math.max(14, Math.min(96, Math.round(resizingSubBox.startFontSize + deltaY * 0.4)));
                setSliderValue(fontSizeInputs, fontSize);
            }
            updateSubBox(readSlider(boxWidthInputs, 80), readSlider(fontSizeInputs, 48), readSlider(boxThicknessInputs, 2.5));
        });

        window.addEventListener("pointerup", (e) => {
            if (resizingSubBox) {
                try { subBox.releasePointerCapture(e.pointerId); } catch(err) {}
                resizingSubBox = null;
            }
        });

        // Smooth Subtitle Dragging (Cao & Thấp không giật)
        let subDrag = null;
        subBox.addEventListener("mousedown", (e) => {
            if (e.target.dataset.subResize) return;
            setMode("sub");
            const rect = canvas.getBoundingClientRect();
            if (!rect.width || !rect.height) return;
            subDrag = {
                startX: e.clientX,
                startY: e.clientY,
                startXVal: readSlider(inputXs, 50),
                startYVal: readSlider(inputYs, 82),
                canvasWidth: rect.width,
                canvasHeight: rect.height
            };
            subBox.style.cursor = "grabbing";
            subBox.style.boxShadow = "0 0 20px rgba(250, 204, 21, 0.9)";
            e.preventDefault();
        });

        window.addEventListener("mousemove", (e) => {
            if (!subDrag) return;
            const dx = ((e.clientX - subDrag.startX) / subDrag.canvasWidth) * 100;
            const dy = ((e.clientY - subDrag.startY) / subDrag.canvasHeight) * 100;
            const x = Math.max(0, Math.min(100, Math.round(subDrag.startXVal + dx)));
            const y = Math.max(0, Math.min(100, Math.round(subDrag.startYVal + dy)));
            subBox.style.left = `${x}%`;
            subBox.style.top = `${y}%`;
            setSliderValue(inputXs, x);
            setSliderValue(inputYs, y);
            updateSubStatus();
        });

        window.addEventListener("mouseup", () => {
            if (subDrag) {
                subDrag = null;
                subBox.style.cursor = "grab";
                subBox.style.boxShadow = "none";
            }
        });

        // Touch support for Sub Box
        subBox.addEventListener("touchstart", (e) => {
            if (e.target.dataset.subResize || !e.touches[0]) return;
            setMode("sub");
            const rect = canvas.getBoundingClientRect();
            if (!rect.width || !rect.height) return;
            subDrag = {
                startX: e.touches[0].clientX,
                startY: e.touches[0].clientY,
                startXVal: readSlider(inputXs, 50),
                startYVal: readSlider(inputYs, 82),
                canvasWidth: rect.width,
                canvasHeight: rect.height
            };
        }, { passive: true });

        window.addEventListener("touchmove", (e) => {
            if (!subDrag || !e.touches[0]) return;
            const dx = ((e.touches[0].clientX - subDrag.startX) / subDrag.canvasWidth) * 100;
            const dy = ((e.touches[0].clientY - subDrag.startY) / subDrag.canvasHeight) * 100;
            const x = Math.max(0, Math.min(100, Math.round(subDrag.startXVal + dx)));
            const y = Math.max(0, Math.min(100, Math.round(subDrag.startYVal + dy)));
            subBox.style.left = `${x}%`;
            subBox.style.top = `${y}%`;
            setSliderValue(inputXs, x);
            setSliderValue(inputYs, y);
            updateSubStatus();
        }, { passive: true });

        window.addEventListener("touchend", () => { subDrag = null; });

        // Helper for creating 8-direction mask draggers
        function attachMaskDragHandlers(barEl, getValuesFn, renderFn, modeName, prefix) {
            if (!barEl) return;
            let maskDrag = null;

            barEl.addEventListener("pointerdown", (e) => {
                setMode(modeName);
                const rect = canvas.getBoundingClientRect();
                if (!rect.width || !rect.height) return;
                const values = getValuesFn();
                maskDrag = {
                    mode: e.target.dataset[`${prefix}Resize`] || "move",
                    startX: e.clientX,
                    startY: e.clientY,
                    rectWidth: rect.width,
                    rectHeight: rect.height,
                    x: values.x,
                    y: values.y,
                    width: values.width,
                    height: values.height
                };
                try { barEl.setPointerCapture(e.pointerId); } catch(err) {}
                e.preventDefault();
                e.stopPropagation();
            });

            window.addEventListener("pointermove", (e) => {
                if (!maskDrag) return;
                const dx = ((e.clientX - maskDrag.startX) / maskDrag.rectWidth) * 100;
                const dy = ((e.clientY - maskDrag.startY) / maskDrag.rectHeight) * 100;
                let nextX = maskDrag.x;
                let nextY = maskDrag.y;
                let nextW = maskDrag.width;
                let nextH = maskDrag.height;

                if (maskDrag.mode === "move") {
                    nextX += dx;
                    nextY += dy;
                } else {
                    if (maskDrag.mode.includes("e")) {
                        nextW = Math.max(5, maskDrag.width + dx);
                    }
                    if (maskDrag.mode.includes("w")) {
                        const newW = Math.max(5, maskDrag.width - dx);
                        nextX = maskDrag.x + (maskDrag.width - newW);
                        nextW = newW;
                    }
                    if (maskDrag.mode.includes("s")) {
                        nextH = Math.max(2, maskDrag.height + dy);
                    }
                    if (maskDrag.mode.includes("n")) {
                        const newH = Math.max(2, maskDrag.height - dy);
                        nextY = maskDrag.y + (maskDrag.height - newH);
                        nextH = newH;
                    }
                }
                renderFn({ x: nextX, y: nextY, width: nextW, height: nextH }, true);
            });

            const endDrag = (e) => {
                if (maskDrag) {
                    if (e && e.pointerId) {
                        try { barEl.releasePointerCapture(e.pointerId); } catch(err) {}
                    }
                    maskDrag = null;
                }
            };

            window.addEventListener("pointerup", endDrag);
            window.addEventListener("pointercancel", endDrag);
        }

        attachMaskDragHandlers(maskBar, getMask1Values, renderMask1, "mask1", "mask");
        attachMaskDragHandlers(maskBar2, getMask2Values, renderMask2, "mask2", "mask2");

        // Visibility sync
        function syncMaskVisibility() {
            const check1 = document.querySelector("#mask-check input");
            if (check1 && maskBar) {
                maskBar.style.display = check1.checked ? "block" : "none";
            }
            const check2 = document.querySelector("#mask2-check input");
            if (check2 && maskBar2) {
                const isChecked = check2.checked;
                maskBar2.style.display = isChecked ? "block" : "none";
                if (tabMask2) tabMask2.style.display = isChecked ? "flex" : "none";
                if (btnToggleMask2) {
                    btnToggleMask2.innerText = isChecked ? "❌ Tắt Vùng Che 2" : "➕ Thêm Vùng Che 2";
                    btnToggleMask2.style.background = isChecked ? "#dc2626" : "#8b5cf6";
                    btnToggleMask2.style.borderColor = isChecked ? "#b91c1c" : "#7c3aed";
                }
            }
        }

        // Style appearance preview
        function applyStyleToBar(barEl, badgeEl, value, defaultLabel) {
            if (!barEl) return;
            const val = String(value || "").toLowerCase();
            if (val.includes("blur") || val.includes("nhòe")) {
                barEl.style.backdropFilter = "blur(8px)";
                barEl.style.background = "transparent";
                if (badgeEl) badgeEl.innerText = `🌫️ ${defaultLabel} (BLUR)`;
            } else if (val.includes("đặc") || val.includes("100%")) {
                barEl.style.backdropFilter = "none";
                barEl.style.background = "#000000";
                if (badgeEl) badgeEl.innerText = `⬛ ${defaultLabel} (100% ĐẶC)`;
            } else if (val.includes("60%")) {
                barEl.style.backdropFilter = "none";
                barEl.style.background = "rgba(0, 0, 0, 0.60)";
                if (badgeEl) badgeEl.innerText = `⬛ ${defaultLabel} (60% MỜ)`;
            } else {
                barEl.style.backdropFilter = "none";
                barEl.style.background = "rgba(0, 0, 0, 0.85)";
                if (badgeEl) badgeEl.innerText = `⬛ ${defaultLabel} (85% MỜ)`;
            }
        }

        function updateMaskStyles(style1, style2) {
            applyStyleToBar(maskBar, maskBadge, style1, "VÙNG CHE 1");
            applyStyleToBar(maskBar2, mask2Badge, style2, "VÙNG CHE 2");
        }

        // Slider listeners
        if (inputXs.length) {
            inputXs.forEach((inputX) => inputX.addEventListener("input", (e) => {
                if (!subDrag) {
                    subBox.style.left = e.target.value + "%";
                    updateSubStatus();
                }
            }));
        }
        if (inputYs.length) {
            inputYs.forEach((inputY) => inputY.addEventListener("input", (e) => {
                if (!subDrag) {
                    subBox.style.top = e.target.value + "%";
                    updateSubStatus();
                }
            }));
        }

        boxWidthInputs.forEach((input) => input.addEventListener("input", () => {
            updateSubBox(readSlider(boxWidthInputs, 80), readSlider(fontSizeInputs, 48), readSlider(boxThicknessInputs, 2.5));
        }));
        fontSizeInputs.forEach((input) => input.addEventListener("input", () => {
            updateSubBox(readSlider(boxWidthInputs, 80), readSlider(fontSizeInputs, 48), readSlider(boxThicknessInputs, 2.5));
        }));
        boxThicknessInputs.forEach((input) => input.addEventListener("input", () => {
            updateSubBox(readSlider(boxWidthInputs, 80), readSlider(fontSizeInputs, 48), readSlider(boxThicknessInputs, 2.5));
        }));

        // Actual source clip under the existing draggable overlay.
        const clip = document.getElementById("editor-live-video");
        const play = document.getElementById("editor-play");
        const seek = document.getElementById("editor-seek");
        const clock = document.getElementById("editor-time");
        const hint = document.getElementById("editor-video-hint");
        let sourceUrl = "", scriptText = "", cues = [], lastCueText = null;
        function updateSubtitleWarning() {
            const x = readSlider(inputXs, 50);
            const width = Math.min(100, Math.max(1, readSlider(boxWidthInputs, 80)));
            const size = Math.max(1, readSlider(fontSizeInputs, 48));
            const border = 2 * (Math.max(0, readSlider(boxThicknessInputs, 2.5)) + 0.7);
            // Warn when a rendered line enters the outer 3% of either horizontal edge.
            const safeWidth = 2 * (Math.min(x, 100 - x) - 3) * 1920 / 100;
            const nearEdge = cues.filter(cue => {
                const lines = subtitleLines(cue.text, Math.max(1, 1920 * width / 100 - border), size);
                return cue.end > cue.start && lines.some(text => text && subtitleWidth(text, size) + border > safeWidth);
            });
            const numbers = nearEdge.slice(0, 8).map(cue => cue.number).join(", ");
            const remaining = nearEdge.length > 8 ? ` và ${nearEdge.length - 8} câu khác` : "";
            const message = nearEdge.length ? `Phụ đề có thể sát hoặc vượt mép ngang: câu ${numbers}${remaining}. Giảm cỡ chữ, thu hẹp khung chữ hoặc chỉnh vị trí X.` : "";
            if (subtitleWarning && subtitleWarning.textContent !== message) subtitleWarning.textContent = message;
        }
        const stamp = (value) => {
            const seconds = Math.floor(Number(value) || 0);
            return `${Math.floor(seconds / 60).toString().padStart(2, "0")}:${(seconds % 60).toString().padStart(2, "0")}`;
        };
        function resizeClip() {
            if (!clip.videoWidth || !canvas.parentElement.clientWidth) return;
            const ratio = clip.videoWidth / clip.videoHeight;
            const width = Math.min(canvas.parentElement.clientWidth, 480 * ratio);
            canvas.style.width = `${width}px`;
            canvas.style.height = `${width / ratio}px`;
            canvas.style.margin = "0 auto";
        }
        function showCurrentCue() {
            const cue = !clip.ended && cues.find(c => clip.currentTime >= c.start && clip.currentTime < c.end);
            const showSample = !scriptText.trim() && !sourceUrl;
            subBox.style.visibility = cue || showSample ? "visible" : "hidden";
            const text = cue ? cue.text : showSample ? "Đây là dòng phụ đề mẫu" : "";
            if (text !== lastCueText) {
                lastCueText = text;
                canvasSubText.dataset.rawText = text;
                updateSubBox(readSlider(boxWidthInputs, 80), readSlider(fontSizeInputs, 48), readSlider(boxThicknessInputs, 2.5));
            }
            clock.textContent = `${stamp(clip.currentTime)} / ${stamp(clip.duration)}`;
            seek.value = clip.duration ? 100 * clip.currentTime / clip.duration : 0;
        }
        function syncEditorClip() {
            if (!subDrag && !resizingSubBox) {
                subBox.style.left = `${readSlider(inputXs, 50)}%`;
                subBox.style.top = `${readSlider(inputYs, 82)}%`;
                updateSubBox(readSlider(boxWidthInputs, 80), readSlider(fontSizeInputs, 48), readSlider(boxThicknessInputs, 2.5));
            }
            const binding = document.querySelector("#editor-source-url textarea, #editor-source-url input");
            const next = binding?.value || "";
            if (next !== sourceUrl) {
                sourceUrl = next;
                if (next.startsWith("/gradio_api/file=")) { clip.src = next; clip.load(); }
                else { clip.removeAttribute("src"); clip.load(); }
                hint.textContent = "Dán link hoặc mở file để xem video tại đây.";
                hint.style.display = next ? "none" : "grid";
                play.textContent = "Phát";
            }
            const script = document.querySelector("#sub-preview-area textarea")?.value ?? scriptText;
            if (script !== scriptText) {
                scriptText = script;
                cues = [];
                // Like the export parser, use timecodes rather than blank lines as cue boundaries.
                const pattern = /(\d{1,2}):(\d{1,2}):(\d{1,2})[,.](\d{1,3})/g;
                const seconds = ([, h, m, s, fraction]) => +h * 3600 + +m * 60 + +s + Number("0." + fraction);
                let cue = null;
                let lines = [];
                function finishCue() {
                    if (!cue) return;
                    const text = lines.join("\n").trim().replace(/\n+ *\d+ *$/, "");
                    cues.push({ ...cue, number: cues.length + 1, text });
                }
                for (const line of script.replace(/\r\n?/g, "\n").split("\n")) {
                    const times = Array.from(line.matchAll(pattern));
                    if (times.length === 2) {
                        finishCue();
                        const [start, end] = times.map(seconds);
                        cue = { start, end };
                        lines = [];
                    } else if (cue) {
                        lines.push(line);
                    }
                }
                finishCue();
                showCurrentCue();
            }
            showCurrentCue();
            updateSubtitleWarning();
        }
        // timeupdate can lag behind cue boundaries; refresh on every playback frame.
        let subtitleFrame = 0;
        function stopSubtitleFrames() {
            cancelAnimationFrame(subtitleFrame);
            subtitleFrame = 0;
        }
        function refreshSubtitleFrame() {
            subtitleFrame = 0;
            showCurrentCue();
            if (!clip.paused && !clip.ended && clip.isConnected) {
                subtitleFrame = requestAnimationFrame(refreshSubtitleFrame);
            }
        }
        play.addEventListener("click", () => {
            if (!sourceUrl) return;
            if (clip.paused) clip.play().catch(() => { hint.textContent = "Không phát được clip. Hãy chọn lại video hoặc xử lý video trước."; hint.style.display = "block"; });
            else clip.pause();
        });
        clip.addEventListener("play", () => {
            play.textContent = "Dừng";
            stopSubtitleFrames();
            refreshSubtitleFrame();
        });
        clip.addEventListener("pause", () => {
            play.textContent = "Phát";
            stopSubtitleFrames();
            showCurrentCue();
        });
        clip.addEventListener("ended", () => {
            stopSubtitleFrames();
            showCurrentCue();
        });
        clip.addEventListener("emptied", () => {
            stopSubtitleFrames();
            showCurrentCue();
        });
        clip.addEventListener("timeupdate", showCurrentCue);
        clip.addEventListener("seeking", showCurrentCue);
        clip.addEventListener("seeked", showCurrentCue);
        clip.addEventListener("loadedmetadata", () => { resizeClip(); showCurrentCue(); });
        clip.addEventListener("error", () => { if (sourceUrl) { hint.textContent = "Không tải được video xem trước. Hãy chạy xử lý video để dùng bản đã nhập vào hệ thống."; hint.style.display = "block"; } });
        seek.addEventListener("input", () => { if (clip.duration) clip.currentTime = Number(seek.value) / 100 * clip.duration; });
        document.getElementById("editor-mute").addEventListener("click", (e) => {
            clip.muted = !clip.muted;
            e.target.textContent = clip.muted ? "Bật tiếng" : "Tắt tiếng";
        });
        new ResizeObserver(resizeClip).observe(canvas.parentElement);
        let updateFrame = 0;
        function scheduleEditorSync() {
            if (updateFrame) return;
            updateFrame = requestAnimationFrame(() => {
                updateFrame = 0;
                syncEditorClip();
                syncMaskVisibility();
                renderMask1(getMask1Values());
                renderMask2(getMask2Values());
            });
        }
        document.addEventListener("vini:editor-update", scheduleEditorSync);
        document.addEventListener("vini:mask-style", ({ detail }) => updateMaskStyles(...detail));
        document.addEventListener("input", (event) => {
            if (event.target.closest("#sub-preview-area, #editor-source-url, #source-options, #subtitle-style, [id^='mask-'], [id^='mask2-']")) {
                scheduleEditorSync();
            }
        });
        scheduleEditorSync();
        updateMaskStyles("", "blur");

        // Initial setup
        updateSubBox(readSlider(boxWidthInputs, 80), readSlider(fontSizeInputs, 48), readSlider(boxThicknessInputs, 2.5));
        // The editor lives in a tab: recalculate after it becomes visible.
        const canvasResizeObserver = new ResizeObserver(() => {
            if (canvas.clientWidth > 0) {
                updateSubBox(readSlider(boxWidthInputs, 80), readSlider(fontSizeInputs, 48), readSlider(boxThicknessInputs, 2.5));
                renderMask1(getMask1Values(), false);
                renderMask2(getMask2Values(), false);
            }
        });
        canvasResizeObserver.observe(canvas);
        renderMask1(getMask1Values(), false);
        renderMask2(getMask2Values(), false);
        setMode("sub");
    }

    if (document.getElementById("editor-canvas")) {
        setupSubtitleDragger();
    } else {
        const editorObserver = new MutationObserver(() => {
            if (!document.getElementById("editor-canvas")) return;
            setupSubtitleDragger();
            editorObserver.disconnect();
        });
        editorObserver.observe(document.body, { childList: true, subtree: true });
    }
}
"""

def get_clean_filepath(item) -> str:
    """Extracts a valid file path string from any Gradio payload format."""
    if not item:
        return ""
    if isinstance(item, str):
        return item.strip().strip("\"'")
    if isinstance(item, dict):
        return item.get("path") or item.get("name") or ""
    if hasattr(item, "path"):
        return str(item.path)
    if hasattr(item, "name"):
        return str(item.name)
    return str(item)


def editor_video_url(item):
    path = get_clean_filepath(item)
    if not path or is_network_path(path):
        return ""
    source = Path(path).resolve()
    if not source.is_file() or source.suffix.lower() not in VIDEO_SUFFIXES:
        return ""
    return "/gradio_api/file=" + quote(str(source), safe="")


def select_editor_source(item):
    url = editor_video_url(item)
    source = str(Path(get_clean_filepath(item)).resolve()) if url else ""
    return url, source, "", ""


def clear_temp_cache_ui(include_audio_cache=False):
    """Remove stale temporary files while preserving recent uploads and outputs."""
    with ACTIVE_LOCK:
        if ACTIVE_TASKS:
            return "Đang xử lý video; hãy đợi hoặc hủy tác vụ trước khi dọn file."
    cutoff = time.time() - 24 * 60 * 60
    removed_files = 0
    freed_bytes = 0
    errors = 0

    if not TEMP_DIR.exists():
        return "✅ Thư mục cache tạm chưa có dữ liệu cần dọn."

    # Delete only stale files; recent uploads and active processing data stay intact.
    for file_path in TEMP_DIR.rglob("*"):
        if not file_path.resolve().is_relative_to(TEMP_DIR.resolve()):
            continue
        if ("tts_cache_v2" in file_path.parts and not include_audio_cache) or not file_path.is_file():
            continue
        try:
            stat = file_path.stat()
            if stat.st_mtime < cutoff:
                file_path.unlink()
                removed_files += 1
                freed_bytes += stat.st_size
        except OSError:
            errors += 1

    # Prune empty session folders, while retaining temp and uploads directories.
    directories = sorted(
        (path for path in TEMP_DIR.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for dir_path in directories:
        if dir_path == TEMP_DIR / "uploads":
            continue
        try:
            dir_path.rmdir()
        except OSError:
            pass

    result = f"✅ Đã dọn {removed_files} file cache cũ, giải phóng {freed_bytes / (1024 * 1024):.1f} MB. Video trong thư mục output được giữ nguyên."
    if errors:
        result += f" Có {errors} file đang được sử dụng nên chưa xóa được."
    return result


def clear_temp_cache_and_inputs_ui(include_audio_cache=False):
    """Clean stale temporary data and reset every source-video input."""
    with ACTIVE_LOCK:
        if ACTIVE_TASKS:
            return ("Đang xử lý video; hãy đợi hoặc hủy tác vụ trước khi dọn file.", *(gr.skip(),) * 7)
    result = clear_temp_cache_ui(include_audio_cache)
    result += " Đã xóa lựa chọn video ở các ô đầu vào."
    return result, None, None, "", "", "", "", ""


def update_tts_key_visibility(voice_label):
    selected_voice = VOICE_CHOICES.get(voice_label, "")
    return gr.update(visible=selected_voice.startswith("google:"))


def translation_mode_hint(mode, gemini_key=''):
    if mode == 'google' or (mode == 'contextual' and not (gemini_key or '').strip()):
        return '**Bản nháp miễn phí** · Duyệt lại ý và thuật ngữ; chọn **Dịch AI** nếu cần.'
    return '**Dịch AI theo ngữ cảnh** · Đối chiếu tên riêng và số liệu trước khi xuất.'


async def preview_voice_ui(voice_label, sample_text, google_tts_api_key):
    voice = VOICE_CHOICES.get(voice_label, "")
    sample_text = (sample_text or "").strip()
    if not voice:
        raise gr.Error("Hãy chọn một giọng đọc trước khi nghe thử.")
    if not sample_text:
        raise gr.Error("Hãy nhập nội dung muốn nghe thử.")
    if voice.startswith("google:") and not (google_tts_api_key or "").strip():
        raise gr.Error("Voice Google cần Google Cloud Text-to-Speech API key để nghe thử.")

    extension = ".wav" if voice.startswith(("local:", "piper:")) else ".mp3"
    preview_path = TEMP_DIR / f"voice_preview_{uuid.uuid4().hex}{extension}"
    try:
        generated = await generate_single_clip(
            sample_text,
            voice,
            preview_path,
            google_tts_api_key=(google_tts_api_key or "").strip(),
        )
        if not generated:
            raise RuntimeError("Voice không tạo được file nghe thử.")
        return str(preview_path), gr.update(
            value="✅ Đã tạo bản nghe thử. Bấm Play ở khung âm thanh bên dưới.", visible=True
        )
    except Exception as exc:
        preview_path.unlink(missing_ok=True)
        raise gr.Error(f"Không nghe thử được giọng này: {exc}") from exc


ACTIVE_TASKS = {}
ACTIVE_LOCK = threading.Lock()


def cancellable(fn):
    import inspect
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        request = kwargs.pop('request', None)
        count = len(inspect.signature(fn).parameters)
        if len(args) > count:
            request, args = args[-1], args[:-1]
        if request is None:
            raise gr.Error('Thiếu phiên làm việc; hãy tải lại trang.')
        key = request.session_hash
        event = threading.Event()
        with ACTIVE_LOCK:
            if key in ACTIVE_TASKS:
                raise gr.Error("Đang có tác vụ chạy. Hãy hủy hoặc đợi hoàn tất.")
            ACTIVE_TASKS[key] = event
        token = cancel_event.set(event)
        status_token = begin_task(key, 'Đang bắt đầu xử lý…')
        failure = None
        try:
            return fn(*args, **kwargs)
        except BaseException as error:
            failure = error
            raise
        finally:
            end_task(status_token, error=failure, canceled=event.is_set())
            cancel_event.reset(token)
            with ACTIVE_LOCK:
                ACTIVE_TASKS.pop(key, None)
    wrapped.__signature__ = inspect.signature(fn).replace(parameters=[*inspect.signature(fn).parameters.values(),
        inspect.Parameter('request', inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None, annotation=gr.Request)])
    wrapped.__annotations__ = {**getattr(fn, '__annotations__', {}), 'request': gr.Request}
    return wrapped


def cancel_task(request: gr.Request):
    with ACTIVE_LOCK:
        event = ACTIVE_TASKS.get(request.session_hash)
        if event:
            event.set()
    if event:
        task_progress('Đang dừng bước hiện tại; kịch bản và audio đã tạo được giữ lại.', state='canceling', session=request.session_hash)
    return task_status_ui(request)


def task_status_ui(request: gr.Request):
    row = task_snapshot(request.session_hash)
    if not row:
        return '<div class="task-status" role="status">Sẵn sàng</div>'
    labels = {'running': 'Đang xử lý', 'canceling': 'Đang dừng', 'canceled': 'Đã dừng',
              'done': 'Hoàn tất', 'error': 'Có lỗi', 'attention': 'Cần xử lý'}
    fraction = row.get('fraction')
    bar = ''
    if row['state'] == 'running':
        attr = '' if fraction is None else f' value="{min(1, max(0, float(fraction))):.3f}"'
        bar = f'<progress max="1"{attr} aria-label="Tiến độ xử lý"></progress>'
    return (f'<div class="task-status is-{row["state"]}" role="status" aria-live="polite" aria-atomic="true">'
            f'<strong>{labels[row["state"]]} · {row["elapsed"]} giây</strong>'
            f'<span>{escape(row["message"])}</span>{bar}</div>')


def task_controls_ui(request: gr.Request):
    row = task_snapshot(request.session_hash)
    active = bool(row and row['state'] in {'running', 'canceling'})
    return task_status_ui(request), gr.update(visible=active)


def review_rows(content, speed, original_srt):
    try:
        cues = parse_script(content)
    except ValueError as error:
        raise gr.Error(str(error)) from None
    effective_speed = float(speed) if speed is not None and float(speed) > 0 else 1.0
    if original_srt:
        hydrate_spoken_script(cues, Path(original_srt).parent)
    return [[c['id'], c['start'], c['end'], c['text'], round(len(extract_spoken_text_from_segment(c).split()) / (3.5 * effective_speed), 2),
             round(c['end'] - c['start'], 2), effective_speed,
             'Ước tính · cần tạo audio để xác nhận'] for c in cues]


def select_review_cue(content, speed, original_srt, evt: gr.SelectData):
    if not evt.selected or not evt.row_value:
        return (gr.skip(),) * 9
    number = int(evt.row_value[0])
    return (number, *load_cue(content, number, speed, original_srt))


def change_review_cue(content, number, speed, original_srt, binding):
    if not content or not content.strip() or number is None:
        return (gr.skip(),) * 8
    try:
        require_review_cue(content, number, original_srt, binding)
    except ValueError:
        return load_cue(content, number, speed, original_srt)
    return (gr.skip(),) * 8


def load_cue(content, number, speed, original_srt):
    try:
        binding = bind_review_cue(content, number, original_srt)
    except ValueError as error:
        raise gr.Error(str(error)) from None
    cues = parse_script(content)
    index = int(number) - 1
    if not 0 <= index < len(cues):
        raise gr.Error('Số câu ngoài kịch bản.')
    if original_srt:
        apply_cue_settings(cues, Path(original_srt).parent)
    cue = cues[index]
    return (cue['text'], cue['start'], cue['end'], cue.get('speech_speed', speed),
            binding, None, None, '')


def split_script_ui(content, original_srt, monolingual=False):
    try:
        cues = parse_script(content)
        project = Path(original_srt).parent if original_srt else None
        state = read_json(project / 'project.json') if project and (project / 'project.json').exists() else {}
        bilingual = bool(state.get('bilingual'))
        if project:
            apply_cue_settings(cues, project)
        for cue in cues:
            prefix, spoken = split_review_text(cue['text'], cue['id'], project, monolingual=monolingual)
            if bilingual:
                cue.update(original_text=prefix.strip(), vietsub_text=spoken)
        divided = split_long_cues(cues, bilingual=bilingual)
        result = serialize_script(divided)
        if project:
            save_review(result, project)
            for cue in divided:
                if 'speech_speed' in cue:
                    save_cue_speed(cue, cue['speech_speed'], project)
        status = (f'Đã chia {len(cues)} câu thành {len(divided)} đoạn ngắn, giữ nguyên lời. '
                  'Mốc chia được ước tính theo số từ; hãy nghe thử để đối chiếu video.'
                  if len(divided) > len(cues) else 'Các câu đã đủ ngắn, không cần chia thêm.')
        return result, status, None, None, [], '', None, '', ''
    except Exception as error:
        raise gr.Error(str(error)) from None


def apply_cue_text(content, number, text, original_srt, binding):
    try:
        require_review_cue(content, number, original_srt, binding)
        if not text or not text.strip():
            raise ValueError('Câu áp dụng không được trống.')
        cues = parse_script(content)
        cue = cues[int(number) - 1]
        if original_srt:
            apply_cue_settings(cues, Path(original_srt).parent)
        cue['text'] = text
        result = serialize_script(cues)
        if original_srt:
            project = Path(original_srt).parent
            save_review(result, project)
            if 'speech_speed' in cue:
                save_cue_speed(cue, cue['speech_speed'], project)
        status = ('Đã lưu câu chữ vào kịch bản.' if original_srt else
                  'Đã cập nhật câu chữ trong ô kịch bản; chưa lưu vào dự án.')
        return (result, status + ' Nếu dùng giọng đọc, hãy tạo/kiểm tra lại trước khi xuất.',
                bind_review_cue(result, number, original_srt), None, None)
    except ValueError as error:
        raise gr.Error(str(error)) from None


def preview_cue(text, start, end, speed, limit, voice, key, keep, source, original_srt, number,
                content, binding, progress=gr.Progress()):
    try:
        require_review_cue(content, number, original_srt, binding)
    except ValueError as error:
        raise gr.Error(str(error)) from None
    if not source:
        raise gr.Error('Hãy nhận diện và dịch video trước.')
    if start is None or end is None or speed is None:
        raise gr.Error('Hãy nhập đầy đủ thời gian bắt đầu, kết thúc và tốc độ.')
    start_sec, end_sec, speed_val = float(start), float(end), float(speed)
    if start_sec < 0 or end_sec <= start_sec:
        raise gr.Error('Thời gian kết thúc phải lớn hơn thời gian bắt đầu.')
    if not .5 <= speed_val <= 2:
        raise gr.Error('Tốc độ nghe thử phải từ 0.5x đến 2x.')
    cue = {'id': int(number), 'text': text, 'start': start_sec, 'end': end_sec}
    if original_srt:
        hydrate_spoken_script([cue], Path(original_srt).parent)
    selected_voice = VOICE_CHOICES.get(voice)
    if not selected_voice:
        raise gr.Error('Hãy chọn một giọng đọc hợp lệ trước khi nghe thử.')
    vg = VoiceGenerator(voice=selected_voice, google_tts_api_key=key or None,
                        keep_voice=keep, progress_callback=lambda msg: progress(.5, desc=msg))
    report, _ = vg.prepare_clips([cue], get_media_duration(Path(source)), float(speed))
    row = report['segments'][0]
    if 'audio' not in row:
        raise gr.Error('; '.join(row['issues']))
    draft = {'text': text, 'start': float(start), 'end': float(end), 'speed': float(speed), 'voice': voice,
             'binding': binding}
    message = f"Thực tế: {row['duration']:.2f}s · khung câu: {float(end) - float(start):.2f}s. "
    message += '; '.join(row['issues']) or 'Đủ thời gian. Hãy nghe trước khi áp dụng.'
    return row['audio'], message, draft


def apply_cue(content, number, text, start, end, speed, limit, voice, draft, original_srt, binding):
    try:
        require_review_cue(content, number, original_srt, binding)
    except ValueError as error:
        raise gr.Error(str(error)) from None
    if start is None or end is None or speed is None:
        raise gr.Error('Hãy nhập đầy đủ thời gian bắt đầu, kết thúc và tốc độ.')
    start_sec, end_sec, speed_val = float(start), float(end), float(speed)
    if start_sec < 0 or end_sec <= start_sec:
        raise gr.Error('Thời gian kết thúc phải lớn hơn thời gian bắt đầu.')
    expected = {'text': text, 'start': start_sec, 'end': end_sec, 'speed': speed_val, 'voice': voice,
                'binding': binding}
    if draft != expected or not .5 <= speed_val <= 2:
        raise gr.Error('Hãy tạo/nghe thử đúng phương án này trước khi áp dụng.')
    cues = parse_script(content)
    index = int(number) - 1
    if not 0 <= index < len(cues):
        raise gr.Error('Số câu ngoài kịch bản.')
    cues[index].update(text=text, start=float(start), end=float(end))
    if not original_srt:
        raise gr.Error('Chưa có dự án để lưu.')
    project = Path(original_srt).parent
    save_cue_speed(cues[index], speed, project)
    result = serialize_script(cues)
    save_review(result, project)
    return (result, 'Đã áp dụng. Kiểm tra toàn bộ lời đọc để phát hiện chồng tiếng với câu khác.',
            bind_review_cue(result, number, original_srt), None)


def save_review(content, project):
    project = project_directory(project)
    if len(content) > MAX_SRT_CHARS:
        raise gr.Error("Kịch bản quá dài để lưu.")
    path = project / 'review.srt'
    if not path.resolve().is_relative_to(project):
        raise gr.Error("Tệp phụ đề phải nằm trong thư mục dự án.")
    path.write_text(content, encoding='utf-8')
    state_path = project / 'project.json'
    state = read_json(state_path) if state_path.exists() else {}
    state.update(edited_srt=str(path), stage='review')
    write_json(state_path, state)


def project_directory(path):
    if is_network_path(path):
        raise gr.Error("CueDeck chỉ mở dự án lưu trên máy.")
    project = Path(path).resolve()
    if project.name.lower() == "project.json":
        project = project.parent
    output_root = OUTPUT_DIR.resolve()
    if project == output_root or not project.is_relative_to(output_root):
        raise gr.Error("Hãy chọn một dự án bên trong thư mục output của CueDeck.")
    return project


def project_file(project, value, suffixes):
    if not isinstance(value, (str, Path)) or not value or is_network_path(value):
        return None
    path = (project / value).resolve()
    if path.is_relative_to(project) and path.suffix.lower() in suffixes and path.is_file():
        return path
    return None


def read_project(project):
    checkpoint = project_file(project, "project.json", {".json"})
    if not checkpoint:
        raise gr.Error("Không tìm thấy project.json hợp lệ trong thư mục dự án.")
    return read_json(checkpoint)


def open_project(path):
    if not path or not path.strip():
        return (gr.skip(),) * 18
    project = project_directory(path.strip())
    state = read_project(project)
    source = state.get('source')
    if not source:
        raise gr.Error("project.json thiếu đường dẫn video nguồn.")
    base = state.get('base_name', '')
    original = project_file(project, f'{base}_original.srt', {".srt"})
    edited = project_file(project, state.get('edited_srt') or f'{base}_vietsub.srt', {".srt"})
    content = ""
    if edited:
        with edited.open(encoding="utf-8") as subtitle:
            content = subtitle.read(MAX_SRT_CHARS + 1)
        if len(content) > MAX_SRT_CHARS:
            raise gr.Error("Kịch bản đã lưu quá dài để mở.")
    settings = state.get('review_settings', {})
    voice = settings.get('voice', next(iter(VOICE_CHOICES)))
    latest = project_file(project, state.get('latest'), VIDEO_SUFFIXES)
    ass = project_file(project, state.get('vietsub_ass') or (f'{base}_vietsub.ass' if base else None), {".ass"})
    return (source, str(original) if original else '', content,
            voice if voice in VOICE_CHOICES else next(iter(VOICE_CHOICES)),
            settings.get('speed', 1), settings.get('keep_voice', True),
            settings.get('encoding_gpu', True), settings.get('ducking', True),
            settings.get('voice_enabled', True),
            str(latest) if latest else None,
            '', f"Đã mở dự án · bước đã lưu: {state.get('stage', '?')}. Bản mới nhất hiển thị ở Xem video.",
            str(original) if original else None, None, str(edited) if edited else None,
            str(ass) if ass else None, settings.get('auto_fit', True), settings.get('max_speed', 2.0))


def save_review_settings(original_srt, voice, speed, keep, gpu, ducking, enabled, auto_fit=True, max_speed=2.0):
    if not original_srt:
        return
    path = project_directory(Path(original_srt).parent) / 'project.json'
    state = read_json(path) if path.exists() else {}
    state['review_settings'] = {'voice': voice, 'speed': float(speed), 'keep_voice': bool(keep),
                                'encoding_gpu': bool(gpu), 'ducking': bool(ducking), 'voice_enabled': bool(enabled),
                                'auto_fit': bool(auto_fit), 'max_speed': float(max_speed)}
    write_json(path, state)


def final_quality_report(video, original_srt=""):
    item = video[0] if isinstance(video, (list, tuple)) and video else ("" if isinstance(video, (list, tuple)) else video)
    path = get_clean_filepath(item)
    if not path:
        return '', None
    video_path = Path(path)
    report_path = video_path.with_suffix('.validation.json')
    if not report_path.exists() and original_srt:
        candidate = Path(original_srt).parent / report_path.name
        if candidate.exists():
            report_path = candidate
    if not report_path.exists():
        return 'Bản xuất cũ chưa có báo cáo kiểm tra tự động.', None
    try:
        report = read_json(report_path)
    except (OSError, ValueError):
        return 'Không đọc được báo cáo kiểm tra tự động.', None
    issues = report.get('issues', [])
    duration = float(report.get('duration', 0) or 0)
    message = '; '.join(issues) if issues else 'Đã giải mã toàn bộ · thời lượng và luồng video/âm thanh hợp lệ · không còn cảnh báo kiểm tra.'
    return f"{video_path.name} · {duration:.2f}s\n\n{message}", str(report_path)


def validate_script(content, source, original_srt, voice, key, speed, keep, auto_fit=True, max_speed=2.0, progress=gr.Progress()):
    if not source or not original_srt:
        raise gr.Error('Hãy nhận diện và dịch trước.')
    selected_voice = VOICE_CHOICES.get(voice)
    if not selected_voice:
        raise gr.Error('Hãy chọn một giọng đọc hợp lệ trước khi kiểm tra.')
    project = Path(original_srt).parent
    try:
        parsed_cues = parse_script(content)
    except ValueError as error:
        raise gr.Error(str(error)) from None
    save_review(content, project)
    cues = hydrate_spoken_script(apply_cue_settings(parsed_cues, project), project)
    duration = get_media_duration(Path(source))
    invalid = [c['id'] for c in cues if not (0 <= c['start'] < c['end'] <= duration + .001)]
    if invalid:
        return [[c['id'], c['start'], c['end'], c['text'], 0, max(0, c['end'] - c['start']), speed,
                 'Mốc thời gian không hợp lệ hoặc vượt video' if c['id'] in invalid else 'Chưa tạo audio'] for c in cues], f"Cần sửa thời gian các câu: {', '.join(map(str, invalid))}. Chưa tạo giọng."
    completed, total = 0, len(cues)

    def voice_progress(message):
        task_progress(f'{completed}/{total} câu đã kiểm tra · {message}', completed / max(1, total))
        progress((completed, total), desc=f"{completed}/{total} câu đã kiểm tra · {message}")

    def cue_checked(done, count):
        nonlocal completed
        completed = done
        voice_progress("Đang đối chiếu mốc thời gian" if done == count else "Đang kiểm tra giọng")

    vg = VoiceGenerator(selected_voice, temp_dir=project / 'work', google_tts_api_key=key or None,
                        keep_voice=keep, progress_callback=voice_progress, auto_fit=auto_fit, max_speed=max_speed)
    try:
        report, _ = vg.prepare_clips(cues, duration, float(speed), project / 'voice_validation.json', on_checked=cue_checked)
    except VoiceServiceError as error:
        message = f'{error} Chọn giọng khác tại thanh Bàn dựng, hoặc thử lại khi dịch vụ hoạt động.'
        task_progress(message, state='attention')
        rows, _ = voice_review_result(error.report)
        return rows, message
    if not report.get('ready'):
        task_progress('Giọng đọc còn đoạn cần sửa. Xem bảng kiểm tra bên dưới.', state='attention')
    return voice_review_result(report)


def default_original_volume(enable_voiceover):
    return gr.update(value=0 if enable_voiceover else 100)


def validated_video(item):
    value = get_clean_filepath(item)
    if not value or is_network_path(value):
        raise gr.Error("Hãy chọn một file video trên máy.")
    try:
        path = Path(value).resolve()
        if path.suffix.lower() not in VIDEO_SUFFIXES or not path.is_file():
            raise gr.Error("File nguồn không phải video được hỗ trợ.")
        probe(path, format_whitelist="mov,matroska,avi,mpegts,flv")
    except (OSError, ValueError, MediaError, subprocess.TimeoutExpired):
        raise gr.Error("Không đọc được luồng video hợp lệ trong file nguồn.") from None
    return path


def load_api_settings_safe():
    try:
        return load_api_settings_ui()
    except (OSError, ValueError, RuntimeError):
        return (
            "https://generativelanguage.googleapis.com/v1beta/openai/",
            "",
            "gemini-3.5-flash-lite",
            os.getenv("GEMINI_API_KEY", ""),
            "",
        )


def save_api_settings_ui(ai_base_url, ai_api_key, ai_model, gemini_api_key, google_tts_api_key):
    try:
        return save_api_settings(ai_base_url, ai_api_key, ai_model, gemini_api_key, google_tts_api_key)
    except (OSError, ValueError, RuntimeError) as exc:
        return f"⚠️ Không thể lưu cấu hình trên máy: {exc}"


def process_video_ui(
    file_upload,
    video_upload,
    path_upload,
    api_key,
    whisper_model,
    device,
    source_lang,
    bilingual,
    translation_mode,
    tiktok_wording,
    ai_base_url,
    ai_api_key,
    ai_model,
    burn_mode,
    enable_voice,
    voice_type,
    google_tts_api_key,
    original_volume_pct,
    voice_volume_pct,
    speech_speed,
    mask_enabled,
    mask_style,
    mask_x,
    mask_y,
    mask_width,
    mask_height,
    mask2_enabled,
    mask2_style,
    mask2_x,
    mask2_y,
    mask2_width,
    mask2_height,
    sub_color_choice,
    sub_font_size,
    sub_box_width,
    sub_box_thickness,
    sub_pos_x,
    sub_pos_y,
    project_path="",
    auto_fit_voice=True,
    max_voice_speed=2.0,
    progress=gr.Progress()
):
    selected_raw = None
    try:
        save_api_settings(ai_base_url, ai_api_key, ai_model, api_key, google_tts_api_key)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[Settings] Không lưu được cấu hình AI: {exc}", flush=True)
    if file_upload:
        selected_raw = file_upload
    elif video_upload:
        selected_raw = video_upload
    elif path_upload and path_upload.strip():
        selected_raw = path_upload.strip()

    resume_dir = None
    if project_path and project_path.strip():
        resume_dir = project_directory(project_path.strip())
        selected_raw = read_project(resume_dir)['source']
    if not selected_raw:
        raise gr.Error("Vui lòng chọn hoặc tải lên một file video!")

    src_path = validated_video(selected_raw)

    uploads_dir = resume_dir or (OUTPUT_DIR / vietnam_now().strftime('%Y-%m-%d') / f'project_{uuid.uuid4().hex[:10]}')
    uploads_dir.mkdir(parents=True, exist_ok=True)

    ext = src_path.suffix.lower() if src_path.suffix else ".mp4"
    local_video_path = src_path if resume_dir else uploads_dir / f"source{ext}"

    try:
        if resume_dir:
            pass
        else:
            with open(src_path, "rb") as fsrc, open(local_video_path, "wb") as fdst:
                shutil.copyfileobj(fsrc, fdst, length=32*1024*1024)
    except Exception:
        try:
            shutil.copy2(src_path, local_video_path)
        except Exception as e2:
            raise gr.Error(f"Lỗi khi đọc file video tải lên: {str(e2)}")

    video_path = local_video_path

    if not video_path.exists() or video_path.stat().st_size == 0:
        raise gr.Error("File video tải lên có kích thước 0 byte hoặc bị hỏng. Vui lòng thử lại!")

    lang = None if source_lang == "Tự động phát hiện" else source_lang

    mode_mapping = {
        "Hardsub (Khắc chữ vào video)": "hardsub",
        "Softsub (Nhúng track phụ đề vào video)": "softsub",
        "Chỉ xuất file phụ đề (.srt, .ass)": "none"
    }
    mode = mode_mapping.get(burn_mode, "hardsub")
    selected_voice = VOICE_CHOICES.get(voice_type, "vi-VN-HoaiMyNeural")

    masks_list = []
    if mask_enabled:
        masks_list.append({
            "enabled": True,
            "style": MASK_STYLE_CHOICES.get(mask_style, "black_bar"),
            "x_pos": mask_x / 100.0,
            "y_pos": mask_y / 100.0,
            "width": mask_width / 100.0,
            "height": mask_height / 100.0
        })
    if mask2_enabled:
        masks_list.append({
            "enabled": True,
            "style": MASK_STYLE_CHOICES.get(mask2_style, "blur"),
            "x_pos": mask2_x / 100.0,
            "y_pos": mask2_y / 100.0,
            "width": mask2_width / 100.0,
            "height": mask2_height / 100.0
        })
    mask_config = masks_list if masks_list else None

    sub_color = SUB_COLOR_CHOICES.get(sub_color_choice, "white")

    def progress_callback(pct, msg):
        task_progress(msg, pct)
        progress(pct, desc=msg)

    try:
        results = run_vietsub_pipeline(
            video_path=video_path,
            gemini_api_key=api_key.strip() if api_key else None,
            whisper_model=whisper_model,
            device=device,
            source_lang=lang,
            bilingual=bilingual,
            translation_mode=translation_mode,
            tiktok_wording=tiktok_wording,
            ai_base_url=ai_base_url,
            ai_api_key=ai_api_key,
            ai_model=ai_model,
            burn_mode=mode,
            enable_voiceover=enable_voice,
            voice_name=selected_voice,
            google_tts_api_key=google_tts_api_key.strip() if google_tts_api_key else None,
            original_volume=float(original_volume_pct) / 100.0,
            voice_volume=float(voice_volume_pct) / 100.0,
            speech_speed=float(speech_speed),
            mask_config=mask_config,
            sub_color=sub_color,
            sub_font_size=int(sub_font_size if sub_font_size is not None else 48),
            sub_box_width_pct=float(sub_box_width if sub_box_width is not None else 80.0),
            sub_box_padding_px=float(sub_box_thickness if sub_box_thickness is not None else 2.5),
            sub_pos_x=float(sub_pos_x if sub_pos_x is not None else 50.0),
            sub_pos_y=float(sub_pos_y if sub_pos_y is not None else 82.0),
            use_gpu=(device == "cuda"),
            progress_callback=progress_callback,
            prepare_only=True, project_dir=uploads_dir,
            auto_fit_voice=bool(auto_fit_voice), max_voice_speed=float(max_voice_speed)
        )

        save_review_settings(results.get('original_srt'), voice_type, speech_speed, True, device == 'cuda', True, enable_voice,
                             auto_fit_voice, max_voice_speed)
        srt_content = ""
        vietsub_srt = results.get("vietsub_srt")
        if vietsub_srt and Path(vietsub_srt).exists():
            with open(vietsub_srt, "r", encoding="utf-8") as f:
                srt_content = f.read()

        out_video = results.get("output_video")
        if not out_video or not Path(out_video).exists():
            out_video = None

        out_voice = results.get("voiceover_audio")
        if not out_voice or not Path(out_voice).exists():
            out_voice = None

        return (
            out_video,
            out_voice,
            results.get("vietsub_srt"),
            results.get("vietsub_ass"),
            srt_content,
            f"Đã lưu kịch bản. Mở Duyệt kịch bản để sửa và nghe từng câu trước khi xuất. Dự án: {uploads_dir}",
            results.get("original_video", str(video_path)),
            results.get("voiceover_audio", ""),
            results.get("original_srt", ""),
            results.get("original_srt")
        )
    except Exception as e:
        raise gr.Error(f"Lỗi xử lý: {str(e)}. Dự án để tiếp tục: {uploads_dir}")

def re_render_ui(
    original_video,
    edited_srt,
    voiceover_audio,
    original_srt,
    original_volume_pct,
    voice_volume_pct,
    speech_speed,
    mask_enabled,
    mask_style,
    mask_x,
    mask_y,
    mask_width,
    mask_height,
    mask2_enabled,
    mask2_style,
    mask2_x,
    mask2_y,
    mask2_width,
    mask2_height,
    sub_color_choice,
    sub_font_size,
    sub_box_width,
    sub_box_thickness,
    sub_pos_x,
    sub_pos_y,
    device,
    re_update_voice,
    voice_type,
    google_tts_api_key,
    keep_voice=True,
    encoding_gpu=True,
    ducking=True,
    preview_only=False,
    burn_mode="Hardsub (Khắc chữ vào video)",
    auto_fit_voice=True,
    max_voice_speed=2.0,
    progress=gr.Progress()
):
    original_video = str(validated_video(original_video))
    if not edited_srt or not edited_srt.strip():
        raise gr.Error("Nội dung phụ đề trong khung xem trước đang trống!")
    if len(edited_srt) > MAX_SRT_CHARS:
        raise gr.Error("Kịch bản quá dài để xuất.")

    progress(0.2, desc="Đang cập nhật vị trí và lưu phụ đề mới...")

    masks_list = []
    if mask_enabled:
        masks_list.append({
            "enabled": True,
            "style": MASK_STYLE_CHOICES.get(mask_style, "black_bar"),
            "x_pos": mask_x / 100.0,
            "y_pos": mask_y / 100.0,
            "width": mask_width / 100.0,
            "height": mask_height / 100.0
        })
    if mask2_enabled:
        masks_list.append({
            "enabled": True,
            "style": MASK_STYLE_CHOICES.get(mask2_style, "blur"),
            "x_pos": mask2_x / 100.0,
            "y_pos": mask2_y / 100.0,
            "width": mask2_width / 100.0,
            "height": mask2_height / 100.0
        })
    mask_config = masks_list if masks_list else None

    sub_color = SUB_COLOR_CHOICES.get(sub_color_choice, "white")
    selected_voice = VOICE_CHOICES.get(voice_type, "vi-VN-HoaiMyNeural")

    sub_font_size_val = int(sub_font_size if sub_font_size is not None else 48)
    sub_box_width_val = float(sub_box_width if sub_box_width is not None else 80.0)
    sub_box_thickness_val = float(sub_box_thickness if sub_box_thickness is not None else 2.5)
    sub_pos_x_val = float(sub_pos_x if sub_pos_x is not None else 50.0)
    sub_pos_y_val = float(sub_pos_y if sub_pos_y is not None else 82.0)

    save_review_settings(original_srt, voice_type, speech_speed, keep_voice, encoding_gpu, ducking, re_update_voice,
                         auto_fit_voice, max_voice_speed)
    if re_update_voice:
        progress(0.4, desc="Đang tạo lại giọng đọc mới cho khớp với kịch bản vừa sửa...")
    else:
        progress(0.5, desc=f"Đang render lại video mới tại tọa độ (X: {sub_pos_x_val}%, Y: {sub_pos_y_val}%)...")

    try:
        res = re_render_edited_video(
            source_video=original_video,
            edited_srt_content=edited_srt,
            output_prefix=Path(original_video).stem,
            original_srt=original_srt if original_srt and Path(original_srt).exists() else None,
            mask_config=mask_config,
            sub_color=sub_color,
            sub_font_size=sub_font_size_val,
            sub_box_width_pct=sub_box_width_val,
            sub_box_padding_px=sub_box_thickness_val,
            sub_pos_x=sub_pos_x_val,
            sub_pos_y=sub_pos_y_val,
            voiceover_audio=voiceover_audio if voiceover_audio and Path(voiceover_audio).exists() else None,
            update_voiceover=bool(re_update_voice),
            voice_name=selected_voice,
            google_tts_api_key=google_tts_api_key.strip() if google_tts_api_key else None,
            original_volume=float(original_volume_pct) / 100.0,
            voice_volume=float(voice_volume_pct) / 100.0,
            speech_speed=float(speech_speed),
            use_gpu=bool(encoding_gpu), keep_voice=bool(keep_voice), ducking=bool(ducking),
            progress_callback=lambda msg: (task_progress(msg), progress(.4, desc=msg)), preview_only=bool(preview_only), enable_voiceover=bool(re_update_voice),
            burn_mode={"Hardsub (Khắc chữ vào video)": "hardsub", "Softsub (Nhúng track phụ đề vào video)": "softsub"}.get(burn_mode, "none"),
            auto_fit_voice=bool(auto_fit_voice), max_voice_speed=float(max_voice_speed)
        )
        progress(1.0, desc="Hoàn tất render lại video!")

        mask_msgs = []
        if mask_enabled:
            mask_msgs.append(f"Che 1: X {int(mask_x)}%, Y {int(mask_y)}%, R {int(mask_width)}%, C {int(mask_height)}%")
        if mask2_enabled:
            mask_msgs.append(f"Che 2: X {int(mask2_x)}%, Y {int(mask2_y)}%, R {int(mask2_width)}%, C {int(mask2_height)}%")
        mask_str = f" | {', '.join(mask_msgs)}" if mask_msgs else " | Vùng che: Tắt"
        voice_msg = " | Đã cập nhật giọng đọc mới theo kịch bản" if re_update_voice else ""

        out_voice = res.get("voiceover_audio") or None
        if not out_voice or not Path(out_voice).exists():
            out_voice = None
        checked_rows, checked_status = [], 'Đã xuất video không kèm giọng đọc tiếng Việt.'
        if re_update_voice and res.get('voice_report'):
            checked_rows, checked_status = voice_review_result(read_json(res['voice_report']))

        return (
            res.get("output_video") or None,
            out_voice,
            res.get("vietsub_srt"),
            res.get("vietsub_ass"),
            f"🎉 Đã render lại video thành công! (Chữ: X {int(sub_pos_x_val)}%, Y {int(sub_pos_y_val)}%{mask_str}{voice_msg})",
            out_voice,
            res.get("original_srt") or None,
            gr.update(value=checked_rows, visible=bool(checked_rows)), checked_status, True,
        )
    except VoiceServiceError as error:
        rows, _ = voice_review_result(error.report)
        message = f'{error} Chọn giọng khác tại thanh Bàn dựng rồi kiểm tra lại.'
        task_progress(message, state='attention')
        return (gr.skip(), gr.skip(), gr.skip(), gr.skip(), message,
                gr.skip(), gr.skip(), gr.update(value=rows, visible=True), message, False)
    except VoiceTimingError as error:
        rows, message = voice_review_result(error.report)
        task_progress(message, state='attention')
        return (gr.skip(), gr.skip(), gr.skip(), gr.skip(),
                'Chưa xuất video: giọng đọc còn câu cần xử lý. Xem bảng kiểm tra ngay bên dưới.',
                gr.skip(), gr.skip(), gr.update(value=rows, visible=True), message, False)
    except Exception as e:
        raise gr.Error(f"Lỗi khi render lại: {str(e)}")


def download_choices():
    return [
        (f"{download_config.PLATFORMS[job['platform']][0]} · {job['title'] or job['url']}", job["id"])
        for job in download_store.jobs()
        if job['state'] != 'completed' or download_store.completed_video(job)
    ][:60]


def enqueue_video(text, quality):
    try:
        job_id = submit_download(text, quality)
    except ValueError as exc:
        raise gr.Error(str(exc)) from None
    return gr.update(choices=download_choices(), value=job_id), job_id


def download_feedback(message="", progress=None, error=False):
    progress_bar = ""
    if progress is not None:
        value = f' value="{progress:.0f}"' if progress else ""
        progress_bar = f'<progress max="100"{value} aria-label="Tiến độ tải video"></progress>'
    state = "is-error" if error else "is-idle" if not message else ""
    text = message or "Douyin · TikTok · YouTube · Facebook · Instagram · Bilibili"
    return f'<div class="download-status {state}"><span role="status">{escape(text)}</span>{progress_bar}</div>'


def inspect_download(job_id, path_input, file_input, video_input, project_path, original, draft):
    unchanged = (gr.skip(),) * 3
    job = download_store.get(job_id) if job_id else None
    if not job:
        return download_feedback(), gr.update(active=False), gr.update(visible=False), gr.update(visible=False), *unchanged
    path = download_store.completed_video(job)
    active = job["state"] in download_config.ACTIVE
    retryable = job["state"] in {"failed", "canceled", "waiting_auth"} or (job['state'] == 'completed' and not path)
    message = job["message"]
    workspace_open = any((path_input, file_input, video_input, project_path, original, draft))
    if path:
        message = f"Đã lưu video gốc · {path.name}"
    elif job["state"] == "completed":
        message = "Tệp đã tải không còn trên máy. Bấm Thử tải lại để tải lại cùng liên kết."
    elif active and job["progress"]:
        message = f"{message} · {job['progress']:.0f}%"
    # Load automatically only in an empty workspace. Explicit selection can replace a draft.
    if path and not workspace_open:
        source = str(path)
        return download_feedback(message), gr.update(active=False), gr.update(visible=False), gr.update(visible=False), source, editor_video_url(source), source
    can_switch = bool(path and str(path) not in (path_input, original))
    if can_switch:
        message += " · Đang giữ video mở trong trình chỉnh."
    feedback = download_feedback(message, job["progress"] if active else None, error=retryable)
    return feedback, gr.update(active=active), gr.update(visible=can_switch), gr.update(visible=retryable), *unchanged


def use_download(job_id):
    path = download_store.completed_video(download_store.get(job_id)) if job_id else None
    if not path:
        raise gr.Error("Video chưa tải xong hoặc không còn trên máy.")
    source = str(path)
    return source, editor_video_url(source), source


def retry_video(job_id):
    try:
        retry_download(job_id)
    except ValueError as exc:
        raise gr.Error(str(exc)) from None


def update_download_session(platform, cookie):
    try:
        return save_download_session(platform, cookie), ""
    except ValueError as exc:
        raise gr.Error(str(exc)) from None


# Build Gradio UI
APP_LOGO = PROJECT_ROOT / "assets" / "app-icon.svg"
APP_LOGO_SVG = APP_LOGO.read_text(encoding="utf-8")
FAVICON_VERSION = sha256(APP_LOGO_SVG.encode("utf-8")).hexdigest()[:12]

with gr.Blocks(title="CueDeck · Bàn dựng Vietsub", fill_width=True) as demo:
    gr.HTML(f"""<header class="studio-bar">
      <div class="studio-brand">
        <span class="avatar studio-mark" aria-hidden="true">{APP_LOGO_SVG}</span>
        <div><h1>CueDeck</h1><p>Bàn dựng Vietsub</p></div>
      </div>
      <span class="badge badge-pill studio-local"><span class="status-dot" aria-hidden="true"></span> Chạy trên máy</span>
    </header>""", elem_id="studio-header")

    download_timer = gr.Timer(1.5, active=False)
    tracked_download = gr.State(None)

    # State variables to persist session data for re-rendering
    original_video_state = gr.State("")
    voiceover_audio_state = gr.State("")
    original_srt_state = gr.State("")

    with gr.Row(elem_id="studio-layout"):
        with gr.Column(scale=4, min_width=320, elem_id="source-rail"):
            with gr.Column(elem_id="download-panel", elem_classes="card"):
                gr.HTML('<div class="stage-heading"><span class="badge">01</span><h2>Nguồn video</h2></div>')
                with gr.Row(elem_id="download-entry"):
                    download_link = gr.Textbox(label="Link video", placeholder="Dán link hoặc nội dung chia sẻ để tự tải…",
                                              elem_id="download-link")
                with gr.Row(elem_id="download-controls"):
                    download_quality = gr.Dropdown([("Tốt nhất", "best"), ("1080p", "1080"), ("720p", "720"), ("480p", "480")],
                                                   value="1080", label="Chất lượng", elem_id="download-quality",
                                                   min_width=0)
                    download_submit = gr.Button("Tải video", variant="primary", elem_id="download-submit", min_width=0)
                with gr.Row(elem_id="download-feedback"):
                    download_status = gr.HTML(download_feedback(), elem_id="download-status")
                    use_download_btn = gr.Button("Chuyển sang video này", visible=False, scale=0)
                    retry_download_btn = gr.Button("Thử tải lại", visible=False, scale=0)
                with gr.Accordion("Lịch sử tải và phiên truy cập", open=False):
                    with gr.Row(elem_id="download-history-controls"):
                        download_job = gr.Dropdown(label="Lịch sử tải", choices=[], scale=4)
                        refresh_downloads = gr.Button("Làm mới lịch sử", elem_id="refresh-downloads", scale=0)
                    with gr.Accordion("Phiên truy cập khi nguồn yêu cầu", open=False):
                        cookie_platform = gr.Dropdown([(name, key) for key, (name, _) in download_config.PLATFORMS.items()],
                                                      label="Nền tảng", value="douyin")
                        cookie_text = gr.Textbox(label="Cookie hoặc nội dung cookies.txt", lines=3,
                                                 info="Để trống và bấm lưu để xóa phiên của nền tảng đã chọn.")
                        cookie_save = gr.Button("Lưu phiên truy cập")
                        cookie_status = gr.Markdown()
            with gr.Column(elem_id="input-panel", elem_classes="card"):
                gr.HTML('<div class="stage-heading"><span class="badge">02</span><h2>Tạo Vietsub</h2></div>')
                gr.Markdown("Nhận diện lời thoại và tạo bản dịch nháp.", elem_classes="stage-help")
                translation_mode = gr.Dropdown(
                    label="Bộ dịch (chọn trước khi tạo)",
                    choices=[
                        ("AI tùy chọn — dịch trực tiếp bằng model bạn dán", "custom_ai"),
                        ("Google Dịch sát nguyên bản (không API key)", "google"),
                        ("Bản nháp miễn phí — cần duyệt ý", "contextual"),
                        ("Trung–Việt tự nhiên: dịch + biên tập AI (Gemini hoặc Ollama)", "quality"),
                        ("AI cục bộ hai lượt — Ollama (không API key)", "ollama"),
                    ],
                    value="contextual",
                    info="Bản nháp miễn phí cần duyệt ý. Cấu hình bộ dịch AI ở mục Thiết lập bên dưới."
                )
                start_btn = gr.Button("Tạo Vietsub để chỉnh", variant="primary", elem_id="render-action")
                status_text = gr.Markdown("", elem_id="render-status")
            with gr.Column(elem_id="source-options", elem_classes="card"):
                gr.HTML('<div class="stage-heading"><span class="badge">03</span><h2>Thiết lập</h2></div>')
                settings_section = gr.Dropdown(
                    label="Mục thiết lập",
                    choices=[
                        ("Phụ đề & Xuất nâng cao", "style"),
                        ("Vùng che (Mask 1 & 2)", "export"),
                        ("Giọng đọc & Âm lượng", "voice"),
                        ("Video & Dự án", "video"),
                        ("Dịch AI & API Key", "translation"),
                    ],
                    value="style",
                    elem_id="settings-section-select",
                    interactive=True,
                )
                with gr.Tabs(selected="style", elem_id="settings-pages") as settings_pages:
                    with gr.TabItem("Video", id="video", render_children=True):
                        video_source_mode = gr.Dropdown(
                            label="Cách chọn video",
                            choices=[
                                ("Mở file từ máy", "file"),
                                ("Tải lên & xem trước", "upload"),
                                ("Dán đường dẫn ổ cứng", "path"),
                            ],
                            value="file",
                            elem_id="video-source-mode",
                            interactive=True,
                        )
                        with gr.Tabs(selected="file", elem_id="video-source-pages") as video_source_pages:
                            with gr.TabItem("Mở file", id="file", render_children=True):
                                file_input = gr.File(
                                    label="Kéo thả hoặc bấm để chọn file video",
                                    file_types=["video", ".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts", ".flv", ".m4v"],
                                    type="filepath", height=118
                                )
                            with gr.TabItem("Xem trước", id="upload", render_children=True):
                                video_player_input = gr.Video(
                                    label="Tải lên Video (Xem trước)",
                                    sources=["upload"], height=160
                                )
                            with gr.TabItem("Đường dẫn", id="path", render_children=True):
                                path_input = gr.Textbox(
                                    label="Đường dẫn file video trên ổ cứng",
                                    placeholder="Ví dụ: D:\\Videos\\douyin_clip.mp4",
                                    info="Dán trực tiếp đường dẫn file có sẵn trên máy để không cần tải lên."
                                )
                        project_path = gr.Textbox(label="Mở/tiếp tục dự án (thư mục hoặc project.json)", info="Để trống khi bắt đầu video mới. Dự án nằm trong output/.")
                        with gr.Accordion("Nhận diện tiếng nói", open=False):
                            source_lang = gr.Dropdown(
                                label="Ngôn ngữ gốc trong video",
                                choices=["Tự động phát hiện", "zh", "en", "ja", "ko", "fr", "de", "es", "ru"],
                                value="Tự động phát hiện"
                            )
                            whisper_model = gr.Dropdown(
                                label="Mô hình Faster-Whisper",
                                choices=["tiny", "base", "small", "medium", "large-v3"],
                                value=DEFAULT_WHISPER_MODEL,
                                info="Card GTX 1650 4GB nên chọn 'small'."
                            )
                            device = gr.Radio(
                                label="Thiết bị nhận diện tiếng nói",
                                choices=["cuda", "cpu"],
                                value="cuda",
                                info="Chọn 'cuda' để tăng tốc bằng GPU NVIDIA."
                            )
                    with gr.TabItem("Phụ đề", id="style", render_children=True):
                        with gr.Group(elem_id="subtitle-style"):
                            with gr.Row():
                                sub_pos_x = gr.Number(
                                    value=50,
                                    label="Vị trí ngang X (%)",
                                    elem_id="slider-pos-x",
                                    min_width=0,
                                    info="Kéo trực tiếp trên khung xem trước."
                                )
                                sub_pos_y = gr.Number(
                                    value=82,
                                    label="Vị trí dọc Y (%)",
                                    elem_id="slider-pos-y",
                                    min_width=0,
                                    info="Kéo trực tiếp trên khung xem trước."
                                )
                            sub_color = gr.Dropdown(
                                label="Màu chữ phụ đề",
                                choices=list(SUB_COLOR_CHOICES.keys()),
                                value="Trắng điện ảnh viền đen",
                                elem_id="sub-color-select"
                            )
                            with gr.Row():
                                sub_font_size = gr.Number(
                                    label="Cỡ chữ (1080p)",
                                    minimum=14,
                                    value=48,
                                    min_width=0,
                                    elem_id="sub-font-size"
                                )
                                sub_box_width = gr.Number(
                                    label="Rộng khung (%)",
                                    minimum=25,
                                    value=80,
                                    min_width=0,
                                    elem_id="sub-box-width"
                                )
                            sub_box_thickness = gr.Number(
                                label="Độ dày viền đen (px)",
                                minimum=0,
                                value=2.5,
                                elem_id="sub-box-thickness",
                                info="Mặc định 2,5 px. Câu dài tự xuống dòng, giữ cỡ chữ đã chọn."
                            )
                        with gr.Accordion("Thiết lập xuất nâng cao", open=False):
                            burn_mode = gr.Dropdown(
                                label="Kiểu xuất phụ đề",
                                choices=[
                                    "Hardsub (Khắc chữ vào video)",
                                    "Softsub (Nhúng track phụ đề vào video)",
                                    "Chỉ xuất file phụ đề (.srt, .ass)"
                                ],
                                value="Hardsub (Khắc chữ vào video)"
                            )
                            keep_voice = gr.Checkbox(label="Giữ nguyên giọng đã chọn", value=True, info="Chỉ thử lại giọng đã chọn. Câu lỗi sẽ chặn xuất, không thay bằng im lặng.")
                            encoding_gpu = gr.Checkbox(label="Dùng GPU mã hóa video (NVENC)", value=True, info="Độc lập với GPU nhận diện. Kiểm tra mã hóa ngắn trước khi dùng.")
                            ducking = gr.Checkbox(label="Tự giảm tiếng gốc khi có thuyết minh", value=True)
                    with gr.TabItem("Vùng che", id="export", render_children=True):
                        gr.Markdown("Chỉnh vùng che trực tiếp bên cạnh khung xem trước.", elem_classes="stage-help")
                        with gr.Group():
                            gr.Markdown("#### Che phụ đề gốc (Vùng 1)")
                            mask_enabled = gr.Checkbox(
                                label="Bật dải che chữ / Làm mờ (Vùng 1)",
                                value=False,
                                elem_id="mask-check",
                                info="Che chữ tiếng Trung/Anh có sẵn trên video gốc."
                            )
                            mask_style = gr.Dropdown(
                                label="Kiểu che Vùng 1",
                                choices=list(MASK_STYLE_CHOICES.keys()),
                                value="Thanh đen mờ 85% (Khuyên dùng)",
                                elem_id="mask-style-select"
                            )
                            mask_x = gr.Slider(label="Vị trí ngang X (%)", minimum=0, maximum=100, value=5, step=1, elem_id="mask-pos-x")
                            mask_y = gr.Slider(label="Vị trí dọc Y (%)", minimum=0, maximum=100, value=80, step=1, elem_id="mask-pos-y")
                            mask_width = gr.Slider(label="Chiều rộng (%)", minimum=5, maximum=100, value=90, step=1, elem_id="mask-width")
                            mask_height = gr.Slider(label="Độ dày (%)", minimum=2, maximum=60, value=16, step=1, elem_id="mask-height")
                        with gr.Group():
                            gr.Markdown("#### Che tiêu đề / logo (Vùng 2)")
                            mask2_enabled = gr.Checkbox(
                                label="Bật Vùng Che 2",
                                value=False,
                                elem_id="mask2-check",
                                info="Che thêm logo, watermark hoặc tiêu đề ở đỉnh video."
                            )
                            mask2_style = gr.Dropdown(
                                label="Kiểu che Vùng 2",
                                choices=list(MASK_STYLE_CHOICES.keys()),
                                value="Làm mờ nhòe che chữ (Blur)",
                                elem_id="mask2-style-select"
                            )
                            mask2_x = gr.Slider(label="Vị trí ngang X (%)", minimum=0, maximum=100, value=10, step=1, elem_id="mask2-pos-x")
                            mask2_y = gr.Slider(label="Vị trí dọc Y (%)", minimum=0, maximum=100, value=6, step=1, elem_id="mask2-pos-y")
                            mask2_width = gr.Slider(label="Chiều rộng (%)", minimum=5, maximum=100, value=80, step=1, elem_id="mask2-width")
                            mask2_height = gr.Slider(label="Độ dày (%)", minimum=2, maximum=60, value=12, step=1, elem_id="mask2-height")
                    with gr.TabItem("Giọng đọc", id="voice", render_children=True):
                        with gr.Group():
                            enable_voice = gr.Checkbox(
                                label="Bật Lồng tiếng Tiếng Việt (Voiceover AI)",
                                value=False,
                                info="Khớp giọng đọc chính xác từng câu trên timeline video."
                            )
                            gr.Markdown("Voice 🆓 chạy miễn phí; VieNeu Nano chạy trên máy. Voice ☁️ dùng Google Cloud TTS.", elem_classes="stage-help")
                            google_tts_api_key = gr.Textbox(
                                label="Google Cloud TTS API key (chỉ cho voice Google)",
                                placeholder="Nhập API key Cloud TTS…",
                                type="password",
                                value=SAVED_API_SETTINGS.get("google_tts_api_key", ""),
                                visible=False,
                                info="Cần bật Cloud Text-to-Speech API và billing trong Google Cloud."
                            )
                            preview_sample_text = gr.Textbox(
                                label="Nội dung nghe thử",
                                value="Xin chào, đây là giọng đọc thử cho video của bạn.",
                                lines=2,
                            )
                            preview_voice_btn = gr.Button("🔊 Nghe thử giọng đang chọn", variant="secondary")
                            preview_voice_audio = gr.Audio(label="Nghe thử voice", type="filepath")
                            preview_voice_status = gr.Markdown(visible=False)
                            gr.Markdown("#### 🔊 Âm lượng & tốc độ khi render")
                            original_volume = gr.Slider(
                                label="Âm lượng âm thanh gốc (%)",
                                minimum=0, maximum=200, value=100, step=5,
                                info="Tắt mặc định khi bật lồng tiếng; tăng lại nếu muốn giữ nhạc nền."
                            )
                            voice_volume = gr.Slider(
                                label="Âm lượng giọng đọc (%)",
                                minimum=0, maximum=200, value=130, step=5
                            )
                            speech_speed = gr.Slider(
                                label="Tốc độ đọc cơ bản",
                                minimum=0.7, maximum=1.5, value=1.0, step=0.05
                            )
                            max_speed = gr.Slider(
                                label="Giới hạn tự tăng tốc",
                                minimum=0.5, maximum=2.0, value=2.0, step=0.05,
                                info="Chỉ tăng tốc khi cần khi bật Tự khớp tốc độ. Giữ nguyên lời và cao độ."
                            )
                    with gr.TabItem("Dịch AI", id="translation", render_children=True):
                        gr.Markdown("Chọn bộ dịch và model. Key tự lưu mã hóa trên máy.", elem_classes="stage-help")
                        with gr.Accordion("🤖 AI dịch — model & API", open=True):
                            ai_base_url = gr.Textbox(label="API Base URL (Chat Completions)",
                                placeholder="Ví dụ Ollama: http://localhost:11434/v1", value=SAVED_API_SETTINGS.get("ai_base_url", "https://generativelanguage.googleapis.com/v1beta/openai/"))
                            ai_api_key = gr.Textbox(label="API key của AI dịch", type="password",
                                placeholder="Ollama cục bộ có thể để trống", value=SAVED_API_SETTINGS.get("ai_api_key", ""))
                            ai_model = gr.Textbox(label="Tên model AI dịch",
                                placeholder="Dán tên model từ nhà cung cấp hoặc Ollama", value=SAVED_API_SETTINGS.get("ai_model", "gemini-3.5-flash-lite"))
                        with gr.Accordion("🔑 Gemini API Key", open=False):
                            api_key_input = gr.Textbox(
                                label="Google Gemini API Key",
                                placeholder="Để trống để dùng Google Dịch miễn phí.",
                                value=SAVED_API_SETTINGS.get("gemini_api_key", GEMINI_API_KEY),
                                type="password"
                            )
                        tiktok_wording = gr.Checkbox(label="Diễn đạt phù hợp TikTok khi dịch AI", value=False,
                            info="Lời thoại trung tính, giảm tục tĩu và giật gân; giữ đúng ý và cảnh báo.")
                        bilingual_checkbox = gr.Checkbox(
                            label="Phụ đề song ngữ (Tiếng gốc + Tiếng Việt)",
                            value=False
                        )
                        save_api_btn = gr.Button("💾 Lưu key & cấu hình AI trên máy")
                        api_save_status = gr.Markdown("")
        with gr.Column(scale=8, min_width=0, elem_id="result-panel", elem_classes="card"):
            with gr.Column(elem_id="workspace-controls", min_width=0):
                with gr.Row(elem_id="workspace-toolbar"):
                    gr.HTML('<div class="workbench-heading"><h2>Bàn dựng</h2><p>Chỉnh phụ đề, vùng che và giọng đọc</p></div>')
                    with gr.Row(elem_id="workspace-primary-actions", scale=0):
                        validate_btn = gr.Button("Kiểm tra giọng", variant="secondary", scale=0, min_width=136, elem_id="voice-check-action")
                        cancel_btn = gr.Button("Dừng", variant="secondary", scale=0, min_width=76, visible=False, elem_id="task-stop-action")
                        re_render_btn = gr.Button("Xuất video", variant="primary", scale=0, min_width=142, elem_id="export-action")
                with gr.Row(elem_id="workspace-voice-controls"):
                    voice_type = gr.Dropdown(label="Giọng đọc", choices=list(VOICE_CHOICES.keys()),
                                             value="🆓 Edge TTS — Nữ miền Bắc (Hoài My)", scale=3, min_width=200)
                with gr.Row(elem_id="workspace-footer"):
                    with gr.Row(elem_id="workspace-export-options", scale=3):
                        re_update_voice = gr.Checkbox(label="Lồng tiếng Việt", value=False,
                                                 elem_id="simple-voice-toggle")
                        auto_fit_voice = gr.Checkbox(label="Tự khớp tốc độ", value=True, elem_id="autofit-voice-toggle")
                        preview_only = gr.Checkbox(label="Xuất thử · 12s / 480p", value=False, elem_id="preview-option")
                    with gr.Column(scale=2, min_width=160, elem_id="workspace-status-panel"):
                        task_status = gr.HTML('<div class="task-status" role="status">Sẵn sàng</div>', elem_id="task-progress")
                task_timer = gr.Timer(1, active=True)
            re_status_text = gr.Markdown("", elem_id="export-status")
            render_ready_state = gr.State(False)
            with gr.Tabs(selected="edit", elem_id="result-pages") as result_tabs:
                with gr.TabItem("Duyệt kịch bản", id="edit", render_children=True):
                    with gr.Row(elem_id="edit-workspace"):
                        with gr.Column(scale=6, min_width=0, elem_id="preview-panel"):
                            gr.HTML('<div class="workspace-label"><h3>Khung xem trước</h3><span class="badge">VIDEO GỐC</span></div>')
                            editor_source_url = gr.Textbox(value="", elem_id="editor-source-url", elem_classes="editor-binding", show_label=False)
                            gr.HTML(VISUAL_EDITOR_HTML)
                        with gr.Column(scale=5, min_width=0, elem_id="script-panel"):
                            gr.HTML('<div class="workspace-label"><h3>Kịch bản Vietsub</h3><span class="badge">SRT</span></div>')
                            translation_hint = gr.Markdown(translation_mode_hint('contextual', SAVED_API_SETTINGS.get('gemini_api_key', GEMINI_API_KEY)), elem_id="translation-hint")
                            sub_preview = gr.TextArea(
                                label="Nội dung phụ đề SRT",
                                show_label=False,
                                lines=14,
                                max_lines=20,
                                interactive=True,
                                elem_id="sub-preview-area",
                                placeholder="Tạo Vietsub để nhận bản dịch hoặc dán SRT có sẵn…",
                                info="Đọc và sửa lời tiếng Việt tại đây. Giữ nguyên các dòng số và thời gian."
                            )
                    with gr.Accordion("Kết quả kiểm tra giọng đọc", open=False, elem_id="voice-review") as voice_review:
                        validation_status = gr.Markdown("")
                        review_table = gr.Dataframe(headers=["Câu", "Bắt đầu", "Kết thúc", "Lời đọc", "Giây đọc", "Giây cho phép", "Tốc độ dùng", "Trạng thái / Cách xử lý"], interactive=False, visible=False, max_height=280, elem_id="voice-review-table")

                with gr.TabItem("Xem video", id="preview", render_children=True):
                    video_output = gr.Video(label="Video đã xuất", elem_id="result-video", interactive=False)
                    gr.Markdown("Bạn có thể lấy SRT, ASS và âm thanh ở tab **Tải kết quả**.", elem_classes="workspace-help")
                with gr.TabItem("Tải kết quả", id="downloads", render_children=True):
                    gr.HTML('<div class="workspace-note"><span class="note-kicker">TỆP XUẤT</span><strong>Các file của bản dựng</strong><p>Tải riêng giọng đọc và phụ đề cần dùng bên dưới. Video nằm ở trang Xem video.</p></div>')
                    gr.Markdown("### Âm thanh", elem_classes="download-section")
                    voice_output = gr.Audio(label="Giọng đọc tiếng Việt · MP3")
                    gr.Markdown("### Phụ đề", elem_classes="download-section")
                    with gr.Row():
                        file_srt = gr.File(label="Tiếng Việt · SRT", height=100)
                        file_ass = gr.File(label="Bản có định dạng · ASS", height=100)
                    original_script_output = gr.File(label="Nguyên ngữ · SRT", height=90)
                    quality_status = gr.Markdown('')
                    quality_file = gr.File(label="Báo cáo kiểm tra bản xuất · JSON")
                    with gr.Group(elem_id="cleanup-panel"):
                        gr.Markdown("### Dọn file tạm quá 24 giờ\nDọn upload và file xử lý trung gian cũ. Mặc định giữ clip giọng để tiếp tục dự án; chỉ xóa cache audio khi chọn ô bên dưới. Video nguồn, kịch bản và bản xuất trong `output/` được giữ nguyên.")
                        cleanup_audio_cache = gr.Checkbox(label="Dọn cả clip giọng cache quá 24 giờ (sẽ cần tạo lại khi tiếp tục)", value=False)
                        clear_cache_btn = gr.Button("Dọn file tạm quá 24 giờ", variant="secondary", elem_id="cleanup-old-files")
                        cache_status = gr.Markdown("", elem_id="cleanup-status")

    settings_section.change(lambda section: gr.update(selected=section), inputs=[settings_section], outputs=[settings_pages], queue=False, api_visibility="private")
    video_source_mode.change(lambda mode: gr.update(selected=mode), inputs=[video_source_mode], outputs=[video_source_pages], queue=False, api_visibility="private")
    enable_voice.change(lambda enabled: gr.update(value=enabled), inputs=[enable_voice], outputs=[re_update_voice], queue=False)
    cancel_btn.click(cancel_task, outputs=[task_status], queue=False)
    task_timer.tick(task_controls_ui, outputs=[task_status, cancel_btn], queue=False, show_progress="hidden", api_visibility="private")
    translation_mode.change(translation_mode_hint, inputs=[translation_mode, api_key_input], outputs=[translation_hint], queue=False)
    api_key_input.blur(translation_mode_hint, inputs=[translation_mode, api_key_input], outputs=[translation_hint], queue=False)
    validate_btn.click(cancellable(validate_script), inputs=[sub_preview, original_video_state, original_srt_state, voice_type, google_tts_api_key, speech_speed, keep_voice, auto_fit_voice, max_speed], outputs=[review_table, validation_status], concurrency_id="editor").success(
        lambda: (gr.update(visible=True), gr.update(open=True)), outputs=[review_table, voice_review])

    sub_preview.blur(lambda text, path: save_review(text, Path(path).parent) if path and text else None, inputs=[sub_preview, original_srt_state], outputs=[])

    project_path.blur(open_project, inputs=[project_path], outputs=[original_video_state, original_srt_state,
        sub_preview, voice_type, speech_speed, keep_voice, encoding_gpu, ducking, re_update_voice,
        video_output, voiceover_audio_state, status_text, original_script_output, voice_output, file_srt, file_ass, auto_fit_voice, max_speed])
    review_settings_inputs = [original_srt_state, voice_type, speech_speed, keep_voice, encoding_gpu, ducking, re_update_voice, auto_fit_voice, max_speed]
    for setting in (voice_type, speech_speed, keep_voice, encoding_gpu, ducking, re_update_voice, auto_fit_voice, max_speed):
        setting.input(save_review_settings, inputs=review_settings_inputs, outputs=[])
    video_output.change(final_quality_report, inputs=[video_output, original_srt_state], outputs=[quality_status, quality_file])
    download_inputs = [tracked_download, path_input, file_input, video_player_input, project_path,
                       original_video_state, sub_preview]
    download_outputs = [download_status, download_timer, use_download_btn, retry_download_btn,
                        path_input, editor_source_url, original_video_state]
    download_event = {"api_visibility": "private", "concurrency_id": "download-controls"}
    status_event = {**download_event, "preprocess": False}

    def refresh_downloads_ui(current=None):
        choices = download_choices()
        job_id = current if any(value == current for _, value in choices) else (choices[0][1] if choices else None)
        return gr.update(choices=choices, value=job_id), job_id

    def load_downloads_ui():
        choices = download_choices()
        active = next((job["id"] for job in download_store.jobs()[:60] if job["state"] in download_config.ACTIVE), None)
        return gr.update(choices=choices, value=active), active

    def show_download(event):
        event.success(inspect_download, inputs=download_inputs, outputs=download_outputs, **status_event)

    show_download(demo.load(load_downloads_ui, outputs=[download_job, tracked_download], **download_event))
    show_download(refresh_downloads.click(refresh_downloads_ui, inputs=tracked_download,
                                          outputs=[download_job, tracked_download], **download_event))
    show_download(gr.on([download_link.submit, download_submit.click], enqueue_video,
                        inputs=[download_link, download_quality], outputs=[download_job, tracked_download], **download_event))
    show_download(download_job.input(lambda job_id: job_id, inputs=download_job,
                                     outputs=tracked_download, **download_event))
    show_download(retry_download_btn.click(retry_video, inputs=tracked_download, **download_event))
    download_timer.tick(inspect_download, inputs=download_inputs, outputs=download_outputs, **status_event)

    def switch_video(job_id, proceed):
        if not proceed:
            return (gr.skip(),) * 18
        source, url, original = use_download(job_id)
        feedback = download_feedback(f"Đã mở video · {Path(source).name}")
        return (source, url, original, None, None, "", "", "", "", None, None, None, None, None,
                "", "", gr.update(visible=False), feedback)

    switch_confirmed = gr.Checkbox(visible=False, value=False)
    use_download_btn.click(
        switch_video, inputs=[tracked_download, switch_confirmed],
        outputs=[path_input, editor_source_url, original_video_state, file_input, video_player_input, project_path,
                 original_srt_state, voiceover_audio_state, sub_preview, video_output, voice_output,
                 file_srt, file_ass, original_script_output, status_text, re_status_text,
                 use_download_btn, download_status],
        js="(job) => [job, window.confirm('Chuyển sang video này? Nội dung chưa lưu trong trình chỉnh có thể bị mất.')]",
        api_visibility="private", concurrency_id="editor",
    )
    cookie_save.click(update_download_session, inputs=[cookie_platform, cookie_text],
                      outputs=[cookie_status, cookie_text], **download_event)

    # Actions
    # Keep the editor on the original clip so rendered subtitles do not double up.
    for source_input, triggers in ((file_input, [file_input.upload, file_input.clear]),
                                   (video_player_input, [video_player_input.upload, video_player_input.clear]),
                                   (path_input, [path_input.change])):
        gr.on(triggers, fn=select_editor_source, inputs=[source_input], outputs=[editor_source_url, original_video_state, voiceover_audio_state, original_srt_state], queue=False, api_visibility="private")
    original_video_state.change(fn=editor_video_url, inputs=[original_video_state], outputs=[editor_source_url], queue=False, api_visibility="private")
    gr.on(
        triggers=[editor_source_url.change, sub_preview.change, mask_enabled.change, mask2_enabled.change,
                  mask_x.change, mask_y.change, mask_width.change, mask_height.change,
                  mask2_x.change, mask2_y.change, mask2_width.change, mask2_height.change,
                  sub_pos_x.change, sub_pos_y.change,
                  sub_font_size.change, sub_box_width.change, sub_box_thickness.change, sub_color.change],
        fn=None, js="() => { document.dispatchEvent(new Event('vini:editor-update')); }",
        queue=False, api_visibility="private",
    )
    gr.on(
        triggers=[mask_style.change, mask2_style.change],
        inputs=[mask_style, mask2_style], fn=None,
        js="(...detail) => { document.dispatchEvent(new CustomEvent('vini:mask-style', { detail })); }",
        queue=False, api_visibility="private",
    )

    api_settings_inputs = [ai_base_url, ai_api_key, ai_model, api_key_input, google_tts_api_key]
    demo.load(fn=load_api_settings_safe, outputs=api_settings_inputs, api_visibility="private")
    save_api_btn.click(fn=save_api_settings_ui, inputs=api_settings_inputs, outputs=[api_save_status], api_visibility="private")
    for api_field in api_settings_inputs:
        api_field.blur(fn=save_api_settings_ui, inputs=api_settings_inputs, outputs=[api_save_status], api_visibility="private")

    clear_cache_btn.click(
        fn=clear_temp_cache_and_inputs_ui,
        inputs=[cleanup_audio_cache],
        outputs=[
            cache_status,
            file_input,
            video_player_input,
            path_input,
            editor_source_url,
            original_video_state,
            voiceover_audio_state,
            original_srt_state,
        ]
    )

    voice_type.change(
        fn=update_tts_key_visibility,
        inputs=[voice_type],
        outputs=[google_tts_api_key]
    )

    preview_voice_btn.click(
        fn=preview_voice_ui,
        inputs=[voice_type, preview_sample_text, google_tts_api_key],
        outputs=[preview_voice_audio, preview_voice_status],
    )

    enable_voice.change(
        fn=default_original_volume,
        inputs=[enable_voice],
        outputs=[original_volume]
    )

    start_btn.click(
        fn=cancellable(process_video_ui),
        concurrency_id="editor",
        inputs=[
            file_input,
            video_player_input,
            path_input,
            api_key_input,
            whisper_model,
            device,
            source_lang,
            bilingual_checkbox,
            translation_mode,
            tiktok_wording,
            ai_base_url,
            ai_api_key,
            ai_model,
            burn_mode,
            enable_voice,
            voice_type,
            google_tts_api_key,
            original_volume,
            voice_volume,
            speech_speed,
            mask_enabled,
            mask_style,
            mask_x,
            mask_y,
            mask_width,
            mask_height,
            mask2_enabled,
            mask2_style,
            mask2_x,
            mask2_y,
            mask2_width,
            mask2_height,
            sub_color,
            sub_font_size,
            sub_box_width,
            sub_box_thickness,
            sub_pos_x,
            sub_pos_y,
            project_path, auto_fit_voice, max_speed
        ],
        outputs=[
            video_output,
            voice_output,
            file_srt,
            file_ass,
            sub_preview,
            status_text,
            original_video_state,
            voiceover_audio_state,
            original_srt_state,
            original_script_output
        ]
    ).success(lambda: gr.update(selected="edit"), outputs=result_tabs, api_visibility="private")

    re_render_btn.click(
        fn=cancellable(re_render_ui),
        concurrency_id="editor",
        inputs=[
            original_video_state,
            sub_preview,
            voiceover_audio_state,
            original_srt_state,
            original_volume,
            voice_volume,
            speech_speed,
            mask_enabled,
            mask_style,
            mask_x,
            mask_y,
            mask_width,
            mask_height,
            mask2_enabled,
            mask2_style,
            mask2_x,
            mask2_y,
            mask2_width,
            mask2_height,
            sub_color,
            sub_font_size,
            sub_box_width,
            sub_box_thickness,
            sub_pos_x,
            sub_pos_y,
            device,
            re_update_voice,
            voice_type,
            google_tts_api_key,
            keep_voice, encoding_gpu, ducking, preview_only, burn_mode, auto_fit_voice, max_speed
        ],
        outputs=[
            video_output,
            voice_output,
            file_srt,
            file_ass,
            re_status_text,
            voiceover_audio_state,
            original_script_output,
            review_table, validation_status, render_ready_state
        ]
    ).success(lambda ready: gr.update(selected="preview" if ready else "edit"), inputs=render_ready_state,
              outputs=result_tabs, preprocess=False, api_visibility="private").success(
                  lambda ready: gr.update(open=not ready), inputs=render_ready_state,
                  outputs=voice_review, preprocess=False, api_visibility="private")

if __name__ == "__main__":
    raw_port = (os.getenv("VINI_PORT") or "7861").strip() or "7861"
    try:
        server_port = int(raw_port)
    except ValueError:
        raise ValueError("VINI_PORT phải nằm trong khoảng 1–65535.") from None
    if not 1 <= server_port <= 65535:
        raise ValueError("VINI_PORT phải nằm trong khoảng 1–65535.")
    with run_downloader():
        demo.launch(
            server_name="127.0.0.1",
            server_port=server_port,
            inbrowser=os.getenv("VINI_OPEN_BROWSER", "1") != "0",
            share=False,
            app_kwargs={"middleware": [
                Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"]),
                Middleware(LocalRequestGuard),
            ]},
            js=DRAG_JS,
            theme=gr.themes.Soft(primary_hue="amber", neutral_hue="zinc", font=["Segoe UI", "Arial", "sans-serif"]),
            css_paths=[str(PROJECT_ROOT / "assets" / name) for name in ("vendor/tabler-components.css", "ui.css")],
            max_file_size="10gb",
            favicon_path=APP_LOGO,
            head=f'<link rel="icon" type="image/svg+xml" sizes="any" href="/favicon.ico?v={FAVICON_VERSION}">',
            allowed_paths=[str(TEMP_DIR), str(OUTPUT_DIR), str(download_config.DOWNLOADS)],
            blocked_paths=[str(download_config.DATA), str(PROJECT_ROOT / "data"), str(PROJECT_ROOT / ".env")],
        )
