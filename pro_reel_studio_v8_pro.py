import base64
import json
import logging
import math
import os
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import modal

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("procut_v8")

app = modal.App("pro-viral-reel-studio-v8-pro")

STUDIO_LAUNCH_MODE = os.environ.get("STUDIO_LAUNCH_MODE", "FREE_ALL_ACCESS").upper()

engine_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install(
        "ffmpeg",
        "fonts-dejavu-core",
        "fonts-liberation",
        "fonts-lohit-deva",
        "fonts-noto-core",
        "libraqm0",
    )
    .pip_install("faster-whisper", "pillow", "numpy", "edge-tts", "rembg", "onnxruntime-gpu")
)

web_image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install("fastapi[standard]", "python-multipart", "httpx", "edge-tts")
)

QUALITY_PROFILES: dict[str, dict[str, int]] = {
    "1080p": {"render_w": 1080, "render_h": 1920, "export_w": 1080, "export_h": 1920, "crf": 19},
    "2k": {"render_w": 1440, "render_h": 2560, "export_w": 1440, "export_h": 2560, "crf": 18},
    "4k": {"render_w": 1440, "render_h": 2560, "export_w": 2160, "export_h": 3840, "crf": 17},
}

PRESETS: dict[str, dict[str, tuple[int, int, int]]] = {
    "emerald_pro": {
        "bg": (7, 15, 14),
        "grid": (16, 36, 32),
        "primary": (16, 224, 156),
        "accent": (250, 204, 21),
        "muted": (203, 213, 225),
    },
    "cyber_dark": {
        "bg": (10, 14, 24),
        "grid": (18, 27, 46),
        "primary": (34, 211, 238),
        "accent": (250, 204, 21),
        "muted": (203, 213, 225),
    },
    "fast_hook": {
        "bg": (14, 12, 22),
        "grid": (34, 24, 48),
        "primary": (250, 204, 21),
        "accent": (34, 211, 238),
        "muted": (241, 245, 249),
    },
    "dark_mystery": {
        "bg": (8, 10, 14),
        "grid": (20, 24, 34),
        "primary": (248, 113, 113),
        "accent": (250, 204, 21),
        "muted": (203, 213, 225),
    },
}

COLOR_GRADES: dict[str, str] = {
    "none": "",
    "hdr_viral": "unsharp=5:5:0.75:5:5:0.35,eq=contrast=1.12:saturation=1.18:brightness=0.02",
    "oppenheimer": "eq=contrast=1.22:saturation=0.92:brightness=-0.02,colorbalance=rs=0.09:gs=0.02:bs=-0.08:rh=0.11:gh=0.04:bh=-0.09",
    "hollywood": "eq=contrast=1.14:saturation=1.12,colorbalance=rs=-0.05:bs=0.07:rh=0.06:bh=-0.04",
    "retro_print": "eq=contrast=1.08:saturation=0.82:brightness=0.03,colorbalance=rs=0.06:gs=0.04:bs=-0.05,noise=alls=6:allf=t+u",
    "hd_dark": "unsharp=5:5:0.9:5:5:0.4,eq=contrast=1.20:brightness=-0.05:saturation=0.95",
    "snow_blue": "eq=contrast=1.08:saturation=0.96:brightness=0.02,colorbalance=rs=-0.06:gs=0.02:bs=0.10",
    "cinematic_teal": "eq=contrast=1.08:saturation=1.06,colorbalance=rs=-0.06:gs=0.02:bs=0.08:rh=0.08:gh=0.02:bh=-0.05",
    "dark_mystery": "eq=contrast=1.15:brightness=-0.04:saturation=0.88",
    "cyber_neon": "eq=contrast=1.10:saturation=1.24,colorbalance=bs=0.09:bm=0.05",
    "natural": "eq=contrast=1.03:saturation=1.04",
}

VOICE_FX_FILTERS: dict[str, str] = {
    "none": "",
    "deep_cinema": "asetrate=48000*0.92,aresample=48000,atempo=1.087,bass=g=6:f=110",
    "spiritual_reverb": "aecho=0.8:0.88:55|110:0.35|0.22,highpass=f=90,treble=g=2",
    "podcast_crisp": "highpass=f=85,compand=attacks=0.02:decays=0.25:points=-80/-80|-30/-18|-10/-6|0/-1,treble=g=3",
    "radio_vintage": "highpass=f=350,lowpass=f=3200,acompressor=threshold=0.08:ratio=4",
    "dark_mystery": "asetrate=48000*0.88,aresample=48000,atempo=1.136,aecho=0.8:0.85:70:0.30,lowpass=f=4500",
}

VALID_TRANSITIONS = {"zoomin", "fadewhite", "wipeleft", "smoothup", "circleopen", "radial", "dissolve", "cut"}
VALID_BG_MODES = {"keep_original", "replace_motion", "subject_glow"}
VALID_SPEED_RAMPS = {"none", "velocity_beat", "slow_mo_drop", "smooth_ramp"}
VALID_LOGO_POSITIONS = {"top_right", "top_left", "bottom_right", "bottom_left"}
VALID_MOTION_MODES = {"none", "camera_pan", "cinema_zoom", "pulse", "explode", "nod"}
VALID_WIPE_MODES = {"none", "wipe_in_center", "wipe_out_center", "blink_shut", "wipe_in_heart"}
VALID_STYLE_FX = {"none", "sparkle", "blur", "pixel"}
VALID_STICKERS = {"none", "live_badge", "subscribe", "like"}
VALID_WORDS_MODES = {"all", "reveal_as_spoken", "dim_others"}
VALID_CAP_SPEEDS = {"slow": 0.34, "normal": 0.22, "fast": 0.10}
VALID_RATES = {"-10%", "-5%", "+0%", "+10%", "+15%", "+20%"}
VALID_PITCHES = {"-10Hz", "-5Hz", "+0Hz", "+5Hz"}
VALID_CAP_ANIMS = {"pop_bounce", "slide_up", "fade_smooth"}

CAPTION_STYLES: dict[str, dict[str, object]] = {
    "hormozi_pro": {"window": 3, "label": "Hormozi Viral Pop"},
    "mrbeast_impact": {"window": 3, "label": "Beast Impact Slam"},
    "solid_yellow_box": {"window": 4, "label": "Yellow Highlighter Box"},
    "solid_red_viral": {"window": 4, "label": "Red Viral Pill"},
    "solid_purple_pop": {"window": 4, "label": "Purple Creator Box"},
    "neon_cyan_glow": {"window": 4, "label": "Electric Neon Glow"},
    "karaoke_sweep": {"window": 4, "label": "Smooth Karaoke Fill"},
    "single_word_slam": {"window": 1, "label": "Single-Word Hyper Slam"},
    "kinetic_mono_pill": {"window": 5, "label": "Kinetic Mono-Line Pill"},
    "glitch_rgb_split": {"window": 3, "label": "RGB Chromatic Glitch"},
    "gradient_fire": {"window": 3, "label": "Fire Gradient Pop"},
    "underline_bar": {"window": 4, "label": "Minimal Neon Underline"},
    "newspaper_cut": {"window": 4, "label": "Newspaper Cutout Ink"},
    "cinematic_serif": {"window": 5, "label": "Documentary Minimal"},
    "clean_glass_box": {"window": 5, "label": "Frosted Dark Glass Bar"},
}

FONT_FAMILIES: dict[str, list[str]] = {
    "modern_bold": [
        "/usr/share/fonts/truetype/noto/NotoSans-Black.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ],
    "impact_heavy": [
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ],
    "editorial_serif": [
        "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    ],
    "condensed_narrow": [
        "/usr/share/fonts/truetype/liberation/LiberationSansNarrow-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ],
    "tech_mono": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
    ],
}

DEVA_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
    "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
]

GEMINI_VOICES: dict[str, str] = {
    "Charon": "en-US-ChristopherNeural",
    "Fenrir": "en-US-GuyNeural",
    "Puck": "en-US-AndrewNeural",
    "Kore": "en-US-AriaNeural",
    "Aoede": "en-US-AriaNeural",
}

VOICE_MOOD_PROMPTS: dict[str, str] = {
    "documentary_deep": "Speak in a deep, warm, authoritative Hollywood documentary narrator voice with dramatic pacing and crisp articulation.",
    "viral_energetic": "Speak with high-energy, fast-paced, captivating social media storyteller delivery that hooks listeners immediately.",
    "mystery_suspense": "Speak in a dark, gravelly, suspenseful mystery tone with deliberate pauses that build tension.",
    "calm_story": "Speak in a smooth, emotional, engaging late-night storyteller voice with natural warmth.",
}

EDGE_VOICE_CATALOG: dict[str, str] = {
    "en-US-ChristopherNeural": "en",
    "en-US-AndrewNeural": "en",
    "en-US-BrianNeural": "en",
    "en-US-GuyNeural": "en",
    "en-US-AriaNeural": "en",
    "en-GB-RyanNeural": "en",
    "hi-IN-MadhurNeural": "hi",
    "hi-IN-SwaraNeural": "hi",
}

POWER_WORDS = {
    "VIRAL", "SECRET", "TRUTH", "INSANE", "WILD", "LOCKED", "HIDDEN",
    "REAL", "STOP", "WATCH", "NEVER", "SHOCKING", "MYSTERY", "FUTURE",
    "SPACE", "BRAIN", "DANGER", "UNKNOWN", "DEAD", "KILL", "MONEY", "FREE",
}

CUBE_VERTICES = [
    (-1.0, -1.0, -1.0), (1.0, -1.0, -1.0), (1.0, 1.0, -1.0), (-1.0, 1.0, -1.0),
    (-1.0, -1.0, 1.0), (1.0, -1.0, 1.0), (1.0, 1.0, 1.0), (-1.0, 1.0, 1.0),
]

CUBE_EDGES = [
    (0, 1), (1, 2), (2, 3), (3, 0),
    (4, 5), (5, 6), (6, 7), (7, 4),
    (0, 4), (1, 5), (2, 6), (3, 7),
]


@dataclass(frozen=True)
class ClipSpec:
    data: bytes
    ext: str
    trim_start: float = 0.0
    trim_end: float = 0.0


def clamp_float(val: float, low: float, high: float) -> float:
    return max(low, min(high, float(val)))


def run_ffmpeg_safe(cmd: list[str], timeout_sec: int = 240) -> bool:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        if res.returncode != 0:
            logger.warning("FFmpeg non-zero exit (%s): %s", res.returncode, res.stderr[-240:])
        return res.returncode == 0
    except subprocess.TimeoutExpired:
        logger.error("FFmpeg command timed out after %ss", timeout_sec)
        return False


def has_nvenc_support() -> bool:
    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return "h264_nvenc" in res.stdout
    except Exception:
        return False


def parse_hex_color(hex_str: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    cleaned = hex_str.strip().lstrip("#")
    if len(cleaned) == 6:
        try:
            return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
        except ValueError:
            return default
    return default


def get_theme(preset_name: str) -> dict[str, tuple[int, int, int]]:
    return PRESETS.get(preset_name, PRESETS["emerald_pro"])


def contains_devanagari(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097f" for ch in text)


@lru_cache(maxsize=192)
def load_font(size: int, family: str = "modern_bold", devanagari: bool = False):
    from PIL import ImageFont

    safe_size = max(14, int(size))
    if devanagari:
        for p in DEVA_FONT_CANDIDATES:
            if Path(p).exists():
                return ImageFont.truetype(p, size=safe_size)

    candidates = FONT_FAMILIES.get(family, FONT_FAMILIES["modern_bold"])
    for p in candidates:
        if Path(p).exists():
            return ImageFont.truetype(p, size=safe_size)
    return ImageFont.load_default()


def fit_font(draw, text: str, max_width: int, max_size: int, min_size: int = 22, family: str = "modern_bold"):
    use_deva = contains_devanagari(text)
    size = max(min_size, int(max_size))
    while size >= min_size:
        font = load_font(size, family=family, devanagari=use_deva)
        box = draw.textbbox((0, 0), text, font=font)
        if (box[2] - box[0]) <= max_width:
            return font
        size -= 2
    return load_font(min_size, family=family, devanagari=use_deva)


def build_adjust_filter(
    brightness: float,
    contrast: float,
    saturation: float,
    gamma: float,
    sharpness: float,
    clarity: float,
    temp: float,
    highlights: float,
    shadows: float,
    grain: int,
    denoise: bool,
) -> str:
    b = clamp_float(brightness, -0.35, 0.35)
    c = clamp_float(contrast, 0.60, 1.80)
    s = clamp_float(saturation, 0.0, 2.20)
    g = clamp_float(gamma, 0.60, 1.80)
    sh = clamp_float(sharpness, 0.0, 2.50)
    cl = clamp_float(clarity, 0.0, 1.50)
    tp = clamp_float(temp, -0.50, 0.50)
    hi = clamp_float(highlights, -0.50, 0.50)
    sw = clamp_float(shadows, -0.50, 0.50)
    gr = max(0, min(25, int(grain)))

    parts: list[str] = []
    if denoise:
        parts.append("hqdn3d=1.5:1.5:6:6")
    if abs(b) > 0.005 or abs(c - 1.0) > 0.005 or abs(s - 1.0) > 0.005 or abs(g - 1.0) > 0.005:
        parts.append(f"eq=brightness={b:.3f}:contrast={c:.3f}:saturation={s:.3f}:gamma={g:.3f}")
    if abs(tp) > 0.005 or abs(hi) > 0.005 or abs(sw) > 0.005:
        rs = clamp_float(sw * 0.35 + tp * 0.25, -0.85, 0.85)
        gs = clamp_float(sw * 0.35, -0.85, 0.85)
        bs = clamp_float(sw * 0.35 - tp * 0.25, -0.85, 0.85)
        rm = clamp_float(tp * 0.30, -0.85, 0.85)
        bm = clamp_float(-tp * 0.30, -0.85, 0.85)
        rh = clamp_float(hi * 0.35 + tp * 0.18, -0.85, 0.85)
        gh = clamp_float(hi * 0.35, -0.85, 0.85)
        bh = clamp_float(hi * 0.35 - tp * 0.18, -0.85, 0.85)
        parts.append(
            f"colorbalance=rs={rs:.3f}:gs={gs:.3f}:bs={bs:.3f}:"
            f"rm={rm:.3f}:gm=0.000:bm={bm:.3f}:"
            f"rh={rh:.3f}:gh={gh:.3f}:bh={bh:.3f}"
        )
    if sh > 0.05:
        parts.append(f"unsharp=5:5:{sh:.2f}:5:5:{sh * 0.45:.2f}")
    if cl > 0.05:
        parts.append(f"unsharp=9:9:{cl:.2f}:9:9:0.00")
    if gr >= 1:
        parts.append(f"noise=alls={gr}:allf=t+u")
    return ",".join(parts)


def probe_duration(path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        capture_output=True,
        text=True,
    )
    try:
        val = float(res.stdout.strip())
        return val if math.isfinite(val) and val > 0.1 else 0.0
    except ValueError:
        return 0.0


def has_audio_stream(path: Path) -> bool:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path),
        ],
        capture_output=True,
        text=True,
    )
    return "audio" in res.stdout.lower()


def create_silent_audio(path: Path, seconds: float) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"anullsrc=r=48000:cl=stereo:d={max(0.5, seconds):.3f}",
            "-c:a", "pcm_s16le", str(path),
        ],
        check=True,
    )


def create_fallback_audio(path: Path, seconds: float = 6.0) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"sine=frequency=220:duration={seconds:.3f}",
            "-af", "volume=0.14", "-ar", "48000", "-ac", "2", str(path),
        ],
        check=True,
    )


def apply_voice_fx(src_audio: Path, out_audio: Path, fx_name: str = "none") -> Path:
    af = VOICE_FX_FILTERS.get(fx_name, "")
    if not af:
        return src_audio
    ok = run_ffmpeg_safe(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(src_audio),
            "-af", f"aresample=48000,{af},alimiter=limit=0.95",
            "-c:a", "pcm_s16le", str(out_audio),
        ]
    )
    return out_audio if (ok and out_audio.exists() and out_audio.stat().st_size > 1024) else src_audio


def generate_edge_voiceover(text: str, voice: str, rate: str, pitch: str, out_mp3: Path) -> bool:
    safe_voice = voice if voice in EDGE_VOICE_CATALOG else "en-US-ChristopherNeural"
    safe_rate = rate if rate in VALID_RATES else "+10%"
    safe_pitch = pitch if pitch in VALID_PITCHES else "+0Hz"
    clean_text = " ".join(text.strip().split())[:2400]
    if not clean_text:
        return False
    res = subprocess.run(
        [
            "edge-tts", "--voice", safe_voice, f"--rate={safe_rate}",
            f"--pitch={safe_pitch}", "--text", clean_text, "--write-media", str(out_mp3),
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    return res.returncode == 0 and out_mp3.exists() and out_mp3.stat().st_size > 1024


def generate_gemini_voiceover(text: str, gemini_voice: str, mood_key: str, api_key: str, out_mp3: Path) -> bool:
    key = api_key.strip() or os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return False
    safe_voice = gemini_voice if gemini_voice in GEMINI_VOICES else "Charon"
    mood_inst = VOICE_MOOD_PROMPTS.get(mood_key, VOICE_MOOD_PROMPTS["documentary_deep"])
    clean_text = " ".join(text.strip().split())[:2400]
    if not clean_text:
        return False

    directed_prompt = f"{mood_inst}\n\nRead this exact narration script naturally:\n{clean_text}"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent?key={key}"
    payload = {
        "contents": [{"parts": [{"text": directed_prompt}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": safe_voice}}},
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        parts = body["candidates"][0]["content"]["parts"]
        inline_data = next((p["inlineData"] for p in parts if "inlineData" in p), None)
        if not inline_data or "data" not in inline_data:
            return False
        raw_bytes = base64.b64decode(inline_data["data"])
        mime = str(inline_data.get("mimeType", "")).lower()
        if len(raw_bytes) < 512:
            return False
        raw_file = out_mp3.with_suffix(".gemini_raw")
        raw_file.write_bytes(raw_bytes)
        if "pcm" in mime or "l16" in mime:
            conv_cmd = [
                "ffmpeg", "-y", "-v", "error", "-f", "s16le", "-ar", "24000", "-ac", "1",
                "-i", str(raw_file), "-c:a", "libmp3lame", "-b:a", "192k", str(out_mp3),
            ]
        else:
            conv_cmd = [
                "ffmpeg", "-y", "-v", "error", "-i", str(raw_file),
                "-c:a", "libmp3lame", "-b:a", "192k", str(out_mp3),
            ]
        ok = run_ffmpeg_safe(conv_cmd)
        raw_file.unlink(missing_ok=True)
        return ok and out_mp3.exists() and out_mp3.stat().st_size > 1024
    except (urllib.error.URLError, KeyError, IndexError, ValueError, OSError):
        return False


def synthesize_studio_voice(
    text: str,
    voice_engine: str,
    gemini_voice: str,
    voice_mood: str,
    gemini_key: str,
    edge_voice: str,
    voice_rate: str,
    voice_pitch: str,
    out_mp3: Path,
) -> tuple[bool, str, str | None]:
    lang_hint = "hi" if contains_devanagari(text) else None
    if voice_engine == "gemini":
        if generate_gemini_voiceover(text, gemini_voice, voice_mood, gemini_key, out_mp3):
            return True, f"Gemini ({gemini_voice})", lang_hint
        fb_edge = "hi-IN-MadhurNeural" if contains_devanagari(text) else GEMINI_VOICES.get(gemini_voice, "en-US-ChristopherNeural")
        if generate_edge_voiceover(text, fb_edge, voice_rate, voice_pitch, out_mp3):
            return True, f"Neural Fallback ({fb_edge})", lang_hint
        return False, "failed", None
    if generate_edge_voiceover(text, edge_voice, voice_rate, voice_pitch, out_mp3):
        return True, edge_voice, EDGE_VOICE_CATALOG.get(edge_voice) or lang_hint
    return False, "failed", None


def parse_custom_captions(raw_json: str) -> list[tuple[float, float, str]]:
    if not raw_json or not raw_json.strip():
        return []
    try:
        items = json.loads(raw_json)
        if not isinstance(items, list):
            return []
        events: list[tuple[float, float, str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            word = str(item.get("word", "")).strip()
            if not word:
                continue
            start = max(0.0, float(item.get("start", 0.0)))
            end = max(start + 0.05, float(item.get("end", start + 0.3)))
            events.append((start, end, word.upper()))
        events.sort(key=lambda x: x[0])
        return events
    except (ValueError, TypeError):
        return []


def apply_speed_ramp(
    src_video: Path,
    out_video: Path,
    duration: float,
    ramp_mode: str = "none",
    fps: int = 30,
) -> tuple[Path, float]:
    if ramp_mode not in VALID_SPEED_RAMPS or ramp_mode == "none" or duration < 2.4:
        return src_video, duration
    t1 = round(duration * 0.32, 3)
    t2 = round(duration * 0.68, 3)
    if ramp_mode == "velocity_beat":
        s1, s2, s3 = 1.45, 0.55, 1.20
    elif ramp_mode == "slow_mo_drop":
        s1, s2, s3 = 1.0, 0.50, 1.0
    else:
        s1, s2, s3 = 1.35, 0.75, 1.15

    vf = (
        f"[0:v]split=3[v1][v2][v3];"
        f"[v1]trim=0:{t1},setpts=(PTS-STARTPTS)/{s1}[a];"
        f"[v2]trim={t1}:{t2},setpts=(PTS-STARTPTS)/{s2}[b];"
        f"[v3]trim={t2},setpts=(PTS-STARTPTS)/{s3}[c];"
        f"[a][b][c]concat=n=3:v=1:a=0,fps={fps},format=yuv420p[vout]"
    )
    ok = run_ffmpeg_safe(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(src_video),
            "-filter_complex", vf, "-map", "[vout]", "-an",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", str(out_video),
        ]
    )
    if not ok or not out_video.exists():
        return src_video, duration
    new_dur = probe_duration(out_video)
    return out_video, (new_dur if new_dur > 0.5 else duration)


def merge_multi_clips(
    clip_entries: list[tuple[Path, float, float]],
    work_dir: Path,
    fps: int,
    width: int,
    height: int,
    transition: str,
    color_grade: str,
    adjust_vf: str,
) -> tuple[Path, Path | None, list[float], float]:
    grade_vf = COLOR_GRADES.get(color_grade, COLOR_GRADES["hdr_viral"])
    safe_trans = transition if transition in VALID_TRANSITIONS else "zoomin"
    norm_videos: list[Path] = []
    norm_audios: list[Path] = []
    durs: list[float] = []
    any_audio = False

    for i, (src, trim_s, trim_e) in enumerate(clip_entries):
        raw_d = probe_duration(src)
        if raw_d < 0.25:
            continue
        safe_s = max(0.0, min(raw_d - 0.25, float(trim_s)))
        safe_e = float(trim_e) if (trim_e > safe_s + 0.25 and trim_e <= raw_d) else raw_d
        trim_args: list[str] = []
        if safe_s > 0.05:
            trim_args.extend(["-ss", f"{safe_s:.3f}"])
        if safe_e < raw_d - 0.05:
            trim_args.extend(["-to", f"{safe_e:.3f}"])

        nv = work_dir / f"norm_v_{i}.mp4"
        vf_chain = [
            f"fps={fps}",
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos",
            f"crop={width}:{height}",
        ]
        if grade_vf:
            vf_chain.append(grade_vf)
        if adjust_vf:
            vf_chain.append(adjust_vf)
        vf_chain.append("setsar=1,format=yuv420p")

        ok = run_ffmpeg_safe(
            [
                "ffmpeg", "-y", "-v", "error", *trim_args, "-i", str(src),
                "-vf", ",".join(vf_chain), "-an",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", str(nv),
            ]
        )
        if not ok:
            fallback_vf = f"fps={fps},scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,format=yuv420p"
            ok = run_ffmpeg_safe(
                [
                    "ffmpeg", "-y", "-v", "error", *trim_args, "-i", str(src),
                    "-vf", fallback_vf, "-an",
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "17", str(nv),
                ]
            )
            if not ok:
                continue

        nd = probe_duration(nv)
        if nd < 0.25:
            continue

        na = work_dir / f"norm_a_{i}.wav"
        if has_audio_stream(src):
            ok_a = run_ffmpeg_safe(
                [
                    "ffmpeg", "-y", "-v", "error", *trim_args, "-i", str(src),
                    "-vn", "-ar", "48000", "-ac", "2", "-t", f"{nd:.3f}",
                    "-c:a", "pcm_s16le", str(na),
                ]
            )
            if ok_a:
                any_audio = True
            else:
                create_silent_audio(na, nd)
        else:
            create_silent_audio(na, nd)

        norm_videos.append(nv)
        norm_audios.append(na)
        durs.append(nd)

    if not norm_videos:
        raise RuntimeError("No valid video clips found to merge.")

    merged_video = work_dir / "merged_clips.mp4"
    merged_audio = work_dir / "merged_clip_audio.wav" if any_audio else None
    transition_times: list[float] = []

    if len(norm_videos) == 1:
        return norm_videos[0], (norm_audios[0] if any_audio else None), transition_times, durs[0]

    min_clip_dur = min(durs)
    trans_dur = min(0.45, min_clip_dur * 0.35)
    use_xfade = safe_trans != "cut" and trans_dur >= 0.12

    v_cmd = ["ffmpeg", "-y", "-v", "error"]
    for nv in norm_videos:
        v_cmd.extend(["-i", str(nv)])

    v_filters: list[str] = []
    for i in range(len(norm_videos)):
        v_filters.append(f"[{i}:v]setpts=PTS-STARTPTS,fps={fps},settb=AVTB,format=yuv420p[v{i}]")

    if use_xfade:
        accum = durs[0]
        prev = "[v0]"
        for i in range(1, len(norm_videos)):
            offset = max(0.0, accum - trans_dur)
            out_lbl = f"[vx{i}]" if i < len(norm_videos) - 1 else "[vout]"
            v_filters.append(
                f"{prev}[v{i}]xfade=transition={safe_trans}:duration={trans_dur:.3f}:offset={offset:.3f}{out_lbl}"
            )
            transition_times.append(offset)
            accum = accum + durs[i] - trans_dur
            prev = out_lbl
        total_dur = accum
    else:
        accum = durs[0]
        for i in range(1, len(norm_videos)):
            transition_times.append(accum)
            accum += durs[i]
        concat_inputs = "".join(f"[v{i}]" for i in range(len(norm_videos)))
        v_filters.append(f"{concat_inputs}concat=n={len(norm_videos)}:v=1:a=0[vout]")
        total_dur = accum

    v_cmd.extend(
        [
            "-filter_complex", ";".join(v_filters), "-map", "[vout]",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
            "-pix_fmt", "yuv420p", str(merged_video),
        ]
    )
    if not run_ffmpeg_safe(v_cmd):
        concat_cmd = ["ffmpeg", "-y", "-v", "error"]
        for nv in norm_videos:
            concat_cmd.extend(["-i", str(nv)])
        c_in = "".join(f"[{i}:v]" for i in range(len(norm_videos)))
        concat_cmd.extend(
            [
                "-filter_complex", f"{c_in}concat=n={len(norm_videos)}:v=1:a=0[vout]",
                "-map", "[vout]", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
                "-pix_fmt", "yuv420p", str(merged_video),
            ]
        )
        subprocess.run(concat_cmd, check=True)
        use_xfade = False
        total_dur = sum(durs)

    if merged_audio is not None:
        a_cmd = ["ffmpeg", "-y", "-v", "error"]
        for na in norm_audios:
            a_cmd.extend(["-i", str(na)])
        a_filters: list[str] = []
        if use_xfade:
            prev_a = "[0:a]"
            for i in range(1, len(norm_audios)):
                out_a = f"[ax{i}]" if i < len(norm_audios) - 1 else "[aout]"
                a_filters.append(f"{prev_a}[{i}:a]acrossfade=d={trans_dur:.3f}:c1=tri:c2=tri{out_a}")
                prev_a = out_a
        else:
            a_inputs = "".join(f"[{i}:a]" for i in range(len(norm_audios)))
            a_filters.append(f"{a_inputs}concat=n={len(norm_audios)}:v=0:a=1[aout]")
        a_cmd.extend(["-filter_complex", ";".join(a_filters), "-map", "[aout]", "-c:a", "pcm_s16le", str(merged_audio)])
        if not run_ffmpeg_safe(a_cmd):
            merged_audio = norm_audios[0]

    return merged_video, merged_audio, transition_times, total_dur


def build_transition_sfx_wav(out_path: Path, duration: float, hit_times: list[float]) -> None:
    import numpy as np

    sr = 48000
    total_samples = max(sr, int(math.ceil(duration * sr)))
    buf = np.zeros(total_samples, dtype=np.float32)

    all_hits = [0.05] + [t for t in hit_times if 0.25 < t < duration - 0.15]
    if len(all_hits) == 1 and duration > 3.5:
        step_t = 3.0
        while step_t < duration - 0.5:
            all_hits.append(step_t)
            step_t += 3.0

    rng = np.random.default_rng(42)
    kernel = np.hanning(19).astype(np.float32)
    kernel /= float(np.sum(kernel))

    for hit_t in all_hits:
        whoosh_len = int(0.34 * sr)
        w_start = max(0, int((hit_t - 0.20) * sr))
        w_end = min(total_samples, w_start + whoosh_len)
        seg_w = w_end - w_start
        if seg_w > 32:
            raw_noise = rng.normal(0.0, 0.35, seg_w).astype(np.float32)
            smooth_noise = np.convolve(raw_noise, kernel, mode="same")
            env_w = np.sin(np.linspace(0.0, math.pi, seg_w, dtype=np.float32)) ** 1.6
            buf[w_start:w_end] += smooth_noise * env_w * 0.55

        drop_len = int(0.32 * sr)
        d_start = max(0, int(hit_t * sr))
        d_end = min(total_samples, d_start + drop_len)
        seg_d = d_end - d_start
        if seg_d > 32:
            t_arr = np.linspace(0.0, seg_d / sr, seg_d, dtype=np.float32)
            freqs = 135.0 * np.exp(-t_arr * 4.2) + 42.0
            phase = 2.0 * math.pi * np.cumsum(freqs) / sr
            env_d = np.exp(-t_arr * 8.5) * np.minimum(1.0, t_arr / 0.012)
            buf[d_start:d_end] += np.sin(phase) * env_d * 0.65

    buf = np.clip(buf, -0.9, 0.9)
    pcm = (buf * 32767.0).astype(np.int16)
    stereo = np.column_stack((pcm, pcm)).ravel()

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())


def compute_audio_energy_curve(audio_path: Path, work_dir: Path, fps: int, total_frames: int) -> list[float]:
    import numpy as np

    pcm_path = work_dir / "energy_mono.raw"
    sample_rate = 16000
    ok = run_ffmpeg_safe(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(audio_path),
            "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", str(pcm_path),
        ]
    )
    if not ok or not pcm_path.exists():
        return [0.2] * total_frames

    samples = np.fromfile(pcm_path, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return [0.2] * total_frames

    peak = max(1.0, float(np.max(np.abs(samples))))
    norm = np.abs(samples) / peak
    win_len = max(1, sample_rate // fps)
    curve: list[float] = []

    for idx in range(total_frames):
        start = idx * win_len
        end = min(norm.size, start + win_len)
        if start >= norm.size:
            curve.append(0.0)
        else:
            curve.append(max(0.0, min(1.0, float(np.mean(norm[start:end])) * 2.2)))

    return curve


def create_vignette_mask(width: int, height: int, strength: float):
    import numpy as np
    from PIL import Image

    st = clamp_float(strength, 0.0, 1.0)
    if st <= 0.01:
        return None
    sw, sh = width // 4, height // 4
    yy, xx = np.ogrid[:sh, :sw]
    cx, cy = sw / 2.0, sh / 2.0
    dist = np.sqrt(((xx - cx) / cx) ** 2 + ((yy - cy) / cy) ** 2)
    alpha = np.clip((dist - 0.58) * 1.45, 0.0, 1.0) * (st * 0.85)
    mask_small = Image.fromarray((alpha * 255).astype(np.uint8), mode="L")
    return mask_small.resize((width, height), Image.Resampling.BILINEAR)


def extract_subject_alpha(rembg_session, raw_img, target_w: int, target_h: int):
    import numpy as np
    from PIL import Image, ImageFilter

    if rembg_session is None:
        return None
    try:
        mw, mh = max(180, target_w // 3), max(320, target_h // 3)
        rgba_small = rembg_session(raw_img.resize((mw, mh), Image.Resampling.BILINEAR))
        if rgba_small.mode != "RGBA":
            rgba_small = rgba_small.convert("RGBA")
        alpha_small = rgba_small.split()[3]
        arr_s = np.array(alpha_small, dtype=np.uint8)
        fg_ratio = float(np.mean(arr_s > 96))
        if fg_ratio < 0.025 or fg_ratio > 0.94:
            return None
        return alpha_small.filter(ImageFilter.GaussianBlur(radius=2.0)).resize((target_w, target_h), Image.Resampling.BILINEAR)
    except Exception:
        return None


def composite_subject_with_rim(base_img, raw_img, alpha_mask, rim_color, rim_enabled: bool, width: int):
    from PIL import Image, ImageDraw, ImageFilter

    if alpha_mask is None:
        return base_img
    sf = width / 1080.0
    out = base_img.copy()
    if rim_enabled:
        rim_layer = Image.new("RGBA", out.size, (*rim_color, 0))
        ImageDraw.Draw(rim_layer).bitmap((0, 0), alpha_mask, fill=(*rim_color, 210))
        rim_blur = rim_layer.filter(ImageFilter.GaussianBlur(radius=max(2, int(6 * sf))))
        out = Image.alpha_composite(out.convert("RGBA"), rim_blur).convert("RGB")
    fg_rgba = raw_img.convert("RGBA")
    fg_rgba.putalpha(alpha_mask)
    return Image.alpha_composite(out.convert("RGBA"), fg_rgba).convert("RGB")


def apply_edits_motion_fx(img, t: float, duration: float, energy: float, motion_mode: str = "none"):
    from PIL import Image

    if motion_mode not in VALID_MOTION_MODES or motion_mode == "none":
        return img
    w, h = img.size
    prog = clamp_float(t / max(0.1, duration), 0.0, 1.0)
    zoom, dx, dy = 1.0, 0, 0

    if motion_mode == "camera_pan":
        zoom, dx = 1.12, int((prog - 0.5) * w * 0.10)
    elif motion_mode == "cinema_zoom":
        zoom = 1.0 + 0.16 * prog
    elif motion_mode == "pulse":
        zoom = 1.0 + 0.06 * abs(math.sin(t * 4.5)) + energy * 0.05
    elif motion_mode == "explode":
        burst = max(0.0, 1.0 - (t % 2.0) / 0.35)
        zoom = 1.0 + (burst ** 2) * 0.22
    elif motion_mode == "nod":
        zoom, dy = 1.08, int(math.sin(t * 5.2) * h * 0.025)

    if zoom <= 1.002 and dx == 0 and dy == 0:
        return img
    cw, ch = max(64, int(w / zoom)), max(64, int(h / zoom))
    left = max(0, min(w - cw, (w - cw) // 2 + dx))
    top = max(0, min(h - ch, (h - ch) // 2 + dy))
    return img.crop((left, top, left + cw, top + ch)).resize((w, h), Image.Resampling.BILINEAR)


def apply_in_out_wipe(img, t: float, duration: float, wipe_mode: str = "none"):
    from PIL import Image, ImageDraw

    if wipe_mode not in VALID_WIPE_MODES or wipe_mode == "none":
        return img
    w, h = img.size
    in_dur, out_dur = 0.65, 0.65

    if wipe_mode == "wipe_in_center" and t < in_dur:
        p = clamp_float(t / in_dur, 0.0, 1.0)
        mask = Image.new("L", (w, h), 0)
        half_w = int((w * 0.5) * p)
        ImageDraw.Draw(mask).rectangle((w // 2 - half_w, 0, w // 2 + half_w, h), fill=255)
        return Image.composite(img, Image.new("RGB", (w, h), (0, 0, 0)), mask)

    if wipe_mode == "wipe_out_center" and (duration - t) < out_dur:
        p = clamp_float((duration - t) / out_dur, 0.0, 1.0)
        mask = Image.new("L", (w, h), 0)
        half_w = int((w * 0.5) * p)
        ImageDraw.Draw(mask).rectangle((w // 2 - half_w, 0, w // 2 + half_w, h), fill=255)
        return Image.composite(img, Image.new("RGB", (w, h), (0, 0, 0)), mask)

    if wipe_mode == "blink_shut" and (duration - t) < out_dur:
        p = clamp_float((duration - t) / out_dur, 0.0, 1.0)
        mask = Image.new("L", (w, h), 0)
        half_h = int((h * 0.5) * p)
        ImageDraw.Draw(mask).rectangle((0, h // 2 - half_h, w, h // 2 + half_h), fill=255)
        return Image.composite(img, Image.new("RGB", (w, h), (0, 0, 0)), mask)

    if wipe_mode == "wipe_in_heart" and t < in_dur:
        p = clamp_float(t / in_dur, 0.02, 1.0)
        mask = Image.new("L", (w, h), 0)
        scale = p * max(w, h) * 0.042
        pts = [
            (
                w // 2 + (16 * (math.sin(math.radians(deg)) ** 3)) * scale,
                h // 2 - (13 * math.cos(math.radians(deg)) - 5 * math.cos(math.radians(2 * deg)) - 2 * math.cos(math.radians(3 * deg)) - math.cos(math.radians(4 * deg))) * scale,
            )
            for deg in range(0, 360, 8)
        ]
        ImageDraw.Draw(mask).polygon(pts, fill=255)
        return Image.composite(img, Image.new("RGB", (w, h), (0, 0, 0)), mask)

    return img


def apply_visual_style_fx(img, t: float, style_fx: str = "none"):
    from PIL import Image, ImageDraw, ImageFilter

    if style_fx not in VALID_STYLE_FX or style_fx == "none":
        return img
    w, h = img.size
    sf = w / 1080.0

    if style_fx == "blur":
        return img.filter(ImageFilter.GaussianBlur(radius=max(2, int(6 * sf))))
    if style_fx == "pixel":
        pw, ph = max(32, int(w / (18 * sf))), max(56, int(h / (18 * sf)))
        return img.resize((pw, ph), Image.Resampling.NEAREST).resize((w, h), Image.Resampling.NEAREST)
    if style_fx == "sparkle":
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        for i in range(18):
            sx = int(((i * 197 + 83) % 940 + 70) * sf)
            sy = int(((i * 313 + 120) % 1680 + 100) * sf)
            twinkle = abs(math.sin(t * 3.8 + i * 1.1))
            if twinkle > 0.35:
                r = int((8 + 16 * twinkle) * sf)
                a = int(230 * twinkle)
                od.line((sx - r, sy, sx + r, sy), fill=(255, 250, 210, a), width=max(1, int(3 * sf)))
                od.line((sx, sy - r, sx, sy + r), fill=(255, 250, 210, a), width=max(1, int(3 * sf)))
                cr = max(2, int(4 * sf))
                od.ellipse((sx - cr, sy - cr, sx + cr, sy + cr), fill=(255, 255, 255, a))
        return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    return img


def draw_audio_spectrum(draw, t: float, energy: float, width: int, height: int, theme: dict[str, tuple[int, int, int]]) -> None:
    sf = width / 1080.0
    bars = 24
    bar_w, gap = max(4, int(14 * sf)), max(4, int(12 * sf))
    total_w = bars * bar_w + (bars - 1) * gap
    start_x = (width - total_w) // 2
    base_y = height - int(155 * sf)
    for i in range(bars):
        wave_v = abs(math.sin(t * 7.5 + i * 0.55)) * 0.65 + 0.35
        center_bias = 1.0 - abs(i - (bars - 1) / 2.0) / (bars / 2.0) * 0.45
        bh = int(max(8 * sf, (16 + 78 * energy * wave_v * center_bias) * sf))
        x = start_x + i * (bar_w + gap)
        draw.rounded_rectangle((x, base_y - bh, x + bar_w, base_y), radius=bar_w // 2, fill=theme["accent"] if i % 3 == 0 else theme["primary"])


def draw_viral_sticker(img, sticker_type: str, t: float, duration: float) -> None:
    from PIL import Image, ImageDraw

    if sticker_type not in VALID_STICKERS or sticker_type == "none":
        return
    w, h = img.size
    sf = w / 1080.0
    bounce = 1.0 + 0.08 * math.sin(t * 8.0)
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    font = load_font(int(34 * sf * bounce), family="modern_bold", devanagari=False)

    if sticker_type == "live_badge":
        x1, y1, bw, bh = int(52 * sf), int(72 * sf), int(170 * sf), int(62 * sf)
        od.rounded_rectangle((x1, y1, x1 + bw, y1 + bh), radius=int(14 * sf), fill=(220, 38, 38, 235))
        dr = int(10 * sf)
        od.ellipse((x1 + int(22 * sf), y1 + bh // 2 - dr, x1 + int(22 * sf) + dr * 2, y1 + bh // 2 + dr), fill=(255, 255, 255, 255))
        od.text((x1 + int(56 * sf), y1 + int(12 * sf)), "LIVE", font=load_font(int(32 * sf)), fill=(255, 255, 255, 255))
        img.paste(overlay, (0, 0), overlay)
        return

    if (duration - t) > 3.2 and sticker_type in ("subscribe", "like"):
        return

    txt = "SUBSCRIBE" if sticker_type == "subscribe" else "LIKE & SAVE"
    fill_col = (239, 68, 68, 245) if sticker_type == "subscribe" else (14, 165, 233, 240)
    box = od.textbbox((0, 0), txt, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    px, py = int(34 * sf), int(18 * sf)
    x1, y1 = (w - (tw + px * 2)) // 2, h - int(360 * sf)
    od.rounded_rectangle((x1, y1, x1 + tw + px * 2, y1 + th + py * 2), radius=int(20 * sf), fill=fill_col)
    od.text((x1 + px, y1 + py - box[1]), txt, font=font, fill=(255, 255, 255, 255))
    img.paste(overlay, (0, 0), overlay)


def apply_camera_fx(img, t: float, energy: float, hit_times: list[float], enable_zoom: bool, enable_shake: bool, enable_rgb: bool, vignette_mask, black_frame):
    import numpy as np
    from PIL import Image

    width, height = img.size
    sf = width / 1080.0
    hit_boost = 0.0
    for ht in hit_times:
        delta = t - ht
        if 0.0 <= delta < 0.28:
            hit_boost = max(hit_boost, (1.0 - delta / 0.28) ** 2)

    zoom = 1.0 + (hit_boost * 0.14 + max(0.0, energy - 0.45) * 0.05 if enable_zoom else 0.0)
    dx, dy = 0, 0
    if enable_shake:
        shake_strength = (hit_boost * 18.0 + max(0.0, energy - 0.58) * 16.0) * sf
        if shake_strength > 1.2:
            dx = int(math.sin(t * 62.0) * shake_strength)
            dy = int(math.cos(t * 49.0) * shake_strength)

    if zoom > 1.003 or dx != 0 or dy != 0:
        eff_zoom = max(zoom, 1.04 if (dx != 0 or dy != 0) else 1.0)
        cw, ch = max(64, int(width / eff_zoom)), max(64, int(height / eff_zoom))
        left = max(0, min(width - cw, (width - cw) // 2 + dx))
        top = max(0, min(height - ch, (height - ch) // 2 + dy))
        img = img.crop((left, top, left + cw, top + ch)).resize((width, height), Image.Resampling.BILINEAR)

    if enable_rgb and (hit_boost > 0.25 or energy > 0.78):
        shift = max(2, int((4 + hit_boost * 12) * sf))
        arr = np.array(img, dtype=np.uint8)
        out = arr.copy()
        out[:, shift:, 0] = arr[:, :-shift, 0]
        out[:, :-shift, 2] = arr[:, shift:, 2]
        img = Image.fromarray(out, mode="RGB")

    if vignette_mask is not None and black_frame is not None:
        img = Image.composite(black_frame, img, vignette_mask)

    return img, hit_boost


def apply_motion_blur(current_img, prev_img, energy: float, hit_boost: float, enabled: bool):
    from PIL import Image

    if not enabled or prev_img is None:
        return current_img
    strength = clamp_float(hit_boost * 0.42 + max(0.0, energy - 0.55) * 0.35, 0.0, 0.45)
    return Image.blend(current_img, prev_img, alpha=strength) if strength >= 0.06 else current_img


def draw_flight_map_card(img, origin: str, destination: str, t: float, width: int, height: int, accent, primary) -> None:
    from PIL import Image, ImageDraw

    if t > 4.0:
        return
    sf = width / 1080.0
    card_w, card_h = int(880 * sf), int(320 * sf)
    card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)

    cd.rounded_rectangle((int(8 * sf), int(8 * sf), card_w - int(8 * sf), card_h - int(8 * sf)), radius=int(22 * sf), fill=(10, 18, 30, 232), outline=(*primary, 210), width=max(2, int(3 * sf)))
    grid_step = max(24, int(48 * sf))
    for gx in range(int(24 * sf), card_w - int(24 * sf), grid_step):
        cd.line((gx, int(20 * sf), gx, card_h - int(20 * sf)), fill=(30, 48, 68, 95), width=1)
    for gy in range(int(24 * sf), card_h - int(24 * sf), grid_step):
        cd.line((int(20 * sf), gy, card_w - int(20 * sf), gy), fill=(30, 48, 68, 95), width=1)

    p0, p1, p2 = (int(130 * sf), int(220 * sf)), (card_w // 2, int(52 * sf)), (card_w - int(130 * sf), int(185 * sf))
    prog = clamp_float((t - 0.25) / 3.1, 0.0, 1.0)
    steps = 44
    pts = [((1 - i / steps) ** 2 * p0[0] + 2 * (1 - i / steps) * (i / steps) * p1[0] + (i / steps) ** 2 * p2[0], (1 - i / steps) ** 2 * p0[1] + 2 * (1 - i / steps) * (i / steps) * p1[1] + (i / steps) ** 2 * p2[1]) for i in range(steps + 1)]

    max_step = int(prog * steps)
    for i in range(0, max_step, 2):
        if i + 1 < len(pts):
            cd.line((pts[i], pts[i + 1]), fill=(*accent, 235), width=max(2, int(5 * sf)))

    pin_r = max(6, int(11 * sf))
    cd.ellipse((p0[0] - pin_r, p0[1] - pin_r, p0[0] + pin_r, p0[1] + pin_r), fill=(*primary, 255))
    cd.ellipse((p2[0] - pin_r, p2[1] - pin_r, p2[0] + pin_r, p2[1] + pin_r), fill=(*accent, 255))

    cur_idx = min(steps, max(1, max_step))
    px, py = pts[cur_idx]
    prev_x, prev_y = pts[cur_idx - 1]
    ang = math.atan2(py - prev_y, px - prev_x)
    size = 18 * sf
    cd.polygon(
        [(px + math.cos(ang) * size, py + math.sin(ang) * size), (px + math.cos(ang + 2.45) * size, py + math.sin(ang + 2.45) * size), (px + math.cos(ang - 2.45) * size, py + math.sin(ang - 2.45) * size)],
        fill=(255, 255, 255, 255),
        outline=(*accent, 255),
    )

    label_font = load_font(int(26 * sf), family="modern_bold", devanagari=False)
    cd.text((p0[0] - int(45 * sf), p0[1] + int(18 * sf)), (origin or "NEW DELHI").strip().upper()[:18], font=label_font, fill=(241, 245, 249, 255))
    cd.text((p2[0] - int(95 * sf), p2[1] + int(18 * sf)), (destination or "MOSCOW").strip().upper()[:18], font=label_font, fill=(*accent, 255))
    img.paste(card, ((width - card_w) // 2, int(height * 0.22)), card)


def prepare_watermark_layer(logo_path: Path | None, width: int, opacity: float, scale_ratio: float = 0.14):
    from PIL import Image

    if logo_path is None or not logo_path.exists():
        return None
    try:
        logo = Image.open(logo_path).convert("RGBA")
        target_w = max(48, int(width * clamp_float(scale_ratio, 0.06, 0.28)))
        target_h = max(24, int(logo.height * (target_w / max(1, logo.width))))
        logo = logo.resize((target_w, target_h), Image.Resampling.LANCZOS)
        logo.putalpha(logo.split()[3].point(lambda p: int(p * clamp_float(opacity, 0.1, 1.0))))
        return logo
    except Exception:
        return None


def paste_watermark(img, logo_rgba, position: str) -> None:
    if logo_rgba is None:
        return
    w, h = img.size
    lw, lh = logo_rgba.size
    margin = int(w * 0.045)
    safe_pos = position if position in VALID_LOGO_POSITIONS else "top_right"
    pos_map = {
        "top_left": (margin, margin),
        "bottom_left": (margin, h - lh - int(h * 0.12)),
        "bottom_right": (w - lw - margin, h - lh - int(h * 0.12)),
        "top_right": (w - lw - margin, margin),
    }
    img.paste(logo_rgba, pos_map[safe_pos], logo_rgba)


def draw_grid_background(draw, t: float, width: int, height: int, theme: dict[str, tuple[int, int, int]]) -> None:
    sf = width / 1080.0
    step, lw = max(40, int(120 * sf)), max(1, int(2 * sf))
    shift = int((t * 32 * sf) % step)
    for x in range(0, width + 1, step):
        draw.line((x, 0, x, height), fill=theme["grid"], width=lw)
    for y in range(-step + shift, height + step, step):
        draw.line((0, y, width, y), fill=theme["grid"], width=lw)


def draw_newspaper_cut_card(img, headline: str, t: float, width: int, height: int) -> None:
    from PIL import Image, ImageDraw

    if t > 3.2:
        return
    sf = width / 1080.0
    text = (headline or "BREAKING MYSTERY REPORT").strip().upper()
    card_w, card_h = int(860 * sf), int(280 * sf)
    card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)

    cd.rounded_rectangle((int(8 * sf), int(8 * sf), card_w - int(8 * sf), card_h - int(8 * sf)), radius=int(12 * sf), fill=(242, 234, 214, 244), outline=(42, 36, 30, 230), width=max(2, int(4 * sf)))
    cd.line((int(32 * sf), int(58 * sf), card_w - int(32 * sf), int(58 * sf)), fill=(42, 36, 30, 210), width=max(2, int(3 * sf)))
    cd.line((int(32 * sf), int(68 * sf), card_w - int(32 * sf), int(68 * sf)), fill=(42, 36, 30, 150), width=max(1, int(2 * sf)))
    cd.text((int(36 * sf), int(24 * sf)), "SPECIAL ARCHIVE EDITION", font=load_font(int(22 * sf), family="editorial_serif"), fill=(65, 58, 50, 230))

    h_font = fit_font(cd, text, card_w - int(90 * sf), int(54 * sf), int(26 * sf), family="editorial_serif")
    hb = cd.textbbox((0, 0), text, font=h_font)
    tw, th = hb[2] - hb[0], hb[3] - hb[1]
    tx, ty = (card_w - tw) // 2, int(118 * sf)

    swipe = clamp_float((t - 0.35) / 0.85, 0.0, 1.0)
    if swipe > 0.02:
        cd.rectangle((tx - int(12 * sf), ty - int(6 * sf), tx - int(12 * sf) + int((tw + int(24 * sf)) * swipe), ty + th + int(14 * sf)), fill=(250, 204, 21, 190))

    cd.text((tx - hb[0], ty - hb[1]), text, font=h_font, fill=(22, 20, 18, 255))
    for row in range(2):
        ly = int((212 + row * 22) * sf)
        cd.rectangle((int(36 * sf), ly, card_w - int((36 + row * 120) * sf), ly + int(10 * sf)), fill=(90, 82, 72, 95))

    ease = 1.0 - (1.0 - clamp_float(t / 0.35, 0.0, 1.0)) ** 3
    scale_anim = 0.86 + 0.14 * ease
    sw, sh = max(64, int(card_w * scale_anim)), max(64, int(card_h * scale_anim))
    card_scaled = card.resize((sw, sh), Image.Resampling.BILINEAR)
    img.paste(card_scaled, ((width - sw) // 2, int(height * 0.24)), card_scaled)


def draw_3d_effect(img, draw, fx_mode: str, t: float, energy: float, width: int, height: int, theme, hook_text: str, flight_origin: str, flight_dest: str) -> None:
    if fx_mode == "none":
        return
    if fx_mode == "newspaper_headline":
        draw_newspaper_cut_card(img, hook_text, t, width, height)
        return
    if fx_mode == "flight_map":
        draw_flight_map_card(img, flight_origin, flight_dest, t, width, height, theme["accent"], theme["primary"])
        return

    sf = width / 1080.0
    cx, cy = width // 2, int(height // 2 - 165 * sf)

    if fx_mode == "3d_tunnel":
        for i in range(8):
            depth = ((i / 8.0) + (t * 0.48)) % 1.0
            scale = (45 + (depth ** 2.1) * 440 + energy * 24) * sf
            rot = t * 0.55 + depth * 0.9
            pts = [(int(cx + scale * math.cos(rot + c * math.pi / 2.0 + math.pi / 4.0)), int(cy + scale * math.sin(rot + c * math.pi / 2.0 + math.pi / 4.0))) for c in range(4)]
            draw.polygon(pts, outline=theme["primary"] if depth > 0.55 else theme["grid"], width=max(2, int((5 if depth > 0.6 else 3) * sf)))
        return

    if fx_mode == "3d_card":
        tilt = math.sin(t * 1.9) * 0.22
        rw, rh = int(320 * math.cos(tilt) * sf), int(200 * sf)
        skew, pad = int(math.sin(t * 1.9) * 34 * sf), int(22 * sf)
        draw.polygon([(cx - rw, cy - rh - skew), (cx + rw, cy - rh + skew), (cx + rw, cy + rh - skew), (cx - rw, cy + rh + skew)], outline=theme["primary"], width=max(3, int(6 * sf)))
        draw.polygon([(cx - rw + pad, cy - rh - skew + pad), (cx + rw - pad, cy - rh + skew + pad), (cx + rw - pad, cy + rh - skew - pad), (cx - rw + pad, cy + rh + skew - pad)], outline=theme["accent"], width=max(2, int(3 * sf)))
        return

    orbit_r = int((230 + energy * 22) * sf)
    draw.ellipse((cx - orbit_r, cy - orbit_r, cx + orbit_r, cy + orbit_r), outline=theme["primary"], width=max(2, int(4 * sf)))
    for k in range(3):
        theta = t * (1.8 + energy * 0.7) + (k * 2 * math.pi / 3)
        ox, oy = int(cx + orbit_r * math.cos(theta)), int(cy + orbit_r * math.sin(theta))
        r_dot = int(((15 if k == 0 else 9) + energy * 5) * sf)
        draw.ellipse((ox - r_dot, oy - r_dot, ox + r_dot, oy + r_dot), fill=theme["accent"] if k == 0 else (248, 250, 252))

    ax, ay = 0.55 + math.sin(t * 0.9) * 0.35, t * 1.45
    cx_m, sx_m, cy_m, sy_m = math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay)
    pts: list[tuple[int, int, float]] = []
    scale, fov = (178.0 + energy * 18.0) * sf, 4.2
    for vx, vy, vz in CUBE_VERTICES:
        y1, z1 = vy * cx_m - vz * sx_m, vy * sx_m + vz * cx_m
        x2, z2 = vx * cy_m + z1 * sy_m, -vx * sy_m + z1 * cy_m
        factor = fov / max(0.5, fov + z2)
        pts.append((int(cx + x2 * scale * factor), int(cy + y1 * scale * factor), z2))
    for a, b in CUBE_EDGES:
        x1, y1, z1 = pts[a]
        x2, y2, z2 = pts[b]
        front = ((z1 + z2) * 0.5) >= 0
        draw.line((x1, y1, x2, y2), fill=theme["primary"] if front else (30, 58, 95), width=max(2, int((6 if front else 4) * sf)))


def draw_pill_banner(draw, text: str, y1: int, width: int, outline_color, text_color, font_family: str = "modern_bold", max_font_size: int = 40) -> None:
    if not text:
        return
    sf = width / 1080.0
    pad_x, pad_y = int(26 * sf), int(14 * sf)
    font = fit_font(draw, text, int(width - 120 * sf), int(max_font_size * sf), max(18, int(22 * sf)), family=font_family)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    box_w, box_h = tw + pad_x * 2, th + pad_y * 2
    x1 = (width - box_w) // 2
    draw.rounded_rectangle((x1, y1, x1 + box_w, y1 + box_h), radius=int(16 * sf), fill=(14, 20, 28), outline=outline_color, width=max(2, int(4 * sf)))
    draw.text((x1 + pad_x - bbox[0], y1 + pad_y - bbox[1]), text, font=font, fill=text_color)


def create_fire_gradient(w: int, h: int):
    import numpy as np
    from PIL import Image

    safe_w, safe_h = max(4, int(w)), max(4, int(h))
    t = np.linspace(0.0, 1.0, safe_h, dtype=np.float32)[:, None]
    r = np.clip(255.0 - 16.0 * t, 0, 255)
    g = np.clip(242.0 - 184.0 * t, 0, 255)
    b = np.clip(110.0 - 65.0 * t, 0, 255)
    rgb = np.stack([np.repeat(r, safe_w, axis=1), np.repeat(g, safe_w, axis=1), np.repeat(b, safe_w, axis=1)], axis=2).astype(np.uint8)
    return Image.fromarray(rgb, mode="RGB")


def draw_pro_captions(
    img,
    style: str,
    font_family: str,
    cap_anim: str,
    words_mode: str,
    text_rgb: tuple[int, int, int],
    highlight_rgb: tuple[int, int, int],
    stroke_rgb: tuple[int, int, int],
    stroke_scale: float,
    glow_radius: int,
    words: list[str],
    active_idx: int,
    word_prog: float,
    pop_t: float,
    width: int,
    height: int,
    y_pos: int,
    theme: dict[str, tuple[int, int, int]],
    use_deva: bool,
) -> None:
    from PIL import Image, ImageDraw, ImageFilter

    if not words or active_idx < 0 or active_idx >= len(words):
        return

    safe_wmode = words_mode if words_mode in VALID_WORDS_MODES else "all"
    dim_inactive = safe_wmode == "dim_others"
    if safe_wmode == "reveal_as_spoken":
        words = words[: active_idx + 1]

    sf = width / 1080.0
    safe_style = style if style in CAPTION_STYLES else "hormozi_pro"
    safe_anim = cap_anim if cap_anim in VALID_CAP_ANIMS else "pop_bounce"
    st_mult = clamp_float(stroke_scale, 0.3, 2.2)

    band_h = int(330 * sf)
    band_top = max(0, min(height - band_h, y_pos - int(105 * sf)))
    local_y = y_pos - band_top
    max_w = int(width - 96 * sf)

    strip = Image.new("RGBA", (width, band_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(strip)

    pt = clamp_float(pop_t, 0.0, 1.0)
    anim_scale = 1.0 + (0.16 * math.sin(pt * math.pi * 0.5) if safe_anim == "pop_bounce" else 0.0)
    slide_offset = int((1.0 - pt) * 24 * sf) if safe_anim == "slide_up" else 0
    alpha_val = int(120 + 135 * pt) if safe_anim == "fade_smooth" else 255
    inactive_alpha = 115 if dim_inactive else 240

    if safe_style == "single_word_slam":
        word = words[active_idx]
        f = load_font(int(92 * sf * anim_scale), family=font_family, devanagari=use_deva)
        box = sd.textbbox((0, 0), word, font=f)
        if (box[2] - box[0]) > max_w:
            f = fit_font(sd, word, max_w, int(92 * sf), int(34 * sf), family=font_family)
            box = sd.textbbox((0, 0), word, font=f)
        x = (width - (box[2] - box[0])) // 2
        y_draw = local_y + slide_offset
        sw = max(2, int(9 * sf * st_mult))
        off = max(4, int(8 * sf))
        sd.text((x + off, y_draw + off), word, font=f, fill=(*stroke_rgb, int(alpha_val * 0.8)))
        sd.text((x, y_draw), word, font=f, fill=(*highlight_rgb, alpha_val), stroke_width=sw, stroke_fill=(*stroke_rgb, alpha_val))
        img.paste(strip, (0, band_top), strip)
        return

    eff_family = "editorial_serif" if safe_style in ("cinematic_serif", "newspaper_cut") else font_family
    if safe_style in ("hormozi_pro", "mrbeast_impact", "gradient_fire", "glitch_rgb_split"):
        base_sz = int(62 * sf)
        pop_sz = int(62 * sf * (1.0 + (0.18 * pt if safe_anim == "pop_bounce" else 0.06)))
    elif safe_style == "cinematic_serif":
        base_sz, pop_sz = int(46 * sf), int(48 * sf)
    else:
        base_sz = int(52 * sf)
        pop_sz = int(52 * sf * (1.0 + (0.12 * pt if safe_anim == "pop_bounce" else 0.04)))

    base_font = load_font(base_sz, family=eff_family, devanagari=use_deva)
    pop_font = load_font(pop_sz, family=eff_family, devanagari=use_deva)

    line_words = list(words)
    cur_active = active_idx
    gap = int((24 if safe_style == "mrbeast_impact" else 20) * sf)

    def measure(items: list[str], act: int):
        w_list, h_list = [], []
        for idx_i, tok in enumerate(items):
            b = sd.textbbox((0, 0), tok, font=(pop_font if idx_i == act else base_font))
            w_list.append(b[2] - b[0])
            h_list.append(b[3] - b[1])
        return w_list, h_list

    widths, heights = measure(line_words, cur_active)
    total_w = sum(widths) + gap * (len(line_words) - 1)

    while len(line_words) > 1 and total_w > max_w:
        if cur_active > len(line_words) // 2:
            line_words.pop(0)
            cur_active -= 1
        else:
            line_words.pop()
        widths, heights = measure(line_words, cur_active)
        total_w = sum(widths) + gap * (len(line_words) - 1)

    single_override = None
    if len(line_words) == 1 and widths[0] > max_w:
        single_override = fit_font(sd, line_words[0], max_w, int(62 * sf), int(26 * sf), family=eff_family)
        b = sd.textbbox((0, 0), line_words[0], font=single_override)
        widths, heights, total_w = [b[2] - b[0]], [max(int(28 * sf), b[3] - b[1])], b[2] - b[0]

    row_h = max(heights) if heights else int(62 * sf)
    start_x = max(int(44 * sf), (width - total_w) // 2)

    if safe_style == "clean_glass_box":
        pad_x, pad_y = int(30 * sf), int(18 * sf)
        sd.rounded_rectangle((start_x - pad_x, local_y - pad_y, start_x + total_w + pad_x, local_y + row_h + pad_y), radius=int(22 * sf), fill=(10, 16, 28, 195), outline=(148, 163, 184, 95), width=max(2, int(2 * sf)))
    elif safe_style == "newspaper_cut":
        pad_x, pad_y = int(30 * sf), int(20 * sf)
        sd.rounded_rectangle((start_x - pad_x, local_y - pad_y, start_x + total_w + pad_x, local_y + row_h + pad_y), radius=int(10 * sf), fill=(244, 236, 216, 242), outline=(38, 34, 28, 220), width=max(2, int(3 * sf)))

    use_glow = glow_radius > 0 or safe_style in ("neon_cyan_glow", "solid_purple_pop", "cinematic_serif")
    glow_layer = Image.new("RGBA", (width, band_h), (0, 0, 0, 0)) if use_glow else None
    gd = ImageDraw.Draw(glow_layer) if glow_layer is not None else None

    x = start_x
    for idx, word in enumerate(line_words):
        w = widths[idx]
        is_active = idx == cur_active
        f = single_override if single_override is not None else (pop_font if is_active else base_font)
        is_power = word.strip(".,!?\"'") in POWER_WORDS
        y_shift = (-int(6 * sf) + slide_offset) if (is_active and safe_style not in ("cinematic_serif", "clean_glass_box", "newspaper_cut")) else 0
        y_draw = local_y + y_shift
        cur_alpha = alpha_val if is_active else inactive_alpha

        if is_active and gd is not None and glow_radius > 0:
            gd.text((x, y_draw), word, font=f, fill=(*highlight_rgb, 215), stroke_width=max(3, int(8 * sf)), stroke_fill=(*highlight_rgb, 215))

        if safe_style == "hormozi_pro":
            sw = max(2, int((8 if is_active else 6) * sf * st_mult))
            off = max(3, int(6 * sf))
            col = (*highlight_rgb, cur_alpha) if is_active else (*text_rgb, cur_alpha)
            sd.text((x + off, y_draw + off), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.85)))
            sd.text((x, y_draw), word, font=f, fill=col, stroke_width=sw, stroke_fill=(*stroke_rgb, cur_alpha))
        elif safe_style == "mrbeast_impact":
            sw = max(3, int((10 if is_active else 7) * sf * st_mult))
            off = max(4, int(7 * sf))
            col = (*highlight_rgb, cur_alpha) if is_active else (*text_rgb, cur_alpha)
            sd.text((x + off, y_draw + off), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.9)))
            sd.text((x, y_draw), word, font=f, fill=col, stroke_width=sw, stroke_fill=(*stroke_rgb, cur_alpha))
        elif safe_style == "solid_yellow_box":
            if is_active:
                sd.rounded_rectangle((x - int(14 * sf), y_draw - int(8 * sf), x + w + int(14 * sf), y_draw + row_h + int(12 * sf)), radius=int(14 * sf), fill=(*highlight_rgb, cur_alpha))
                sd.text((x, y_draw), word, font=f, fill=(*stroke_rgb, cur_alpha))
            else:
                sd.text((x + int(3 * sf), y_draw + int(3 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.8)))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=max(2, int(4 * sf * st_mult)), stroke_fill=(*stroke_rgb, cur_alpha))
        elif safe_style == "solid_red_viral":
            if is_active:
                sd.rounded_rectangle((x - int(14 * sf), y_draw - int(8 * sf), x + w + int(14 * sf), y_draw + row_h + int(12 * sf)), radius=int(14 * sf), fill=(239, 68, 68, cur_alpha))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha))
            else:
                sd.text((x + int(3 * sf), y_draw + int(3 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.8)))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=max(2, int(4 * sf * st_mult)), stroke_fill=(*stroke_rgb, cur_alpha))
        elif safe_style == "solid_purple_pop":
            if is_active:
                rect = (x - int(14 * sf), y_draw - int(8 * sf), x + w + int(14 * sf), y_draw + row_h + int(12 * sf))
                if gd is not None:
                    gd.rounded_rectangle(rect, radius=int(16 * sf), fill=(139, 92, 246, 220))
                sd.rounded_rectangle(rect, radius=int(14 * sf), fill=(124, 58, 237, cur_alpha))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha))
            else:
                sd.text((x + int(3 * sf), y_draw + int(3 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.8)))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=max(2, int(4 * sf * st_mult)), stroke_fill=(*stroke_rgb, cur_alpha))
        elif safe_style == "neon_cyan_glow":
            glow_rgb = highlight_rgb if is_power else theme["primary"]
            if is_active and gd is not None:
                gd.text((x, y_draw), word, font=f, fill=(*glow_rgb, 255), stroke_width=max(4, int(10 * sf)), stroke_fill=(*glow_rgb, 255))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=max(2, int(3 * sf)), stroke_fill=(*glow_rgb, 255))
            else:
                sd.text((x + int(3 * sf), y_draw + int(3 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.85)))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=max(2, int(4 * sf * st_mult)), stroke_fill=(*stroke_rgb, cur_alpha))
        elif safe_style == "karaoke_sweep":
            sw = max(2, int(5 * sf * st_mult))
            if idx < cur_active:
                sd.text((x, y_draw), word, font=f, fill=(*highlight_rgb, 255), stroke_width=sw, stroke_fill=(*stroke_rgb, 255))
            elif idx > cur_active:
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=sw, stroke_fill=(*stroke_rgb, cur_alpha))
            else:
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, 240), stroke_width=sw, stroke_fill=(*stroke_rgb, 255))
                pad_k = int(12 * sf)
                kw, kh = w + pad_k * 2, row_h + pad_k * 2
                k_img = Image.new("RGBA", (kw, kh), (0, 0, 0, 0))
                ImageDraw.Draw(k_img).text((pad_k, pad_k), word, font=f, fill=(*highlight_rgb, 255), stroke_width=sw, stroke_fill=(*stroke_rgb, 255))
                cropped = k_img.crop((0, 0, max(1, int(kw * clamp_float(word_prog, 0.08, 1.0))), kh))
                strip.paste(cropped, (x - pad_k, y_draw - pad_k), cropped)
        elif safe_style == "glitch_rgb_split":
            sw = max(2, int(5 * sf * st_mult))
            if is_active:
                off = max(3, int(7 * sf))
                sd.text((x - off, y_draw), word, font=f, fill=(34, 211, 238, 225))
                sd.text((x + off, y_draw), word, font=f, fill=(244, 63, 94, 225))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=max(2, int(3 * sf)), stroke_fill=(*stroke_rgb, 255))
            else:
                sd.text((x + int(3 * sf), y_draw + int(3 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.85)))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=sw, stroke_fill=(*stroke_rgb, cur_alpha))
        elif safe_style == "gradient_fire":
            sw = max(2, int(7 * sf * st_mult))
            if is_active:
                sd.text((x + int(5 * sf), y_draw + int(5 * sf)), word, font=f, fill=(*stroke_rgb, 215))
                sd.text((x, y_draw), word, font=f, fill=(*stroke_rgb, 255), stroke_width=sw, stroke_fill=(*stroke_rgb, 255))
                pad_g = int(10 * sf)
                gw, gh = w + pad_g * 2, row_h + pad_g * 2
                mask = Image.new("L", (gw, gh), 0)
                ImageDraw.Draw(mask).text((pad_g, pad_g), word, font=f, fill=255)
                strip.paste(create_fire_gradient(gw, gh).convert("RGBA"), (x - pad_g, y_draw - pad_g), mask)
            else:
                sd.text((x + int(3 * sf), y_draw + int(3 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.8)))
                sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=max(2, int(5 * sf * st_mult)), stroke_fill=(*stroke_rgb, cur_alpha))
        elif safe_style == "underline_bar":
            sw = max(2, int(4 * sf * st_mult))
            sd.text((x + int(3 * sf), y_draw + int(3 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.8)))
            sd.text((x, y_draw), word, font=f, fill=(*text_rgb, cur_alpha), stroke_width=sw, stroke_fill=(*stroke_rgb, cur_alpha))
            if is_active:
                bar_w = max(int(16 * sf), int(w * clamp_float(pt, 0.25, 1.0)))
                bx, by = x + (w - bar_w) // 2, y_draw + row_h + int(12 * sf)
                sd.rounded_rectangle((bx, by, bx + bar_w, by + int(9 * sf)), radius=int(4 * sf), fill=(*highlight_rgb, 255))
        elif safe_style == "newspaper_cut":
            if is_active:
                sd.rectangle((x - int(8 * sf), y_draw - int(4 * sf), x + w + int(8 * sf), y_draw + row_h + int(8 * sf)), fill=(*highlight_rgb, 210))
            sd.text((x, y_draw), word, font=f, fill=(22, 20, 18, cur_alpha))
        elif safe_style == "cinematic_serif":
            col = (*highlight_rgb, cur_alpha) if is_active else (*text_rgb, cur_alpha)
            if gd is not None:
                gd.text((x + int(2 * sf), y_draw + int(4 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.9)))
            sd.text((x, y_draw), word, font=f, fill=col)
        elif safe_style == "clean_glass_box":
            col = (*highlight_rgb, cur_alpha) if is_active else (*text_rgb, cur_alpha)
            sd.text((x + int(2 * sf), y_draw + int(2 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.75)))
            sd.text((x, y_draw), word, font=f, fill=col)
        else:
            if is_active:
                bw = max(2, int((5 if is_power else 3) * sf))
                sd.rounded_rectangle((x - int(12 * sf), y_draw - int(8 * sf), x + w + int(12 * sf), y_draw + row_h + int(12 * sf)), radius=int(14 * sf), fill=(20, 30, 46, 235), outline=(*highlight_rgb, 255), width=bw)
                col = (*highlight_rgb, cur_alpha)
            else:
                col = (*text_rgb, cur_alpha)
            sd.text((x + int(3 * sf), y_draw + int(3 * sf)), word, font=f, fill=(*stroke_rgb, int(cur_alpha * 0.8)))
            sd.text((x, y_draw), word, font=f, fill=col)

        x += w + gap

    if glow_layer is not None:
        base_blur = 10 if safe_style == "neon_cyan_glow" else (7 if safe_style in ("solid_purple_pop", "cinematic_serif") else 0)
        eff_blur = max(base_blur, int(glow_radius))
        if eff_blur > 0:
            strip = Image.alpha_composite(glow_layer.filter(ImageFilter.GaussianBlur(radius=max(2, int(eff_blur * sf)))), strip)

    img.paste(strip, (0, band_top), strip)


def draw_progress_bar(draw, progress: float, width: int, height: int, theme: dict[str, tuple[int, int, int]]) -> None:
    sf = width / 1080.0
    clamped = max(0.0, min(1.0, progress))
    bar_y = height - int(115 * sf)
    bar_h = max(8, int(16 * sf))
    left, right = int(88 * sf), width - int(88 * sf)
    draw.rounded_rectangle((left, bar_y, right, bar_y + bar_h), radius=bar_h // 2, fill=(24, 38, 42))
    fill_x = left + int((right - left) * clamped)
    if fill_x > left + bar_h:
        draw.rounded_rectangle((left, bar_y, fill_x, bar_y + bar_h), radius=bar_h // 2, fill=theme["primary"])


def mix_studio_audio(voice_path: Path, bgm_path: Path | None, sfx_path: Path | None, duration: float, out_audio: Path) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(voice_path)]
    filters: list[str] = []
    idx = 1

    if bgm_path is not None and bgm_path.exists():
        cmd.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
        filters.append("[0:a]aresample=48000,aformat=channel_layouts=stereo,highpass=f=80,dynaudnorm=f=150:g=15,asplit=2[v_main][v_sc]")
        filters.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{duration:.3f},volume=0.28[bgm_raw]")
        filters.append("[bgm_raw][v_sc]sidechaincompress=threshold=0.04:ratio=6:attack=25:release=250[bgm_duck]")
        mix_labels = ["[v_main]", "[bgm_duck]"]
        idx += 1
    else:
        filters.append("[0:a]aresample=48000,aformat=channel_layouts=stereo,highpass=f=80,dynaudnorm=f=150:g=15[v_main]")
        mix_labels = ["[v_main]"]

    if sfx_path is not None and sfx_path.exists():
        cmd.extend(["-i", str(sfx_path)])
        filters.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.58[sfx]")
        mix_labels.append("[sfx]")

    if len(mix_labels) == 1:
        filters.append("[v_main]alimiter=limit=0.95[aout]")
    else:
        filters.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0,alimiter=limit=0.95[aout]")

    cmd.extend(["-filter_complex", ";".join(filters), "-map", "[aout]", "-t", f"{duration:.3f}", "-c:a", "aac", "-b:a", "192k", str(out_audio)])
    if not run_ffmpeg_safe(cmd):
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(voice_path), "-t", f"{duration:.3f}", "-c:a", "aac", "-b:a", "192k", str(out_audio)],
            check=True,
        )


@app.cls(image=engine_image, gpu="T4", timeout=900)
class ProReelEngineV8Pro:
    @modal.enter()
    def setup(self):
        from faster_whisper import WhisperModel
        from rembg import new_session

        self.whisper = WhisperModel("base", device="cuda", compute_type="float16")
        self.use_nvenc = has_nvenc_support()
        try:
            self.bg_session = new_session("u2netp")
        except Exception:
            self.bg_session = None

    def _transcribe(self, audio_path: Path, trim_tail: bool, lang_hint: str | None = None) -> tuple[list[tuple[float, float, str]], float]:
        kwargs: dict[str, object] = {"word_timestamps": True}
        if lang_hint:
            kwargs["language"] = lang_hint
        segments, info = self.whisper.transcribe(str(audio_path), **kwargs)
        events: list[tuple[float, float, str]] = []
        for seg in segments:
            if seg.words:
                for w in seg.words:
                    token = w.word.strip()
                    if token:
                        events.append((float(w.start), float(w.end), token.upper()))
        raw_dur = float(info.duration or 6.0)
        if events:
            speech_end = events[-1][1] + 0.65
            duration = min(raw_dur, speech_end) if trim_tail else max(raw_dur, speech_end)
            duration = max(2.0, min(90.0, duration))
        else:
            duration = max(2.0, min(90.0, raw_dur))
        return events, duration

    @modal.method()
    def transcribe_preview(self, media_bytes: bytes, ext: str = ".mp3", lang_hint: str = "") -> list[dict[str, object]]:
        with tempfile.TemporaryDirectory(prefix="transcribe_v8_") as tmp_str:
            work_dir = Path(tmp_str)
            media_path = work_dir / f"input{ext or '.mp3'}"
            media_path.write_bytes(media_bytes)
            wav_path = work_dir / "extract.wav"
            ok = run_ffmpeg_safe(["ffmpeg", "-y", "-v", "error", "-i", str(media_path), "-vn", "-ac", "1", "-ar", "16000", str(wav_path)])
            target = wav_path if ok and wav_path.exists() else media_path
            events, _ = self._transcribe(target, trim_tail=False, lang_hint=(lang_hint.strip() or None))
            return [{"start": round(s, 3), "end": round(e, 3), "word": w} for s, e, w in events]

    @modal.method()
    def render_reel(
        self,
        clips_data: list[tuple[bytes, str, float, float]] | None = None,
        audio_bytes: bytes | None = None,
        audio_ext: str = ".mp3",
        bgm_bytes: bytes | None = None,
        bgm_ext: str = ".mp3",
        logo_bytes: bytes | None = None,
        logo_ext: str = ".png",
        logo_pos: str = "top_right",
        logo_opacity: float = 0.78,
        script_text: str = "",
        custom_captions_json: str = "",
        use_ai_voice: bool = False,
        voice_engine: str = "gemini",
        gemini_voice: str = "Charon",
        voice_mood: str = "documentary_deep",
        gemini_key: str = "",
        ai_voice: str = "en-US-ChristopherNeural",
        voice_rate: str = "+10%",
        voice_pitch: str = "+0Hz",
        voice_fx: str = "none",
        quality: str = "1080p",
        fps: int = 30,
        preset: str = "emerald_pro",
        color_grade: str = "hdr_viral",
        transition: str = "zoomin",
        speed_ramp: str = "none",
        motion_mode: str = "none",
        wipe_mode: str = "none",
        style_fx: str = "none",
        sticker_type: str = "none",
        enable_spectrum: bool = False,
        enable_motion_blur: bool = True,
        fx_3d: str = "none",
        flight_origin: str = "NEW DELHI",
        flight_dest: str = "MOSCOW",
        bg_mode: str = "keep_original",
        text_behind_subject: bool = False,
        subject_rim_glow: bool = False,
        caption_style: str = "hormozi_pro",
        font_family: str = "modern_bold",
        cap_anim: str = "pop_bounce",
        words_mode: str = "all",
        cap_speed: str = "normal",
        text_color: str = "#FFFFFF",
        highlight_color: str = "#FACC15",
        stroke_color: str = "#000000",
        stroke_scale: float = 1.0,
        glow_radius: int = 0,
        caption_pos: str = "bottom",
        enable_captions: bool = True,
        enable_zoom: bool = True,
        enable_shake: bool = True,
        enable_rgb: bool = True,
        enable_sfx: bool = True,
        trim_tail: bool = True,
        hook_text: str = "WAIT FOR THIS...",
        cta_text: str = "FOLLOW FOR MORE",
        adj_brightness: float = 0.0,
        adj_contrast: float = 1.0,
        adj_saturation: float = 1.0,
        adj_gamma: float = 1.0,
        adj_sharpness: float = 0.8,
        adj_clarity: float = 0.0,
        adj_temp: float = 0.0,
        adj_highlights: float = 0.0,
        adj_shadows: float = 0.0,
        adj_grain: int = 0,
        adj_vignette: float = 0.45,
        adj_denoise: bool = False,
    ) -> dict[str, object]:
        from PIL import Image, ImageDraw

        q_key = quality if quality in QUALITY_PROFILES else "1080p"
        profile = QUALITY_PROFILES[q_key]
        width, height = profile["render_w"], profile["render_h"]
        export_w, export_h, crf = profile["export_w"], profile["export_h"], profile["crf"]
        sf = width / 1080.0

        safe_fps = fps if fps in (24, 30, 60) else 30
        safe_bg_mode = bg_mode if bg_mode in VALID_BG_MODES else "keep_original"
        safe_ramp = speed_ramp if speed_ramp in VALID_SPEED_RAMPS else "none"
        safe_hold = VALID_CAP_SPEEDS.get(cap_speed, 0.22)
        theme = get_theme(preset)
        clean_hook = hook_text.strip().upper()[:60]
        clean_cta = cta_text.strip().upper()[:45]

        safe_font_family = font_family if font_family in FONT_FAMILIES else "modern_bold"
        text_rgb = parse_hex_color(text_color, (255, 255, 255))
        highlight_rgb = parse_hex_color(highlight_color, (250, 204, 21))
        stroke_rgb = parse_hex_color(stroke_color, (0, 0, 0))

        cap_y_map = {"upper": int(420 * sf), "center": int(height // 2 - 40 * sf), "bottom": int(height // 2 + 230 * sf)}
        caption_y = cap_y_map.get(caption_pos, int(height // 2 + 230 * sf))

        adjust_vf = build_adjust_filter(
            adj_brightness, adj_contrast, adj_saturation, adj_gamma, adj_sharpness,
            adj_clarity, adj_temp, adj_highlights, adj_shadows, adj_grain, adj_denoise,
        )

        with tempfile.TemporaryDirectory(prefix="reel_v8_pro_") as tmp_str:
            work_dir = Path(tmp_str)
            merged_vid: Path | None = None
            merged_clip_audio: Path | None = None
            hit_times: list[float] = []
            vid_dur = 0.0

            if clips_data:
                saved_entries: list[tuple[Path, float, float]] = []
                for idx, (c_bytes, c_ext, ts, te) in enumerate(clips_data):
                    if c_bytes:
                        cp = work_dir / f"clip_{idx}{c_ext or '.mp4'}"
                        cp.write_bytes(c_bytes)
                        saved_entries.append((cp, float(ts), float(te)))
                if saved_entries:
                    merged_vid, merged_clip_audio, hit_times, vid_dur = merge_multi_clips(
                        saved_entries, work_dir, safe_fps, width, height, transition, color_grade, adjust_vf
                    )
                    if safe_ramp != "none":
                        ramped_path = work_dir / "ramped_clips.mp4"
                        merged_vid, vid_dur = apply_speed_ramp(merged_vid, ramped_path, vid_dur, safe_ramp, safe_fps)

            logo_rgba = None
            if logo_bytes:
                lp = work_dir / f"logo{logo_ext or '.png'}"
                lp.write_bytes(logo_bytes)
                logo_rgba = prepare_watermark_layer(lp, width, logo_opacity)

            audio_path = work_dir / f"voice{audio_ext or '.wav'}"
            has_voice = False
            voice_source = "fallback"
            lang_hint: str | None = None

            if audio_bytes:
                audio_path.write_bytes(audio_bytes)
                has_voice = True
                voice_source = "uploaded_audio"
            elif use_ai_voice and script_text.strip():
                tts_path = work_dir / "ai_voice.mp3"
                ok_v, v_label, l_hint = synthesize_studio_voice(
                    script_text, voice_engine, gemini_voice, voice_mood, gemini_key,
                    ai_voice, voice_rate, voice_pitch, tts_path,
                )
                if ok_v:
                    audio_path = tts_path
                    has_voice = True
                    voice_source = v_label
                    lang_hint = l_hint
                elif merged_clip_audio is not None and merged_clip_audio.exists():
                    audio_path = merged_clip_audio
                    has_voice = True
                    voice_source = "clip_audio"
                else:
                    audio_path = work_dir / "fallback.wav"
                    create_fallback_audio(audio_path, seconds=max(6.0, vid_dur))
            elif merged_clip_audio is not None and merged_clip_audio.exists():
                audio_path = merged_clip_audio
                has_voice = True
                voice_source = "clip_audio"
            else:
                audio_path = work_dir / "fallback.wav"
                create_fallback_audio(audio_path, seconds=max(6.0, vid_dur))

            custom_events = parse_custom_captions(custom_captions_json)
            if enable_captions and custom_events:
                word_events = custom_events
                speech_dur = max(probe_duration(audio_path) or 6.0, word_events[-1][1] + 0.5)
            elif enable_captions and has_voice:
                word_events, speech_dur = self._transcribe(audio_path, trim_tail=trim_tail, lang_hint=lang_hint)
            else:
                word_events = []
                speech_dur = probe_duration(audio_path) or 6.0

            if voice_fx != "none":
                audio_path = apply_voice_fx(audio_path, work_dir / "voice_fx.wav", voice_fx)

            bgm_path: Path | None = None
            if bgm_bytes:
                bgm_path = work_dir / f"bgm{bgm_ext or '.mp3'}"
                bgm_path.write_bytes(bgm_bytes)

            if merged_vid is not None and not audio_bytes and not (use_ai_voice and script_text.strip()):
                duration = max(2.0, min(90.0, vid_dur))
            else:
                duration = max(2.0, min(90.0, speech_dur))

            total_frames = int(math.ceil(duration * safe_fps))
            energy_curve = compute_audio_energy_curve(audio_path, work_dir, safe_fps, total_frames)

            sfx_path: Path | None = None
            if enable_sfx:
                sfx_path = work_dir / "procedural_sfx.wav"
                build_transition_sfx_wav(sfx_path, duration, hit_times)

            use_deva_captions = any(contains_devanagari(ev[2]) for ev in word_events)
            vignette_mask = create_vignette_mask(width, height, adj_vignette)
            black_frame = Image.new("RGB", (width, height), (0, 0, 0)) if vignette_mask is not None else None

            need_matting = (
                merged_vid is not None
                and self.bg_session is not None
                and (safe_bg_mode != "keep_original" or text_behind_subject or subject_rim_glow)
            )
            matting_stride = 3 if safe_fps >= 45 else 2
            cached_alpha = None
            matting_active_frames = 0

            silent_mp4 = work_dir / "silent_v8.mp4"
            mixed_audio = work_dir / "mixed_v8.m4a"
            final_mp4 = work_dir / "final_v8.mp4"

            enc_vf_parts: list[str] = []
            if export_w != width or export_h != height:
                enc_vf_parts.append(f"scale={export_w}:{export_h}:flags=lanczos")
                enc_vf_parts.append("unsharp=3:3:0.35:3:3:0.15")

            codec_args = (
                ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf)]
                if self.use_nvenc
                else ["-c:v", "libx264", "-preset", "fast", "-crf", str(crf)]
            )

            def build_enc_cmd(vcodec_args: list[str]) -> list[str]:
                c = [
                    "ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-vcodec", "rawvideo",
                    "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", str(safe_fps), "-i", "pipe:0",
                ]
                if enc_vf_parts:
                    c.extend(["-vf", ",".join(enc_vf_parts)])
                c.extend([*vcodec_args, "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(silent_mp4)])
                return c

            bg_proc = None
            enc_proc = None
            frame_bytes_len = width * height * 3
            last_bg_img = None
            prev_fx_img = None
            encoder_used = "h264_nvenc" if self.use_nvenc else "libx264"

            try:
                if merged_vid is not None:
                    bg_proc = subprocess.Popen(
                        [
                            "ffmpeg", "-v", "error", "-stream_loop", "-1", "-i", str(merged_vid),
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
                        ],
                        stdout=subprocess.PIPE,
                    )

                enc_proc = subprocess.Popen(build_enc_cmd(codec_args), stdin=subprocess.PIPE)
                if enc_proc.poll() is not None and self.use_nvenc:
                    encoder_used = "libx264"
                    enc_proc = subprocess.Popen(
                        build_enc_cmd(["-c:v", "libx264", "-preset", "fast", "-crf", str(crf)]),
                        stdin=subprocess.PIPE,
                    )

                word_ptr = 0
                num_words = len(word_events)
                fx_hits = [0.05] + hit_times
                safe_cap_style = caption_style if caption_style in CAPTION_STYLES else "hormozi_pro"
                win_size = int(CAPTION_STYLES[safe_cap_style]["window"])

                for idx in range(total_frames):
                    t = idx / safe_fps
                    progress = (idx + 1) / max(1, total_frames)
                    energy = energy_curve[idx] if idx < len(energy_curve) else 0.2

                    raw_bg = None
                    if bg_proc is not None and bg_proc.stdout is not None:
                        chunk = bg_proc.stdout.read(frame_bytes_len)
                        if len(chunk) == frame_bytes_len:
                            last_bg_img = Image.frombytes("RGB", (width, height), chunk)
                        if last_bg_img is not None:
                            raw_bg = last_bg_img.copy()

                    alpha_mask = None
                    if need_matting and raw_bg is not None:
                        if idx % matting_stride == 0 or cached_alpha is None:
                            cached_alpha = extract_subject_alpha(self.bg_session, raw_bg, width, height)
                        alpha_mask = cached_alpha
                        if alpha_mask is not None:
                            matting_active_frames += 1

                    if raw_bg is not None and safe_bg_mode == "keep_original":
                        img = raw_bg
                    else:
                        img = Image.new("RGB", (width, height), theme["bg"])
                        draw_grid_background(ImageDraw.Draw(img), t, width, height, theme)

                    img = apply_edits_motion_fx(img, t, duration, energy, motion_mode)
                    img, hit_boost = apply_camera_fx(
                        img, t, energy, fx_hits, enable_zoom, enable_shake, enable_rgb, vignette_mask, black_frame
                    )
                    if enable_motion_blur:
                        blurred = apply_motion_blur(img, prev_fx_img, energy, hit_boost, True)
                        prev_fx_img = img
                        img = blurred
                    else:
                        prev_fx_img = img

                    img = apply_visual_style_fx(img, t, style_fx)
                    draw = ImageDraw.Draw(img)

                    draw_3d_effect(img, draw, fx_3d, t, energy, width, height, theme, clean_hook, flight_origin, flight_dest)

                    hook_behind = bool(
                        clean_hook and t <= 2.3 and fx_3d not in ("newspaper_headline", "flight_map")
                        and text_behind_subject and alpha_mask is not None
                    )
                    if clean_hook and t <= 2.3 and fx_3d not in ("newspaper_headline", "flight_map") and not hook_behind:
                        draw_pill_banner(draw, clean_hook, int(155 * sf), width, highlight_rgb, highlight_rgb, safe_font_family, 42)

                    active_idx = -1
                    window: list[str] = []
                    word_prog = 0.0
                    pop_t = 0.0
                    start_w = 0

                    if enable_captions and num_words > 0:
                        while word_ptr < num_words - 1 and word_events[word_ptr][1] + 0.12 < t:
                            word_ptr += 1

                        w_start, w_end, _ = word_events[word_ptr]
                        if w_start - 0.04 <= t <= w_end + safe_hold:
                            active_idx = word_ptr

                        if active_idx != -1:
                            half = win_size // 2
                            start_w = max(0, active_idx - half)
                            end_w = min(num_words, start_w + win_size)
                            if end_w - start_w < win_size:
                                start_w = max(0, end_w - win_size)
                            window = [word_events[k][2] for k in range(start_w, end_w)]
                            word_dur = max(0.08, w_end - w_start)
                            word_prog = clamp_float((t - w_start) / word_dur, 0.0, 1.0)
                            pop_t = clamp_float((t - w_start) / 0.11, 0.0, 1.0)

                    cap_behind = bool(active_idx != -1 and text_behind_subject and alpha_mask is not None)
                    if active_idx != -1 and not cap_behind:
                        draw_pro_captions(
                            img, safe_cap_style, safe_font_family, cap_anim, words_mode,
                            text_rgb, highlight_rgb, stroke_rgb, stroke_scale, glow_radius,
                            window, active_idx - start_w, word_prog, pop_t, width, height, caption_y, theme, use_deva_captions,
                        )

                    if raw_bg is not None and alpha_mask is not None and (safe_bg_mode != "keep_original" or subject_rim_glow or text_behind_subject):
                        img = composite_subject_with_rim(
                            img, raw_bg, alpha_mask, highlight_rgb, (subject_rim_glow or safe_bg_mode == "subject_glow"), width
                        )
                        draw = ImageDraw.Draw(img)

                    if hook_behind:
                        draw_pill_banner(draw, clean_hook, int(155 * sf), width, highlight_rgb, highlight_rgb, safe_font_family, 42)

                    if cap_behind:
                        draw_pro_captions(
                            img, safe_cap_style, safe_font_family, cap_anim, words_mode,
                            text_rgb, highlight_rgb, stroke_rgb, stroke_scale, glow_radius,
                            window, active_idx - start_w, word_prog, pop_t, width, height, caption_y, theme, use_deva_captions,
                        )

                    if enable_spectrum:
                        draw_audio_spectrum(draw, t, energy, width, height, theme)

                    draw_viral_sticker(img, sticker_type, t, duration)

                    if clean_cta and (duration - t) <= 1.7:
                        draw_pill_banner(draw, clean_cta, height - int(245 * sf), width, theme["primary"], theme["primary"], safe_font_family, 38)

                    if logo_rgba is not None:
                        paste_watermark(img, logo_rgba, logo_pos)

                    draw_progress_bar(draw, progress, width, height, theme)
                    img = apply_in_out_wipe(img, t, duration, wipe_mode)

                    if enc_proc.stdin is not None:
                        enc_proc.stdin.write(img.tobytes())

                if enc_proc.stdin is not None:
                    enc_proc.stdin.close()
                enc_rc = enc_proc.wait()
                if enc_rc != 0:
                    raise RuntimeError(f"FFmpeg video encoding failed with code {enc_rc}")
            finally:
                if bg_proc is not None:
                    if bg_proc.stdout is not None:
                        bg_proc.stdout.close()
                    bg_proc.terminate()
                    bg_proc.wait()
                if enc_proc is not None and enc_proc.poll() is None:
                    enc_proc.terminate()
                    enc_proc.wait()

            mix_studio_audio(audio_path, bgm_path, sfx_path, duration, mixed_audio)

            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error", "-i", str(silent_mp4), "-i", str(mixed_audio),
                    "-c:v", "copy", "-c:a", "copy", "-movflags", "+faststart", "-shortest", str(final_mp4),
                ],
                check=True,
            )

            summary = {
                "plan": STUDIO_LAUNCH_MODE,
                "encoder": encoder_used,
                "quality": f"{q_key.upper()} ({export_w}x{export_h})",
                "fps": safe_fps,
                "motion_fx": motion_mode,
                "voice_fx": voice_fx,
                "speed_ramp": safe_ramp,
                "caption_style": CAPTION_STYLES[safe_cap_style]["label"],
                "voice_source": voice_source,
                "duration_sec": round(duration, 2),
                "word_count": num_words,
            }
            return {"video_bytes": final_mp4.read_bytes(), "summary": summary}


STUDIO_V8_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ProCut AI Studio v8 Pro</title>
  <style>
    :root {
      --bg: #040b0a;
      --surface: #0a1413;
      --surface-2: #101f1d;
      --border: rgba(52, 211, 153, 0.2);
      --text: #f8fafc;
      --muted: #94a3b8;
      --emerald: #10e09c;
      --cyan: #22d3ee;
      --yellow: #facc15;
      --orange: #fb923c;
      --purple: #a78bfa;
      --red: #f87171;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top, #0b261f 0%, var(--bg) 52%);
      color: var(--text);
      min-height: 100vh;
      padding: 14px;
      line-height: 1.45;
    }
    .container { max-width: 1180px; margin: 0 auto; }
    .brand-bar { text-align: center; margin-bottom: 12px; padding: 4px 0; }
    .brand-title { font-size: 1.9rem; font-weight: 900; letter-spacing: -0.5px; }
    .brand-title span { color: var(--emerald); }
    .brand-sub { font-size: 0.8rem; color: var(--muted); margin-top: 2px; }

    .tpl-row {
      display: flex;
      gap: 8px;
      overflow-x: auto;
      padding-bottom: 6px;
      margin-bottom: 12px;
      scrollbar-width: none;
    }
    .tpl-row::-webkit-scrollbar { display: none; }
    .tpl-pill {
      flex: 0 0 auto;
      background: rgba(16, 31, 29, 0.9);
      border: 1px solid var(--border);
      color: var(--text);
      border-radius: 999px;
      padding: 7px 14px;
      font-size: 0.76rem;
      font-weight: 700;
      cursor: pointer;
      transition: all 0.15s ease;
    }
    .tpl-pill:hover, .tpl-pill.active {
      border-color: var(--emerald);
      background: rgba(16, 224, 156, 0.15);
      color: var(--emerald);
    }

    .tab-bar {
      display: grid;
      grid-template-columns: repeat(5, 1fr);
      gap: 6px;
      margin-bottom: 14px;
    }
    @media (max-width: 600px) {
      .tab-bar { grid-template-columns: repeat(3, 1fr); }
    }
    .tab-btn {
      background: var(--surface-2);
      border: 1px solid var(--border);
      color: var(--muted);
      border-radius: 12px;
      padding: 10px 8px;
      font-size: 0.78rem;
      font-weight: 800;
      cursor: pointer;
      transition: all 0.15s ease;
    }
    .tab-btn.active {
      background: linear-gradient(135deg, rgba(16, 224, 156, 0.2), rgba(34, 211, 238, 0.16));
      border-color: var(--emerald);
      color: var(--text);
    }
    .tab-pane { display: none; }
    .tab-pane.active { display: block; }

    .wrap { display: grid; grid-template-columns: 1fr; gap: 16px; }
    @media (min-width: 920px) {
      .wrap { grid-template-columns: 1.32fr 0.68fr; align-items: start; }
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 18px;
      box-shadow: 0 18px 42px rgba(0, 0, 0, 0.45);
    }
    .sticky-preview { position: sticky; top: 14px; }
    .header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 12px;
      gap: 10px;
    }
    .title { font-size: 1.04rem; font-weight: 800; }
    .badge {
      font-size: 0.65rem;
      font-weight: 700;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(16, 224, 156, 0.12);
      color: var(--emerald);
      border: 1px solid rgba(16, 224, 156, 0.32);
    }
    .section-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin: 12px 0 8px;
      padding-top: 8px;
      border-top: 1px solid var(--border);
    }
    .section-head.first { margin-top: 0; border-top: none; padding-top: 0; }
    .section-title {
      font-size: 0.73rem;
      text-transform: uppercase;
      letter-spacing: 0.8px;
      color: var(--emerald);
      font-weight: 700;
    }

    .cap-grid {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 7px;
      margin-bottom: 12px;
    }
    @media (max-width: 620px) { .cap-grid { grid-template-columns: repeat(2, 1fr); } }
    .cap-chip {
      background: var(--surface-2);
      border: 1px solid rgba(148, 163, 184, 0.18);
      border-radius: 11px;
      padding: 8px 7px;
      cursor: pointer;
      text-align: center;
    }
    .cap-chip.active { border-color: var(--emerald); background: rgba(16, 224, 156, 0.12); }
    .cap-sample { font-size: 0.76rem; font-weight: 900; margin-bottom: 2px; display: inline-block; padding: 2px 6px; border-radius: 6px; }
    .cap-label { font-size: 0.65rem; color: var(--muted); display: block; }
    .s-hormozi { color: #facc15; text-shadow: 1px 1px 0 #000; }
    .s-beast { color: #f87171; text-shadow: 2px 2px 0 #000; }
    .s-ybox { background: #facc15; color: #0b0d12; }
    .s-rpill { background: #ef4444; color: #ffffff; }
    .s-ppop { background: #7c3aed; color: #ffffff; }
    .s-neon { color: #ffffff; text-shadow: 0 0 8px #22d3ee; }
    .s-karaoke { background: linear-gradient(90deg, #facc15 55%, #cbd5e1 55%); -webkit-background-clip: text; color: transparent; }
    .s-slam { color: #facc15; font-size: 0.84rem; text-shadow: 2px 2px 0 #000; }
    .s-kpill { color: #22d3ee; border: 1.5px solid #22d3ee; background: #142033; }
    .s-glitch { color: #ffffff; text-shadow: -2px 0 #22d3ee, 2px 0 #f43f5e; }
    .s-fire { background: linear-gradient(180deg, #fef08a, #fb923c, #ef4444); -webkit-background-clip: text; color: transparent; }
    .s-under { color: #ffffff; border-bottom: 3px solid #10e09c; border-radius: 0; }
    .s-news { background: #f4ecd8; color: #181614; font-family: Georgia, serif; }
    .s-serif { color: #fada7a; font-family: Georgia, serif; }
    .s-glass { background: rgba(15, 23, 42, 0.85); color: #facc15; border: 1px solid rgba(148,163,184,0.35); }

    .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .grid-3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 8px; }
    @media (max-width: 580px) { .grid-2, .grid-3 { grid-template-columns: 1fr; } }
    .field { margin-bottom: 10px; }
    label { display: block; font-size: 0.75rem; font-weight: 600; color: var(--muted); margin-bottom: 4px; }
    input[type="text"], input[type="number"], input[type="password"], select, input[type="file"], textarea {
      width: 100%;
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid rgba(148, 163, 184, 0.22);
      border-radius: 10px;
      padding: 9px 11px;
      font-size: 0.84rem;
      outline: none;
      font-family: inherit;
    }
    input[type="color"] { width: 100%; height: 38px; background: var(--surface-2); border: 1px solid rgba(148, 163, 184, 0.2); border-radius: 10px; padding: 3px; cursor: pointer; }
    textarea { min-height: 82px; resize: vertical; }
    input:focus, select:focus, textarea:focus { border-color: var(--emerald); }

    .ai-row { display: flex; gap: 8px; margin-bottom: 10px; }
    .ai-row input { flex: 1; }
    .btn-ai, .btn-sub {
      padding: 9px 13px;
      border-radius: 10px;
      font-weight: 700;
      font-size: 0.78rem;
      cursor: pointer;
      white-space: nowrap;
    }
    .btn-ai { border: 1px solid rgba(250, 204, 21, 0.45); background: rgba(250, 204, 21, 0.14); color: var(--yellow); }
    .btn-sub { border: 1px solid rgba(34, 211, 238, 0.45); background: rgba(34, 211, 238, 0.14); color: var(--cyan); width: 100%; margin-bottom: 10px; }
    .btn-mp3 { padding: 9px 13px; border: 1px solid rgba(251, 146, 60, 0.45); border-radius: 10px; background: rgba(251, 146, 60, 0.14); color: var(--orange); font-weight: 700; font-size: 0.78rem; cursor: pointer; width: 100%; margin-bottom: 10px; }
    .btn-ai:disabled, .btn-mp3:disabled, .btn-sub:disabled { opacity: 0.5; cursor: not-allowed; }

    .cap-editor-box {
      display: none;
      background: rgba(10, 22, 20, 0.9);
      border: 1px solid rgba(34, 211, 238, 0.35);
      border-radius: 12px;
      padding: 10px;
      margin-bottom: 12px;
      max-height: 220px;
      overflow-y: auto;
    }
    .cap-word-row {
      display: grid;
      grid-template-columns: 65px 65px 1fr;
      gap: 6px;
      margin-bottom: 6px;
      align-items: center;
    }
    .cap-word-row input { padding: 5px 7px; font-size: 0.76rem; }

    .tts-preview { display: none; background: var(--surface-2); border: 1px solid rgba(251, 146, 60, 0.35); border-radius: 12px; padding: 10px; margin-bottom: 12px; }
    .tts-preview audio { width: 100%; height: 36px; margin-bottom: 6px; }
    .tts-meta { font-size: 0.74rem; color: var(--emerald); margin-bottom: 6px; font-weight: 700; }
    .tts-dl { display: inline-block; font-size: 0.78rem; font-weight: 700; color: var(--orange); text-decoration: none; }

    .btn-reset { background: #162825; color: var(--muted); border: 1px solid var(--border); border-radius: 8px; padding: 4px 10px; font-size: 0.72rem; font-weight: 600; cursor: pointer; }
    .slider-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 14px; background: rgba(16, 31, 29, 0.65); border: 1px solid var(--border); border-radius: 12px; padding: 12px; margin-bottom: 12px; }
    @media (max-width: 560px) { .slider-grid { grid-template-columns: 1fr; } }
    .slider-item label { display: flex; justify-content: space-between; margin-bottom: 4px; font-size: 0.74rem; }
    .slider-item span { color: var(--yellow); font-weight: 700; }
    input[type="range"] { width: 100%; accent-color: var(--emerald); cursor: pointer; }

    .clip-list { display: flex; flex-direction: column; gap: 6px; margin-bottom: 10px; }
    .clip-item {
      display: flex;
      flex-direction: column;
      gap: 6px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px 10px;
      font-size: 0.79rem;
    }
    .clip-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .clip-trim { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .clip-trim input { padding: 5px 8px; font-size: 0.74rem; }
    .clip-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; font-weight: 700; }
    .clip-actions { display: flex; gap: 4px; }
    .mini-btn { background: #1a332e; color: var(--text); border: 1px solid var(--border); border-radius: 7px; padding: 4px 8px; font-size: 0.71rem; cursor: pointer; }
    .mini-btn.del { color: var(--red); }

    .toggles { display: grid; grid-template-columns: repeat(auto-fill, minmax(145px, 1fr)); gap: 8px; margin-bottom: 14px; }
    .toggle { display: flex; align-items: center; gap: 7px; background: var(--surface-2); border: 1px solid var(--border); padding: 8px 10px; border-radius: 10px; font-size: 0.75rem; cursor: pointer; user-select: none; }
    .toggle input { accent-color: var(--emerald); width: 15px; height: 15px; }

    .btn {
      width: 100%;
      padding: 13px 16px;
      border: none;
      border-radius: 12px;
      font-size: 0.95rem;
      font-weight: 800;
      cursor: pointer;
      background: linear-gradient(135deg, var(--emerald), #22d3ee);
      color: #03150e;
      transition: transform 0.14s ease, opacity 0.14s ease;
    }
    .btn:active { transform: scale(0.985); }
    .btn:disabled { opacity: 0.55; cursor: not-allowed; }
    .btn-dl { display: none; margin-top: 12px; text-align: center; text-decoration: none; background: linear-gradient(135deg, var(--yellow), #f59e0b); color: #141108; }

    .status-box { margin-top: 12px; padding: 11px; border-radius: 12px; background: var(--surface-2); border: 1px solid var(--border); font-size: 0.82rem; display: none; }
    .status-box.show { display: block; }
    .status-box.error { border-color: rgba(248, 113, 113, 0.55); color: var(--red); }
    .status-box.ok { border-color: rgba(16, 224, 156, 0.5); color: var(--emerald); }
    .bar-track { width: 100%; height: 8px; border-radius: 999px; background: rgba(148, 163, 184, 0.2); overflow: hidden; margin-top: 8px; }
    .bar-fill { height: 100%; width: 0%; background: linear-gradient(90deg, var(--emerald), var(--yellow)); transition: width 0.35s ease; }

    .preview-frame {
      width: 100%;
      aspect-ratio: 9 / 16;
      max-height: 560px;
      border-radius: 14px;
      background: radial-gradient(circle at center, #0e1d29 0%, #030807 75%);
      border: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: space-between;
      padding: 26px 14px;
      overflow: hidden;
      position: relative;
    }
    .preview-frame video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; display: none; background: #000; z-index: 4; }
    .live-stage { width: 100%; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: space-between; z-index: 2; text-align: center; }
    .live-hook { font-size: 0.78rem; font-weight: 800; padding: 6px 12px; border-radius: 10px; background: rgba(14, 20, 28, 0.9); border: 2px solid var(--yellow); color: var(--yellow); max-width: 90%; }
    .live-cap { font-size: 1.25rem; font-weight: 900; letter-spacing: 0.5px; padding: 6px 12px; border-radius: 10px; transition: all 0.2s ease; }
    .live-cta { font-size: 0.72rem; font-weight: 800; padding: 5px 11px; border-radius: 9px; background: rgba(14, 20, 28, 0.88); border: 2px solid var(--emerald); color: var(--emerald); }
    .meta { margin-top: 12px; font-size: 0.72rem; color: var(--muted); display: grid; grid-template-columns: repeat(2, 1fr); gap: 6px; text-align: center; }
    .meta div { background: var(--surface-2); padding: 8px 6px; border-radius: 10px; border: 1px solid var(--border); }
    .meta strong { display: block; color: var(--text); font-size: 0.82rem; }
  </style>
</head>
<body>
  <div class="container">
    <div class="brand-bar">
      <div class="brand-title"><span>Pro</span>Cut AI v8 Pro</div>
      <div class="brand-sub">NVENC GPU Engine • Editable Captions • Per-Clip Trim • Sidechain Ducking • 1-Click Viral Templates</div>
    </div>

    <div class="tpl-row">
      <button type="button" class="tpl-pill" data-tpl="spiritual">Islamic / Spiritual Calm</button>
      <button type="button" class="tpl-pill" data-tpl="mystery">Dark Mystery Viral</button>
      <button type="button" class="tpl-pill" data-tpl="space">Space Documentary</button>
      <button type="button" class="tpl-pill" data-tpl="hyper">Hyper Viral Facts</button>
    </div>

    <div class="wrap">
      <div class="card">
        <div class="header">
          <div class="title">ProCut Studio Workspace</div>
          <span class="badge">FREE ALL-ACCESS</span>
        </div>

        <div class="tab-bar">
          <button type="button" class="tab-btn active" data-tab="tabMedia">1. Media & Trim</button>
          <button type="button" class="tab-btn" data-tab="tabVoice">2. AI Voice</button>
          <button type="button" class="tab-btn" data-tab="tabCaptions">3. 15 Captions</button>
          <button type="button" class="tab-btn" data-tab="tabFx">4. Motion & BG</button>
          <button type="button" class="tab-btn" data-tab="tabAdjust">5. Adjust & 4K</button>
        </div>

        <form id="reelForm">
          <div id="tabMedia" class="tab-pane active">
            <div class="section-head first"><span class="section-title">Multi-Clip Timeline (Per-Clip Trim)</span></div>
            <div class="field">
              <label for="clipsInput">Add Video Clips (Order & Trim Each Clip Below)</label>
              <input id="clipsInput" type="file" accept="video/*" multiple />
            </div>
            <div id="clipList" class="clip-list"></div>

            <div class="grid-2">
              <div class="field"><label for="audioInput">Custom Voiceover Audio</label><input id="audioInput" type="file" accept="audio/*" /></div>
              <div class="field"><label for="bgmInput">Background Music (Auto-Ducking)</label><input id="bgmInput" type="file" accept="audio/*" /></div>
            </div>

            <div class="grid-3">
              <div class="field"><label for="logoInput">Channel Logo (PNG/JPG)</label><input id="logoInput" type="file" accept="image/*" /></div>
              <div class="field">
                <label for="logoPosSelect">Logo Corner</label>
                <select id="logoPosSelect">
                  <option value="top_right" selected>Top Right</option>
                  <option value="top_left">Top Left</option>
                  <option value="bottom_right">Bottom Right</option>
                  <option value="bottom_left">Bottom Left</option>
                </select>
              </div>
              <div class="field"><label>Logo Opacity (<span id="vLogoOp">78%</span>)</label><input id="logoOpacityInput" type="range" min="15" max="100" step="5" value="78" style="margin-top:8px;" /></div>
            </div>

            <div class="grid-2">
              <div class="field"><label for="hookInput">Opening Hook Banner</label><input id="hookInput" type="text" maxlength="60" value="WAIT FOR THIS..." /></div>
              <div class="field"><label for="ctaInput">Closing CTA Banner</label><input id="ctaInput" type="text" maxlength="45" value="FOLLOW FOR MORE" /></div>
            </div>
          </div>

          <div id="tabVoice" class="tab-pane">
            <div class="section-head first"><span class="section-title">Gemini Script, Native Voice & Audio VFX</span></div>
            <div class="ai-row">
              <input id="topicInput" type="text" placeholder="Topic (e.g. Mystery of Dyatlov Pass or Black Holes)" />
              <button id="genScriptBtn" type="button" class="btn-ai">AI Write</button>
            </div>
            <div class="grid-3">
              <div class="field">
                <label for="scriptLang">Language</label>
                <select id="scriptLang">
                  <option value="English" selected>English (US Viral)</option>
                  <option value="Hindi">Hindi (Devanagari)</option>
                  <option value="Hinglish">Hinglish (Roman)</option>
                </select>
              </div>
              <div class="field">
                <label for="scriptStyle">Tone</label>
                <select id="scriptStyle">
                  <option value="Mystery Suspense" selected>Mystery Suspense</option>
                  <option value="Space and Science Documentary">Space / Science</option>
                  <option value="Fast Viral Facts">Fast Viral Facts</option>
                </select>
              </div>
              <div class="field"><label for="geminiKeyInput">Gemini API Key</label><input id="geminiKeyInput" type="password" placeholder="Optional API Key" /></div>
            </div>

            <div class="field"><label for="scriptBox">Narration Script (Auto-Saved)</label><textarea id="scriptBox" placeholder="Type or AI-generate your narration script..."></textarea></div>

            <div class="grid-3">
              <div class="field">
                <label for="voiceEngineSelect">Voice Engine</label>
                <select id="voiceEngineSelect">
                  <option value="gemini" selected>Gemini Native AI</option>
                  <option value="edge">Free Neural Edge-TTS</option>
                </select>
              </div>
              <div class="field">
                <label for="geminiVoiceSelect">Gemini Voice</label>
                <select id="geminiVoiceSelect">
                  <option value="Charon" selected>Charon (Deep Bass)</option>
                  <option value="Fenrir">Fenrir (Bold Viral)</option>
                  <option value="Puck">Puck (Fast Engaging)</option>
                  <option value="Kore">Kore (Calm Story)</option>
                  <option value="Aoede">Aoede (Warm Clear)</option>
                </select>
              </div>
              <div class="field">
                <label for="voiceFxSelect">Pro Audio VFX</label>
                <select id="voiceFxSelect">
                  <option value="none" selected>Clean Studio</option>
                  <option value="deep_cinema">Deep Cinema Bass</option>
                  <option value="spiritual_reverb">Spiritual Reverb</option>
                  <option value="podcast_crisp">Podcast Crisp EQ</option>
                  <option value="radio_vintage">Radio Vintage</option>
                  <option value="dark_mystery">Dark Mystery Echo</option>
                </select>
              </div>
            </div>

            <div class="grid-3">
              <div class="field">
                <label for="voiceMoodSelect">Gemini Mood</label>
                <select id="voiceMoodSelect">
                  <option value="documentary_deep" selected>Hollywood Documentary</option>
                  <option value="mystery_suspense">Dark Mystery</option>
                  <option value="viral_energetic">High-Energy Viral</option>
                  <option value="calm_story">Calm Late-Night</option>
                </select>
              </div>
              <div class="field">
                <label for="aiVoiceSelect">Fallback Neural Voice</label>
                <select id="aiVoiceSelect">
                  <option value="en-US-ChristopherNeural" selected>US Deep Male</option>
                  <option value="en-US-AndrewNeural">US Crisp Male</option>
                  <option value="en-US-BrianNeural">US Documentary</option>
                  <option value="en-US-GuyNeural">US Storyteller</option>
                  <option value="en-US-AriaNeural">US Clear Female</option>
                  <option value="en-GB-RyanNeural">UK Cinematic Male</option>
                  <option value="hi-IN-MadhurNeural">Hindi Male (Madhur)</option>
                  <option value="hi-IN-SwaraNeural">Hindi Female (Swara)</option>
                </select>
              </div>
              <div class="field">
                <label for="voiceRateSelect">Neural Speed</label>
                <select id="voiceRateSelect">
                  <option value="-10%">Slow (-10%)</option>
                  <option value="-5%">Calm (-5%)</option>
                  <option value="+0%">Normal (0%)</option>
                  <option value="+10%" selected>Viral Fast (+10%)</option>
                  <option value="+15%">High Retention (+15%)</option>
                  <option value="+20%">Hyper (+20%)</option>
                </select>
              </div>
            </div>
            <input type="hidden" id="voicePitchSelect" value="+0Hz" />
            <button id="genMp3Btn" type="button" class="btn-mp3">Generate & Preview Standalone MP3</button>
            <div id="ttsPreview" class="tts-preview">
              <div id="ttsMeta" class="tts-meta">Voice ready</div>
              <audio id="ttsAudio" controls></audio>
              <a id="ttsDownload" class="tts-dl" download="procut_v8_voice.mp3">Download Voiceover MP3</a>
            </div>
          </div>

          <div id="tabCaptions" class="tab-pane">
            <div class="section-head first"><span class="section-title">15 Viral Captions + Pre-Render Spelling Editor</span></div>
            <button id="transcribeEditBtn" type="button" class="btn-sub">Pre-Transcribe Audio & Edit Caption Spelling</button>
            <div id="capEditorBox" class="cap-editor-box"></div>

            <input type="hidden" id="capStyleInput" value="hormozi_pro" />
            <div class="cap-grid" id="capGrid">
              <button type="button" class="cap-chip active" data-style="hormozi_pro"><span class="cap-sample s-hormozi">SECRET</span><span class="cap-label">1. Hormozi Pop</span></button>
              <button type="button" class="cap-chip" data-style="mrbeast_impact"><span class="cap-sample s-beast">INSANE!</span><span class="cap-label">2. Beast Impact</span></button>
              <button type="button" class="cap-chip" data-style="solid_yellow_box"><span class="cap-sample s-ybox">TRUTH</span><span class="cap-label">3. Yellow Box</span></button>
              <button type="button" class="cap-chip" data-style="solid_red_viral"><span class="cap-sample s-rpill">VIRAL</span><span class="cap-label">4. Red Pill</span></button>
              <button type="button" class="cap-chip" data-style="solid_purple_pop"><span class="cap-sample s-ppop">PRO</span><span class="cap-label">5. Purple Pop</span></button>
              <button type="button" class="cap-chip" data-style="neon_cyan_glow"><span class="cap-sample s-neon">HIDDEN</span><span class="cap-label">6. Neon Glow</span></button>
              <button type="button" class="cap-chip" data-style="karaoke_sweep"><span class="cap-sample s-karaoke">SWEEP</span><span class="cap-label">7. Karaoke Fill</span></button>
              <button type="button" class="cap-chip" data-style="single_word_slam"><span class="cap-sample s-slam">BOOM</span><span class="cap-label">8. Word Slam</span></button>
              <button type="button" class="cap-chip" data-style="kinetic_mono_pill"><span class="cap-sample s-kpill">CYBER</span><span class="cap-label">9. Kinetic Pill</span></button>
              <button type="button" class="cap-chip" data-style="glitch_rgb_split"><span class="cap-sample s-glitch">GLITCH</span><span class="cap-label">10. RGB Glitch</span></button>
              <button type="button" class="cap-chip" data-style="gradient_fire"><span class="cap-sample s-fire">FIRE</span><span class="cap-label">11. Fire Gradient</span></button>
              <button type="button" class="cap-chip" data-style="underline_bar"><span class="cap-sample s-under">CLEAN</span><span class="cap-label">12. Neon Line</span></button>
              <button type="button" class="cap-chip" data-style="newspaper_cut"><span class="cap-sample s-news">ARCHIVE</span><span class="cap-label">13. Newspaper</span></button>
              <button type="button" class="cap-chip" data-style="cinematic_serif"><span class="cap-sample s-serif">Story</span><span class="cap-label">14. Documentary</span></button>
              <button type="button" class="cap-chip" data-style="clean_glass_box"><span class="cap-sample s-glass">GLASS</span><span class="cap-label">15. Glass Bar</span></button>
            </div>

            <div class="grid-3">
              <div class="field">
                <label for="wordsModeSelect">Words Mode</label>
                <select id="wordsModeSelect">
                  <option value="all" selected>Show Full Line</option>
                  <option value="reveal_as_spoken">Reveal As Spoken</option>
                  <option value="dim_others">Dim Inactive Words</option>
                </select>
              </div>
              <div class="field">
                <label for="capSpeedSelect">Caption Pacing</label>
                <select id="capSpeedSelect">
                  <option value="slow">Slow Hold</option>
                  <option value="normal" selected>Normal Sync</option>
                  <option value="fast">Fast Snappy</option>
                </select>
              </div>
              <div class="field">
                <label for="capAnimSelect">Word Animation</label>
                <select id="capAnimSelect">
                  <option value="pop_bounce" selected>Pop Bounce</option>
                  <option value="slide_up">Slide Up Reveal</option>
                  <option value="fade_smooth">Smooth Fade</option>
                </select>
              </div>
            </div>

            <div class="grid-3">
              <div class="field">
                <label for="fontFamilySelect">Font Family</label>
                <select id="fontFamilySelect">
                  <option value="modern_bold" selected>Modern Black</option>
                  <option value="impact_heavy">Impact Heavy</option>
                  <option value="condensed_narrow">Condensed Tall</option>
                  <option value="editorial_serif">Editorial Serif</option>
                  <option value="tech_mono">Cyber Mono</option>
                </select>
              </div>
              <div class="field">
                <label for="capPosSelect">Position</label>
                <select id="capPosSelect">
                  <option value="bottom" selected>Lower Third</option>
                  <option value="center">Dead Center</option>
                  <option value="upper">Upper Area</option>
                </select>
              </div>
              <div class="field">
                <label for="stickerSelect">Viral Sticker</label>
                <select id="stickerSelect">
                  <option value="none" selected>No Sticker</option>
                  <option value="live_badge">LIVE Red Badge</option>
                  <option value="subscribe">SUBSCRIBE Outro</option>
                  <option value="like">LIKE & SAVE</option>
                </select>
              </div>
            </div>

            <div class="grid-3">
              <div class="field"><label for="textColorInput">Text Color</label><input id="textColorInput" type="color" value="#ffffff" /></div>
              <div class="field"><label for="highlightColorInput">Highlight</label><input id="highlightColorInput" type="color" value="#facc15" /></div>
              <div class="field"><label for="strokeColorInput">Outline</label><input id="strokeColorInput" type="color" value="#000000" /></div>
            </div>

            <div class="slider-grid">
              <div class="slider-item"><label>Outline Width <span id="vStroke">1.0x</span></label><input id="strokeScaleInput" type="range" min="0.4" max="2.0" step="0.1" value="1.0" /></div>
              <div class="slider-item"><label>Neon Text Glow <span id="vGlow">0</span></label><input id="glowRadiusInput" type="range" min="0" max="16" step="1" value="0" /></div>
            </div>
          </div>

          <div id="tabFx" class="tab-pane">
            <div class="section-head first"><span class="section-title">Instagram Edits Motion, Velocity, Wipes & Remove BG</span></div>
            <div class="grid-3">
              <div class="field">
                <label for="motionModeSelect">Edits Motion FX</label>
                <select id="motionModeSelect">
                  <option value="none" selected>None</option>
                  <option value="camera_pan">Camera Pan</option>
                  <option value="cinema_zoom">Cinema Zoom</option>
                  <option value="pulse">Beat Pulse</option>
                  <option value="explode">Explode Punch</option>
                  <option value="nod">Rhythm Nod</option>
                </select>
              </div>
              <div class="field">
                <label for="wipeModeSelect">In / Out Wipe</label>
                <select id="wipeModeSelect">
                  <option value="none" selected>None</option>
                  <option value="wipe_in_center">Wipe In Center</option>
                  <option value="wipe_out_center">Wipe Out Center</option>
                  <option value="blink_shut">Blink Shut Outro</option>
                  <option value="wipe_in_heart">Wipe In Heart</option>
                </select>
              </div>
              <div class="field">
                <label for="styleFxSelect">Style Overlay</label>
                <select id="styleFxSelect">
                  <option value="none" selected>Clean Sharp</option>
                  <option value="sparkle">Twinkle Sparkle</option>
                  <option value="blur">Dreamy Blur</option>
                  <option value="pixel">Retro Pixel</option>
                </select>
              </div>
            </div>

            <div class="grid-3">
              <div class="field">
                <label for="speedRampSelect">Velocity / Speed Ramp</label>
                <select id="speedRampSelect">
                  <option value="none" selected>Normal Speed</option>
                  <option value="velocity_beat">Velocity Beat</option>
                  <option value="slow_mo_drop">Mid Slow-Mo (0.5x)</option>
                  <option value="smooth_ramp">Smooth Ramp</option>
                </select>
              </div>
              <div class="field">
                <label for="bgModeSelect">AI Background Mode</label>
                <select id="bgModeSelect">
                  <option value="keep_original" selected>Keep Original</option>
                  <option value="replace_motion">Remove BG -> Grid</option>
                  <option value="subject_glow">Subject Rim Glow</option>
                </select>
              </div>
              <div class="field">
                <label for="fx3dSelect">3D / Map / Archive</label>
                <select id="fx3dSelect">
                  <option value="none" selected>Clean Video</option>
                  <option value="flight_map">Flight Map</option>
                  <option value="newspaper_headline">Newspaper Cutout</option>
                  <option value="3d_cube_ring">3D Cube + Orbit</option>
                  <option value="3d_tunnel">3D Warp Tunnel</option>
                  <option value="3d_card">3D Neon Frame</option>
                </select>
              </div>
            </div>

            <div class="grid-2">
              <div class="field"><label for="flightOriginInput">Flight Origin</label><input id="flightOriginInput" type="text" maxlength="18" value="NEW DELHI" /></div>
              <div class="field"><label for="flightDestInput">Flight Destination</label><input id="flightDestInput" type="text" maxlength="18" value="MOSCOW" /></div>
            </div>

            <div class="toggles">
              <label class="toggle"><input id="spectrumToggle" type="checkbox" /> Audio Spectrum</label>
              <label class="toggle"><input id="motionBlurToggle" type="checkbox" checked /> Motion Blur</label>
              <label class="toggle"><input id="behindToggle" type="checkbox" /> Text Behind Subject</label>
              <label class="toggle"><input id="rimToggle" type="checkbox" /> Subject Rim Glow</label>
              <label class="toggle"><input id="zoomToggle" type="checkbox" checked /> Zoom Punch</label>
              <label class="toggle"><input id="shakeToggle" type="checkbox" checked /> Beat Shake</label>
              <label class="toggle"><input id="rgbToggle" type="checkbox" checked /> RGB Glitch</label>
              <label class="toggle"><input id="sfxToggle" type="checkbox" checked /> Transition SFX</label>
            </div>
          </div>

          <div id="tabAdjust" class="tab-pane">
            <div class="section-head first">
              <span class="section-title">Export Quality, Color Filters & 12 Pro Adjust Sliders</span>
              <button id="resetAdjBtn" type="button" class="btn-reset">Reset Adjust</button>
            </div>
            <div class="grid-3">
              <div class="field">
                <label for="qualitySelect">Resolution</label>
                <select id="qualitySelect">
                  <option value="1080p" selected>1080p Full HD</option>
                  <option value="2k">2K QHD (1440x2560)</option>
                  <option value="4k">4K Ultra HD (2160x3840)</option>
                </select>
              </div>
              <div class="field">
                <label for="fpsSelect">FPS</label>
                <select id="fpsSelect">
                  <option value="24">24 FPS (Cinematic)</option>
                  <option value="30" selected>30 FPS (Fast)</option>
                  <option value="60">60 FPS (Smooth)</option>
                </select>
              </div>
              <div class="field">
                <label for="transitionSelect">Clip Transition</label>
                <select id="transitionSelect">
                  <option value="zoomin" selected>Zoom In Punch</option>
                  <option value="fadewhite">Flash White</option>
                  <option value="wipeleft">Whip Wipe Left</option>
                  <option value="smoothup">Smooth Slide Up</option>
                  <option value="circleopen">Circle Open</option>
                  <option value="radial">Radial Spin</option>
                  <option value="dissolve">Smooth Dissolve</option>
                  <option value="cut">Hard Beat Cut</option>
                </select>
              </div>
            </div>

            <div class="grid-2">
              <div class="field">
                <label for="gradeSelect">CapCut Color Filter</label>
                <select id="gradeSelect">
                  <option value="hdr_viral" selected>HDR Viral Crisp</option>
                  <option value="oppenheimer">Oppenheimer (Cinema)</option>
                  <option value="hollywood">Hollywood Blockbuster</option>
                  <option value="retro_print">Retro Print Film</option>
                  <option value="hd_dark">HD Dark Moody</option>
                  <option value="snow_blue">Snow Blue Cool</option>
                  <option value="cinematic_teal">Cinematic Teal-Orange</option>
                  <option value="cyber_neon">Cyber Neon Punch</option>
                  <option value="natural">Natural</option>
                  <option value="none">Manual Adjust Only</option>
                </select>
              </div>
              <div class="field">
                <label for="presetSelect">Accent Theme</label>
                <select id="presetSelect">
                  <option value="emerald_pro" selected>Emerald Pro</option>
                  <option value="cyber_dark">Cyber Cyan</option>
                  <option value="fast_hook">Fast Gold</option>
                  <option value="dark_mystery">Mystery Red</option>
                </select>
              </div>
            </div>

            <div class="slider-grid">
              <div class="slider-item"><label>Sharp Mode <span id="vSharp">0.80</span></label><input id="adjSharp" type="range" min="0" max="2.5" step="0.05" value="0.80" /></div>
              <div class="slider-item"><label>Clarity <span id="vClarity">0.00</span></label><input id="adjClarity" type="range" min="0" max="1.5" step="0.05" value="0.00" /></div>
              <div class="slider-item"><label>Brightness <span id="vBright">0.00</span></label><input id="adjBright" type="range" min="-0.35" max="0.35" step="0.02" value="0.00" /></div>
              <div class="slider-item"><label>Contrast <span id="vContrast">1.00</span></label><input id="adjContrast" type="range" min="0.60" max="1.80" step="0.02" value="1.00" /></div>
              <div class="slider-item"><label>Saturation <span id="vSat">1.00</span></label><input id="adjSat" type="range" min="0.00" max="2.20" step="0.05" value="1.00" /></div>
              <div class="slider-item"><label>Exposure <span id="vGamma">1.00</span></label><input id="adjGamma" type="range" min="0.60" max="1.80" step="0.02" value="1.00" /></div>
              <div class="slider-item"><label>Temperature <span id="vTemp">0.00</span></label><input id="adjTemp" type="range" min="-0.50" max="0.50" step="0.02" value="0.00" /></div>
              <div class="slider-item"><label>Highlights <span id="vHigh">0.00</span></label><input id="adjHigh" type="range" min="-0.50" max="0.50" step="0.02" value="0.00" /></div>
              <div class="slider-item"><label>Shadows <span id="vShadow">0.00</span></label><input id="adjShadow" type="range" min="-0.50" max="0.50" step="0.02" value="0.00" /></div>
              <div class="slider-item"><label>Vignette <span id="vVig">45%</span></label><input id="adjVig" type="range" min="0" max="100" step="5" value="45" /></div>
              <div class="slider-item"><label>Film Grain <span id="vGrain">0</span></label><input id="adjGrain" type="range" min="0" max="25" step="1" value="0" /></div>
            </div>

            <div class="toggles">
              <label class="toggle"><input id="denoiseToggle" type="checkbox" /> AI De-Noise</label>
              <label class="toggle"><input id="aiVoiceToggle" type="checkbox" checked /> AI Voiceover</label>
              <label class="toggle"><input id="capToggle" type="checkbox" checked /> Auto Captions</label>
              <label class="toggle"><input id="trimToggle" type="checkbox" checked /> Auto-Trim Tail</label>
            </div>
          </div>

          <button id="submitBtn" class="btn" type="submit">Render Pro Reel v8 (NVENC GPU)</button>
        </form>

        <div id="statusBox" class="status-box">
          <div id="statusText">Ready</div>
          <div class="bar-track"><div id="barFill" class="bar-fill"></div></div>
        </div>
      </div>

      <div class="card sticky-preview">
        <div class="header">
          <div class="title">Live 9:16 Stage</div>
          <span class="badge" id="resBadge">1080p • 30 FPS</span>
        </div>
        <div class="preview-frame">
          <div class="live-stage" id="liveStage">
            <div class="live-hook" id="liveHook">WAIT FOR THIS...</div>
            <div class="live-cap" id="liveCap">THE SECRET TRUTH</div>
            <div class="live-cta" id="liveCta">FOLLOW FOR MORE</div>
          </div>
          <video id="previewVideo" controls playsinline></video>
        </div>
        <a id="downloadBtn" class="btn btn-dl" download="procut_v8_pro.mp4">Download Final MP4</a>
        <div class="meta">
          <div><strong id="metaQuality">--</strong>Resolution</div>
          <div><strong id="metaEnc">--</strong>Encoder</div>
          <div><strong id="metaVoice">--</strong>Voice Engine</div>
          <div><strong id="metaDur">--</strong>Duration</div>
        </div>
      </div>
    </div>
  </div>

  <script>
    const form = document.getElementById("reelForm");
    const tabBtns = document.querySelectorAll(".tab-btn");
    const tabPanes = document.querySelectorAll(".tab-pane");
    const tplPills = document.querySelectorAll(".tpl-pill");
    const capStyleInput = document.getElementById("capStyleInput");
    const capChips = document.querySelectorAll(".cap-chip");
    const capEditorBox = document.getElementById("capEditorBox");

    const liveHook = document.getElementById("liveHook");
    const liveCap = document.getElementById("liveCap");
    const liveCta = document.getElementById("liveCta");
    const liveStage = document.getElementById("liveStage");

    const hookInput = document.getElementById("hookInput");
    const ctaInput = document.getElementById("ctaInput");
    const textColorInput = document.getElementById("textColorInput");
    const highlightColorInput = document.getElementById("highlightColorInput");
    const strokeColorInput = document.getElementById("strokeColorInput");
    const glowInput = document.getElementById("glowRadiusInput");
    const strokeInput = document.getElementById("strokeScaleInput");
    const logoOpacityInput = document.getElementById("logoOpacityInput");
    const scriptBox = document.getElementById("scriptBox");
    const qualitySelect = document.getElementById("qualitySelect");
    const fpsSelect = document.getElementById("fpsSelect");
    const resBadge = document.getElementById("resBadge");

    const clipsInput = document.getElementById("clipsInput");
    const clipListEl = document.getElementById("clipList");
    const submitBtn = document.getElementById("submitBtn");
    const statusBox = document.getElementById("statusBox");
    const statusText = document.getElementById("statusText");
    const barFill = document.getElementById("barFill");
    const previewVideo = document.getElementById("previewVideo");
    const downloadBtn = document.getElementById("downloadBtn");

    let selectedClips = [];
    let editedCaptions = [];
    let activePoll = null;
    let activeBlobUrl = null;
    let activeTtsUrl = null;
    let pollRetries = 0;
    const MAX_TOTAL_MB = 150;

    tabBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        tabBtns.forEach((b) => b.classList.remove("active"));
        tabPanes.forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(btn.dataset.tab).classList.add("active");
      });
    });

    const TEMPLATES = {
      spiritual: { cap: "cinematic_serif", font: "editorial_serif", grade: "hd_dark", vfx: "spiritual_reverb", motion: "cinema_zoom", styleFx: "sparkle", words: "dim_others", hl: "#facc15" },
      mystery: { cap: "newspaper_cut", font: "editorial_serif", grade: "oppenheimer", vfx: "dark_mystery", motion: "pulse", styleFx: "none", words: "reveal_as_spoken", hl: "#facc15" },
      space: { cap: "neon_cyan_glow", font: "tech_mono", grade: "cyber_neon", vfx: "deep_cinema", motion: "cinema_zoom", styleFx: "sparkle", words: "all", hl: "#22d3ee" },
      hyper: { cap: "hormozi_pro", font: "impact_heavy", grade: "hdr_viral", vfx: "podcast_crisp", motion: "explode", styleFx: "none", words: "all", hl: "#facc15" },
    };

    tplPills.forEach((pill) => {
      pill.addEventListener("click", () => {
        tplPills.forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        const t = TEMPLATES[pill.dataset.tpl];
        if (!t) return;
        selectCaptionStyle(t.cap);
        document.getElementById("fontFamilySelect").value = t.font;
        document.getElementById("gradeSelect").value = t.grade;
        document.getElementById("voiceFxSelect").value = t.vfx;
        document.getElementById("motionModeSelect").value = t.motion;
        document.getElementById("styleFxSelect").value = t.styleFx;
        document.getElementById("wordsModeSelect").value = t.words;
        highlightColorInput.value = t.hl;
        updateLiveStage();
        setStatus(`Applied 1-Click Template: ${pill.textContent}`, 100, "ok");
      });
    });

    function updateLiveStage() {
      liveHook.textContent = (hookInput.value.trim() || "WAIT FOR THIS...").toUpperCase();
      liveCta.textContent = (ctaInput.value.trim() || "FOLLOW FOR MORE").toUpperCase();
      liveHook.style.borderColor = highlightColorInput.value;
      liveHook.style.color = highlightColorInput.value;
      const g = Number(glowInput.value);
      const st = capStyleInput.value;
      liveCap.style.color = highlightColorInput.value;
      liveCap.style.background = "transparent";
      liveCap.style.border = "none";
      liveCap.style.textShadow = g > 0 ? `0 0 ${g * 1.4}px ${highlightColorInput.value}, 2px 2px 0 ${strokeColorInput.value}` : `2px 2px 0 ${strokeColorInput.value}`;
      if (st === "solid_yellow_box") { liveCap.style.background = highlightColorInput.value; liveCap.style.color = strokeColorInput.value; liveCap.style.textShadow = "none"; }
      else if (st === "solid_red_viral") { liveCap.style.background = "#ef4444"; liveCap.style.color = "#ffffff"; }
      else if (st === "solid_purple_pop") { liveCap.style.background = "#7c3aed"; liveCap.style.color = "#ffffff"; }
      else if (st === "newspaper_cut") { liveCap.style.background = "#f4ecd8"; liveCap.style.color = "#181614"; liveCap.style.textShadow = "none"; }
      else if (st === "clean_glass_box") { liveCap.style.background = "rgba(10, 16, 28, 0.85)"; liveCap.style.border = "1px solid rgba(148,163,184,0.4)"; }
      try {
        localStorage.setItem("procut_v8_draft", JSON.stringify({ script: scriptBox.value, hook: hookInput.value, cta: ctaInput.value, style: capStyleInput.value }));
      } catch (_) {}
    }

    try {
      const saved = JSON.parse(localStorage.getItem("procut_v8_draft") || "null");
      if (saved) {
        if (saved.script) scriptBox.value = saved.script;
        if (saved.hook) hookInput.value = saved.hook;
        if (saved.cta) ctaInput.value = saved.cta;
        if (saved.style) {
          capStyleInput.value = saved.style;
          capChips.forEach((c) => c.classList.toggle("active", c.dataset.style === saved.style));
        }
      }
    } catch (_) {}

    [hookInput, ctaInput, textColorInput, highlightColorInput, strokeColorInput, glowInput, scriptBox].forEach((el) => el.addEventListener("input", updateLiveStage));

    function selectCaptionStyle(styleKey) {
      capStyleInput.value = styleKey;
      capChips.forEach((c) => c.classList.toggle("active", c.dataset.style === styleKey));
      updateLiveStage();
    }
    capChips.forEach((chip) => chip.addEventListener("click", () => selectCaptionStyle(chip.dataset.style)));

    strokeInput.addEventListener("input", () => { document.getElementById("vStroke").textContent = `${Number(strokeInput.value).toFixed(1)}x`; });
    glowInput.addEventListener("input", () => { document.getElementById("vGlow").textContent = glowInput.value; updateLiveStage(); });
    logoOpacityInput.addEventListener("input", () => { document.getElementById("vLogoOp").textContent = `${logoOpacityInput.value}%`; });

    const sliders = [
      ["adjSharp", "vSharp", 0.8, (v) => Number(v).toFixed(2)],
      ["adjClarity", "vClarity", 0.0, (v) => Number(v).toFixed(2)],
      ["adjBright", "vBright", 0.0, (v) => Number(v).toFixed(2)],
      ["adjContrast", "vContrast", 1.0, (v) => Number(v).toFixed(2)],
      ["adjSat", "vSat", 1.0, (v) => Number(v).toFixed(2)],
      ["adjGamma", "vGamma", 1.0, (v) => Number(v).toFixed(2)],
      ["adjTemp", "vTemp", 0.0, (v) => Number(v).toFixed(2)],
      ["adjHigh", "vHigh", 0.0, (v) => Number(v).toFixed(2)],
      ["adjShadow", "vShadow", 0.0, (v) => Number(v).toFixed(2)],
      ["adjVig", "vVig", 45, (v) => `${v}%`],
      ["adjGrain", "vGrain", 0, (v) => `${v}`],
    ];
    sliders.forEach(([id, outId, , fmt]) => {
      const el = document.getElementById(id);
      const out = document.getElementById(outId);
      el.addEventListener("input", () => { out.textContent = fmt(el.value); });
    });
    document.getElementById("resetAdjBtn").addEventListener("click", () => {
      sliders.forEach(([id, outId, defVal, fmt]) => { document.getElementById(id).value = defVal; document.getElementById(outId).textContent = fmt(defVal); });
    });

    function updateBadge() { resBadge.textContent = `${qualitySelect.value.toUpperCase()} • ${fpsSelect.value} FPS`; }
    qualitySelect.addEventListener("change", updateBadge);
    fpsSelect.addEventListener("change", updateBadge);
    updateLiveStage();

    function setStatus(text, pct, mode = "") {
      statusBox.className = "status-box show " + mode;
      statusText.textContent = text;
      barFill.style.width = pct + "%";
    }
    function stopPolling() { if (activePoll) { clearInterval(activePoll); activePoll = null; } }

    function renderCaptionEditor() {
      capEditorBox.innerHTML = "";
      if (!editedCaptions.length) { capEditorBox.style.display = "none"; return; }
      capEditorBox.style.display = "block";
      editedCaptions.forEach((item, idx) => {
        const row = document.createElement("div");
        row.className = "cap-word-row";
        const sIn = document.createElement("input");
        sIn.type = "number"; sIn.step = "0.05"; sIn.value = item.start;
        sIn.onchange = () => { editedCaptions[idx].start = parseFloat(sIn.value) || 0; };
        const eIn = document.createElement("input");
        eIn.type = "number"; eIn.step = "0.05"; eIn.value = item.end;
        eIn.onchange = () => { editedCaptions[idx].end = parseFloat(eIn.value) || 0.2; };
        const wIn = document.createElement("input");
        wIn.type = "text"; wIn.value = item.word;
        wIn.oninput = () => { editedCaptions[idx].word = wIn.value; };
        row.append(sIn, eIn, wIn);
        capEditorBox.append(row);
      });
    }

    document.getElementById("transcribeEditBtn").addEventListener("click", async () => {
      const audioFile = document.getElementById("audioInput").files[0] || (selectedClips[0] ? selectedClips[0].file : null);
      if (!audioFile) { setStatus("Upload a video clip or audio file first to pre-transcribe.", 0, "error"); return; }
      const btn = document.getElementById("transcribeEditBtn");
      btn.disabled = true;
      setStatus("Transcribing on GPU for spelling editor...", 40);
      try {
        const fd = new FormData();
        fd.append("media", audioFile);
        const res = await fetch("/api/transcribe", { method: "POST", body: fd });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Transcription failed.");
        editedCaptions = data.words || [];
        renderCaptionEditor();
        setStatus(`Loaded ${editedCaptions.length} words! Fix any spelling above before rendering.`, 100, "ok");
      } catch (err) {
        setStatus("Transcribe Error: " + err.message, 0, "error");
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("genScriptBtn").addEventListener("click", async () => {
      const topic = document.getElementById("topicInput").value.trim();
      if (!topic) { setStatus("Please enter a topic first.", 0, "error"); return; }
      const btn = document.getElementById("genScriptBtn");
      btn.disabled = true;
      setStatus("Writing viral hook & script with Gemini AI...", 20);
      try {
        const res = await fetch("/api/generate-script", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            topic,
            language: document.getElementById("scriptLang").value,
            style: document.getElementById("scriptStyle").value,
            api_key: document.getElementById("geminiKeyInput").value.trim(),
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Script generation failed.");
        if (data.script) scriptBox.value = data.script;
        if (data.hook) hookInput.value = data.hook;
        if (data.cta) ctaInput.value = data.cta;
        updateLiveStage();
        setStatus("AI script ready!", 100, "ok");
      } catch (err) {
        setStatus("AI Script Error: " + err.message, 0, "error");
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("genMp3Btn").addEventListener("click", async () => {
      const text = scriptBox.value.trim();
      if (!text) { setStatus("Type or generate a script first.", 0, "error"); return; }
      const btn = document.getElementById("genMp3Btn");
      btn.disabled = true;
      setStatus("Generating Gemini / Neural voiceover MP3...", 35);
      try {
        const res = await fetch("/api/tts", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            text,
            voice_engine: document.getElementById("voiceEngineSelect").value,
            gemini_voice: document.getElementById("geminiVoiceSelect").value,
            voice_mood: document.getElementById("voiceMoodSelect").value,
            gemini_key: document.getElementById("geminiKeyInput").value.trim(),
            voice: document.getElementById("aiVoiceSelect").value,
            rate: document.getElementById("voiceRateSelect").value,
            pitch: document.getElementById("voicePitchSelect").value,
          }),
        });
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || "Voice synthesis failed.");
        }
        const blob = await res.blob();
        if (activeTtsUrl) URL.revokeObjectURL(activeTtsUrl);
        activeTtsUrl = URL.createObjectURL(blob);
        document.getElementById("ttsAudio").src = activeTtsUrl;
        document.getElementById("ttsDownload").href = activeTtsUrl;
        document.getElementById("ttsMeta").textContent = "Generated via: " + (res.headers.get("X-Voice-Source") || "AI Voice");
        document.getElementById("ttsPreview").style.display = "block";
        setStatus("Voiceover MP3 ready!", 100, "ok");
      } catch (err) {
        setStatus("Voiceover Error: " + err.message, 0, "error");
      } finally {
        btn.disabled = false;
      }
    });

    function renderClipList() {
      clipListEl.innerHTML = "";
      selectedClips.forEach((entry, idx) => {
        const row = document.createElement("div");
        row.className = "clip-item";

        const top = document.createElement("div");
        top.className = "clip-top";
        const name = document.createElement("span");
        name.className = "clip-name";
        name.textContent = `${idx + 1}. ${entry.file.name} (${(entry.file.size / (1024 * 1024)).toFixed(1)} MB)`;
        const actions = document.createElement("div");
        actions.className = "clip-actions";

        const upBtn = document.createElement("button");
        upBtn.type = "button"; upBtn.className = "mini-btn"; upBtn.textContent = "Up"; upBtn.disabled = idx === 0;
        upBtn.onclick = () => { [selectedClips[idx - 1], selectedClips[idx]] = [selectedClips[idx], selectedClips[idx - 1]]; renderClipList(); };

        const dnBtn = document.createElement("button");
        dnBtn.type = "button"; dnBtn.className = "mini-btn"; dnBtn.textContent = "Dn"; dnBtn.disabled = idx === selectedClips.length - 1;
        dnBtn.onclick = () => { [selectedClips[idx + 1], selectedClips[idx]] = [selectedClips[idx], selectedClips[idx + 1]]; renderClipList(); };

        const delBtn = document.createElement("button");
        delBtn.type = "button"; delBtn.className = "mini-btn del"; delBtn.textContent = "X";
        delBtn.onclick = () => { selectedClips.splice(idx, 1); renderClipList(); };

        actions.append(upBtn, dnBtn, delBtn);
        top.append(name, actions);

        const trimRow = document.createElement("div");
        trimRow.className = "clip-trim";
        const sIn = document.createElement("input");
        sIn.type = "number"; sIn.min = "0"; sIn.step = "0.1"; sIn.placeholder = "Start (sec, e.g. 0)"; sIn.value = entry.start || "";
        sIn.oninput = () => { selectedClips[idx].start = parseFloat(sIn.value) || 0; };
        const eIn = document.createElement("input");
        eIn.type = "number"; eIn.min = "0"; eIn.step = "0.1"; eIn.placeholder = "End (sec, 0=full)"; eIn.value = entry.end || "";
        eIn.oninput = () => { selectedClips[idx].end = parseFloat(eIn.value) || 0; };
        trimRow.append(sIn, eIn);

        row.append(top, trimRow);
        clipListEl.append(row);
      });
    }

    clipsInput.addEventListener("change", () => {
      for (const f of Array.from(clipsInput.files || [])) selectedClips.push({ file: f, start: 0, end: 0 });
      clipsInput.value = "";
      renderClipList();
    });

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      stopPolling();
      pollRetries = 0;

      const audioFile = document.getElementById("audioInput").files[0];
      const bgmFile = document.getElementById("bgmInput").files[0];
      const logoFile = document.getElementById("logoInput").files[0];

      let totalBytes = selectedClips.reduce((acc, c) => acc + c.file.size, 0);
      if (audioFile) totalBytes += audioFile.size;
      if (bgmFile) totalBytes += bgmFile.size;
      if (logoFile) totalBytes += logoFile.size;

      if (totalBytes > MAX_TOTAL_MB * 1024 * 1024) {
        setStatus("Total media exceeds 150MB. Please trim or remove a clip.", 0, "error");
        return;
      }

      const fd = new FormData();
      const trimsMeta = [];
      for (const c of selectedClips) {
        fd.append("clips", c.file);
        trimsMeta.push({ start: c.start || 0, end: c.end || 0 });
      }
      fd.append("clip_trims_json", JSON.stringify(trimsMeta));
      if (editedCaptions.length > 0) fd.append("custom_captions_json", JSON.stringify(editedCaptions));
      if (audioFile) fd.append("audio", audioFile);
      if (bgmFile) fd.append("bgm", bgmFile);
      if (logoFile) fd.append("logo", logoFile);

      const fields = {
        logo_pos: document.getElementById("logoPosSelect").value,
        logo_opacity: (Number(logoOpacityInput.value) / 100.0).toFixed(2),
        script_text: scriptBox.value,
        use_ai_voice: document.getElementById("aiVoiceToggle").checked ? "true" : "false",
        voice_engine: document.getElementById("voiceEngineSelect").value,
        gemini_voice: document.getElementById("geminiVoiceSelect").value,
        voice_mood: document.getElementById("voiceMoodSelect").value,
        gemini_key: document.getElementById("geminiKeyInput").value.trim(),
        ai_voice: document.getElementById("aiVoiceSelect").value,
        voice_rate: document.getElementById("voiceRateSelect").value,
        voice_pitch: document.getElementById("voicePitchSelect").value,
        voice_fx: document.getElementById("voiceFxSelect").value,
        quality: qualitySelect.value,
        fps: fpsSelect.value,
        preset: document.getElementById("presetSelect").value,
        color_grade: document.getElementById("gradeSelect").value,
        transition: document.getElementById("transitionSelect").value,
        speed_ramp: document.getElementById("speedRampSelect").value,
        motion_mode: document.getElementById("motionModeSelect").value,
        wipe_mode: document.getElementById("wipeModeSelect").value,
        style_fx: document.getElementById("styleFxSelect").value,
        sticker_type: document.getElementById("stickerSelect").value,
        enable_spectrum: document.getElementById("spectrumToggle").checked ? "true" : "false",
        enable_motion_blur: document.getElementById("motionBlurToggle").checked ? "true" : "false",
        fx_3d: document.getElementById("fx3dSelect").value,
        flight_origin: document.getElementById("flightOriginInput").value,
        flight_dest: document.getElementById("flightDestInput").value,
        bg_mode: document.getElementById("bgModeSelect").value,
        text_behind_subject: document.getElementById("behindToggle").checked ? "true" : "false",
        subject_rim_glow: document.getElementById("rimToggle").checked ? "true" : "false",
        caption_style: capStyleInput.value,
        font_family: document.getElementById("fontFamilySelect").value,
        cap_anim: document.getElementById("capAnimSelect").value,
        words_mode: document.getElementById("wordsModeSelect").value,
        cap_speed: document.getElementById("capSpeedSelect").value,
        text_color: textColorInput.value,
        highlight_color: highlightColorInput.value,
        stroke_color: strokeColorInput.value,
        stroke_scale: strokeInput.value,
        glow_radius: glowInput.value,
        caption_pos: document.getElementById("capPosSelect").value,
        hook_text: hookInput.value,
        cta_text: ctaInput.value,
        enable_captions: document.getElementById("capToggle").checked ? "true" : "false",
        enable_zoom: document.getElementById("zoomToggle").checked ? "true" : "false",
        enable_shake: document.getElementById("shakeToggle").checked ? "true" : "false",
        enable_rgb: document.getElementById("rgbToggle").checked ? "true" : "false",
        enable_sfx: document.getElementById("sfxToggle").checked ? "true" : "false",
        trim_tail: document.getElementById("trimToggle").checked ? "true" : "false",
        adj_sharpness: document.getElementById("adjSharp").value,
        adj_clarity: document.getElementById("adjClarity").value,
        adj_brightness: document.getElementById("adjBright").value,
        adj_contrast: document.getElementById("adjContrast").value,
        adj_saturation: document.getElementById("adjSat").value,
        adj_gamma: document.getElementById("adjGamma").value,
        adj_temp: document.getElementById("adjTemp").value,
        adj_highlights: document.getElementById("adjHigh").value,
        adj_shadows: document.getElementById("adjShadow").value,
        adj_grain: document.getElementById("adjGrain").value,
        adj_vignette: (Number(document.getElementById("adjVig").value) / 100.0).toFixed(2),
        adj_denoise: document.getElementById("denoiseToggle").checked ? "true" : "false",
      };
      Object.entries(fields).forEach(([k, v]) => fd.append(k, v));

      submitBtn.disabled = true;
      downloadBtn.style.display = "none";
      setStatus("Uploading project to NVENC GPU engine...", 14);

      try {
        const startRes = await fetch("/api/render", { method: "POST", body: fd });
        const startData = await startRes.json();
        if (!startRes.ok) throw new Error(startData.detail || "Failed to start render.");

        const jobId = startData.job_id;
        let fakePct = 24;
        setStatus("Rendering v8 Pro timeline, NVENC GPU & sidechain audio...", fakePct);

        activePoll = setInterval(async () => {
          try {
            const stRes = await fetch(`/api/status/${encodeURIComponent(jobId)}`);
            const stData = await stRes.json();
            pollRetries = 0;

            if (stData.status === "running") {
              fakePct = Math.min(91, fakePct + 4);
              setStatus("Compositing 9:16 layers & mastering studio audio...", fakePct);
              return;
            }
            if (stData.status === "failed") {
              stopPolling();
              submitBtn.disabled = false;
              setStatus("Render failed: " + (stData.error || "Unknown error"), 0, "error");
              return;
            }
            if (stData.status === "completed") {
              stopPolling();
              setStatus("Downloading finished MP4...", 96);
              const vidRes = await fetch(`/api/video/${encodeURIComponent(jobId)}`);
              if (!vidRes.ok) throw new Error("Could not fetch finished video.");
              const blob = await vidRes.blob();

              if (activeBlobUrl) URL.revokeObjectURL(activeBlobUrl);
              activeBlobUrl = URL.createObjectURL(blob);

              previewVideo.src = activeBlobUrl;
              previewVideo.style.display = "block";
              liveStage.style.visibility = "hidden";

              downloadBtn.href = activeBlobUrl;
              downloadBtn.style.display = "block";

              if (stData.summary) {
                document.getElementById("metaQuality").textContent = stData.summary.quality;
                document.getElementById("metaEnc").textContent = stData.summary.encoder;
                document.getElementById("metaVoice").textContent = stData.summary.voice_source;
                document.getElementById("metaDur").textContent = stData.summary.duration_sec + "s";
              }
              setStatus("Pro Reel v8 Ready! Preview or download below.", 100, "ok");
              submitBtn.disabled = false;
            }
          } catch (pollErr) {
            pollRetries += 1;
            if (pollRetries <= 8) {
              setStatus(`Network hiccup — auto-retrying (${pollRetries}/8)...`, fakePct);
              return;
            }
            stopPolling();
            submitBtn.disabled = false;
            setStatus("Connection lost: " + pollErr.message, 0, "error");
          }
        }, 2500);
      } catch (err) {
        submitBtn.disabled = false;
        setStatus("Error: " + err.message, 0, "error");
      }
    });
  </script>
</body>
</html>
"""


@app.function(image=web_image, timeout=900)
@modal.asgi_app()
def studio_v8_pro_web():
    import httpx
    from fastapi import FastAPI, File, Form, HTTPException, UploadFile
    from fastapi.responses import HTMLResponse, JSONResponse, Response
    from pydantic import BaseModel

    api = FastAPI(title="ProCut AI Reel Studio v8 Pro")
    max_total_bytes = 150 * 1024 * 1024

    class ScriptRequest(BaseModel):
        topic: str
        language: str = "English"
        style: str = "Mystery Suspense"
        api_key: str = ""

    class TtsRequest(BaseModel):
        text: str
        voice_engine: str = "gemini"
        gemini_voice: str = "Charon"
        voice_mood: str = "documentary_deep"
        gemini_key: str = ""
        voice: str = "en-US-ChristopherNeural"
        rate: str = "+10%"
        pitch: str = "+0Hz"

    @api.get("/api/health")
    async def health():
        return JSONResponse({"status": "ok", "version": "v8-pro", "mode": STUDIO_LAUNCH_MODE})

    @api.get("/", response_class=HTMLResponse)
    async def index():
        return STUDIO_V8_HTML

    @api.post("/api/transcribe")
    async def transcribe_endpoint(media: UploadFile = File(...), lang_hint: str = Form(default="")):
        data = await media.read()
        if not data or len(data) > max_total_bytes:
            raise HTTPException(status_code=400, detail="Invalid media size.")
        ext = Path(media.filename or "audio.mp3").suffix or ".mp3"
        words = ProReelEngineV8Pro().transcribe_preview.remote(data, ext, lang_hint)
        return JSONResponse({"words": words})

    @api.post("/api/tts")
    async def standalone_tts(req: TtsRequest):
        clean_text = req.text.strip()
        if not clean_text:
            raise HTTPException(status_code=400, detail="Script text cannot be empty.")
        with tempfile.TemporaryDirectory(prefix="tts_v8_") as tmp_dir:
            out_mp3 = Path(tmp_dir) / "voice.mp3"
            ok, source_label, _ = synthesize_studio_voice(
                clean_text, req.voice_engine, req.gemini_voice, req.voice_mood,
                req.gemini_key, req.voice, req.rate, req.pitch, out_mp3,
            )
            if not ok:
                raise HTTPException(status_code=500, detail="Voice synthesis failed.")
            return Response(
                content=out_mp3.read_bytes(),
                media_type="audio/mpeg",
                headers={
                    "Content-Disposition": 'attachment; filename="procut_v8_voice.mp3"',
                    "X-Voice-Source": source_label,
                },
            )

    @api.post("/api/generate-script")
    async def generate_script(req: ScriptRequest):
        key = req.api_key.strip() or os.environ.get("GEMINI_API_KEY", "").strip()
        if not key:
            raise HTTPException(status_code=400, detail="Enter your Gemini API key or type your script manually.")

        prompt = (
            f"Write a high-retention 35-second vertical Instagram Reel / YouTube Short voiceover script "
            f"about: '{req.topic}'. Style: {req.style}. Language: {req.language}. "
            f"Start with a pattern-interrupt hook in the first sentence, use short punchy sentences, "
            f"no stage directions, no markdown, no emojis. "
            f"Return ONLY valid JSON with keys: "
            f"'hook' (max 5 words uppercase banner), "
            f"'script' (spoken narration text only, 75-100 words), "
            f"'cta' (max 4 words uppercase closing banner)."
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.8},
        }
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, json=payload)
            if resp.status_code != 200:
                raise HTTPException(status_code=resp.status_code, detail="Gemini API rejected request. Check key/quota.")
            parsed = json.loads(resp.json()["candidates"][0]["content"]["parts"][0]["text"])
            return JSONResponse(
                {
                    "hook": str(parsed.get("hook", "WAIT FOR THIS..."))[:60],
                    "script": str(parsed.get("script", "")).strip(),
                    "cta": str(parsed.get("cta", "FOLLOW FOR MORE"))[:45],
                }
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to parse AI script: {exc}")

    @api.post("/api/render")
    async def start_render(
        clips: list[UploadFile] = File(default=[]),
        clip_trims_json: str = Form(default="[]"),
        custom_captions_json: str = Form(default=""),
        audio: UploadFile | None = File(default=None),
        bgm: UploadFile | None = File(default=None),
        logo: UploadFile | None = File(default=None),
        logo_pos: str = Form(default="top_right"),
        logo_opacity: float = Form(default=0.78),
        script_text: str = Form(default=""),
        use_ai_voice: bool = Form(default=False),
        voice_engine: str = Form(default="gemini"),
        gemini_voice: str = Form(default="Charon"),
        voice_mood: str = Form(default="documentary_deep"),
        gemini_key: str = Form(default=""),
        ai_voice: str = Form(default="en-US-ChristopherNeural"),
        voice_rate: str = Form(default="+10%"),
        voice_pitch: str = Form(default="+0Hz"),
        voice_fx: str = Form(default="none"),
        quality: str = Form(default="1080p"),
        fps: int = Form(default=30),
        preset: str = Form(default="emerald_pro"),
        color_grade: str = Form(default="hdr_viral"),
        transition: str = Form(default="zoomin"),
        speed_ramp: str = Form(default="none"),
        motion_mode: str = Form(default="none"),
        wipe_mode: str = Form(default="none"),
        style_fx: str = Form(default="none"),
        sticker_type: str = Form(default="none"),
        enable_spectrum: bool = Form(default=False),
        enable_motion_blur: bool = Form(default=True),
        fx_3d: str = Form(default="none"),
        flight_origin: str = Form(default="NEW DELHI"),
        flight_dest: str = Form(default="MOSCOW"),
        bg_mode: str = Form(default="keep_original"),
        text_behind_subject: bool = Form(default=False),
        subject_rim_glow: bool = Form(default=False),
        caption_style: str = Form(default="hormozi_pro"),
        font_family: str = Form(default="modern_bold"),
        cap_anim: str = Form(default="pop_bounce"),
        words_mode: str = Form(default="all"),
        cap_speed: str = Form(default="normal"),
        text_color: str = Form(default="#FFFFFF"),
        highlight_color: str = Form(default="#FACC15"),
        stroke_color: str = Form(default="#000000"),
        stroke_scale: float = Form(default=1.0),
        glow_radius: int = Form(default=0),
        caption_pos: str = Form(default="bottom"),
        hook_text: str = Form(default="WAIT FOR THIS..."),
        cta_text: str = Form(default="FOLLOW FOR MORE"),
        enable_captions: bool = Form(default=True),
        enable_zoom: bool = Form(default=True),
        enable_shake: bool = Form(default=True),
        enable_rgb: bool = Form(default=True),
        enable_sfx: bool = Form(default=True),
        trim_tail: bool = Form(default=True),
        adj_brightness: float = Form(default=0.0),
        adj_contrast: float = Form(default=1.0),
        adj_saturation: float = Form(default=1.0),
        adj_gamma: float = Form(default=1.0),
        adj_sharpness: float = Form(default=0.8),
        adj_clarity: float = Form(default=0.0),
        adj_temp: float = Form(default=0.0),
        adj_highlights: float = Form(default=0.0),
        adj_shadows: float = Form(default=0.0),
        adj_grain: int = Form(default=0),
        adj_vignette: float = Form(default=0.45),
        adj_denoise: bool = Form(default=False),
    ):
        try:
            trims_list = json.loads(clip_trims_json)
            if not isinstance(trims_list, list):
                trims_list = []
        except ValueError:
            trims_list = []

        total_size = 0
        clips_payload: list[tuple[bytes, str, float, float]] = []

        for idx, clip in enumerate(clips):
            if clip and clip.filename:
                data = await clip.read()
                if len(data) > 0:
                    total_size += len(data)
                    if total_size > max_total_bytes:
                        raise HTTPException(status_code=413, detail="Total upload exceeds 150MB limit.")
                    meta = trims_list[idx] if idx < len(trims_list) and isinstance(trims_list[idx], dict) else {}
                    ts = float(meta.get("start", 0.0) or 0.0)
                    te = float(meta.get("end", 0.0) or 0.0)
                    clips_payload.append((data, Path(clip.filename).suffix or ".mp4", ts, te))

        a_bytes, a_ext = None, ".mp3"
        if audio and audio.filename:
            data = await audio.read()
            if len(data) > 0:
                total_size += len(data)
                if total_size > max_total_bytes:
                    raise HTTPException(status_code=413, detail="Total upload exceeds 150MB limit.")
                a_bytes, a_ext = data, Path(audio.filename).suffix or ".mp3"

        b_bytes, b_ext = None, ".mp3"
        if bgm and bgm.filename:
            data = await bgm.read()
            if len(data) > 0:
                total_size += len(data)
                if total_size > max_total_bytes:
                    raise HTTPException(status_code=413, detail="Total upload exceeds 150MB limit.")
                b_bytes, b_ext = data, Path(bgm.filename).suffix or ".mp3"

        l_bytes, l_ext = None, ".png"
        if logo and logo.filename:
            data = await logo.read()
            if len(data) > 0:
                total_size += len(data)
                if total_size > max_total_bytes:
                    raise HTTPException(status_code=413, detail="Total upload exceeds 150MB limit.")
                l_bytes, l_ext = data, Path(logo.filename).suffix or ".png"

        call = ProReelEngineV8Pro().render_reel.spawn(
            clips_data=clips_payload if clips_payload else None,
            audio_bytes=a_bytes, audio_ext=a_ext,
            bgm_bytes=b_bytes, bgm_ext=b_ext,
            logo_bytes=l_bytes, logo_ext=l_ext,
            logo_pos=logo_pos, logo_opacity=logo_opacity,
            script_text=script_text, custom_captions_json=custom_captions_json,
            use_ai_voice=use_ai_voice, voice_engine=voice_engine,
            gemini_voice=gemini_voice, voice_mood=voice_mood, gemini_key=gemini_key,
            ai_voice=ai_voice, voice_rate=voice_rate, voice_pitch=voice_pitch,
            voice_fx=voice_fx, quality=quality, fps=fps, preset=preset,
            color_grade=color_grade, transition=transition, speed_ramp=speed_ramp,
            motion_mode=motion_mode, wipe_mode=wipe_mode, style_fx=style_fx,
            sticker_type=sticker_type, enable_spectrum=enable_spectrum,
            enable_motion_blur=enable_motion_blur, fx_3d=fx_3d,
            flight_origin=flight_origin, flight_dest=flight_dest,
            bg_mode=bg_mode, text_behind_subject=text_behind_subject,
            subject_rim_glow=subject_rim_glow, caption_style=caption_style,
            font_family=font_family, cap_anim=cap_anim, words_mode=words_mode,
            cap_speed=cap_speed, text_color=text_color, highlight_color=highlight_color,
            stroke_color=stroke_color, stroke_scale=stroke_scale, glow_radius=glow_radius,
            caption_pos=caption_pos, enable_captions=enable_captions,
            enable_zoom=enable_zoom, enable_shake=enable_shake,
            enable_rgb=enable_rgb, enable_sfx=enable_sfx, trim_tail=trim_tail,
            hook_text=hook_text, cta_text=cta_text,
            adj_brightness=adj_brightness, adj_contrast=adj_contrast,
            adj_saturation=adj_saturation, adj_gamma=adj_gamma,
            adj_sharpness=adj_sharpness, adj_clarity=adj_clarity,
            adj_temp=adj_temp, adj_highlights=adj_highlights,
            adj_shadows=adj_shadows, adj_grain=adj_grain,
            adj_vignette=adj_vignette, adj_denoise=adj_denoise,
        )
        return JSONResponse({"job_id": call.object_id})

    @api.get("/api/status/{job_id}")
    async def check_status(job_id: str):
        try:
            call = modal.FunctionCall.from_id(job_id)
            result = call.get(timeout=0)
            return JSONResponse({"status": "completed", "summary": result.get("summary", {})})
        except TimeoutError:
            return JSONResponse({"status": "running"})
        except Exception as exc:
            return JSONResponse({"status": "failed", "error": str(exc)})

    @api.get("/api/video/{job_id}")
    async def fetch_video(job_id: str):
        try:
            call = modal.FunctionCall.from_id(job_id)
            result = call.get(timeout=5)
            return Response(content=result["video_bytes"], media_type="video/mp4")
        except Exception as exc:
            raise HTTPException(status_code=404, detail=f"Video unavailable: {exc}")

    return api


@app.local_entrypoint()
def main(
    script_text: str = "In 1959, nine hikers vanished in the Ural Mountains. Nobody ever solved the truth.",
    video_file: str = "",
    motion_mode: str = "cinema_zoom",
    voice_fx: str = "deep_cinema",
    quality: str = "1080p",
    fps: int = 30,
):
    clips = None
    if video_file and Path(video_file).exists():
        p = Path(video_file)
        clips = [(p.read_bytes(), p.suffix or ".mp4", 0.0, 0.0)]

    result = ProReelEngineV8Pro().render_reel.remote(
        clips_data=clips,
        script_text=script_text,
        use_ai_voice=True,
        voice_engine="gemini",
        motion_mode=motion_mode,
        voice_fx=voice_fx,
        quality=quality,
        fps=fps,
    )
    out = Path(f"procut_v8_pro_{quality}.mp4")
    out.write_bytes(result["video_bytes"])
    print(f"Saved: {out.resolve()} | Summary: {result['summary']}")
