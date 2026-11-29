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
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>ProCut Reels</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#fff;color:#111}
button{font:inherit;cursor:pointer;border:0;background:none;color:inherit}
.screen{display:none;min-height:100vh}.screen.on{display:block}
#home{padding:20px 16px 110px}
#home h1{font-size:30px;margin:8px 0 18px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.card{aspect-ratio:9/16;border-radius:14px;background:#111;overflow:hidden;position:relative}
.card video{width:100%;height:100%;object-fit:cover}
.card.new{background:#f2f3f5;display:flex;align-items:center;justify-content:center;font-size:40px;color:#888}
.fab{position:fixed;right:20px;bottom:24px;width:68px;height:68px;border-radius:20px;background:#0b0b0f;color:#fff;font-size:36px;box-shadow:0 6px 20px #0004}
.hint{color:#888;font-size:14px;margin-top:18px}
#editor{background:#0b0d12;color:#fff;height:100vh;overflow:hidden;position:relative}
#editor.on{display:flex;flex-direction:column}
.top{display:flex;align-items:center;gap:12px;padding:14px 14px 8px}
.top .t{flex:1;font-weight:600;font-size:18px}
.chip{padding:8px 12px;border-radius:10px;background:#1c2029;font-weight:600}
.next{background:#fff;color:#000;padding:11px 18px;border-radius:14px;font-weight:700}
.stage{flex:1;min-height:0;display:flex;justify-content:center;padding:6px 0}
.phone{height:100%;aspect-ratio:9/16;max-width:94vw;border-radius:16px;background:#1a1d25;position:relative;overflow:hidden}
.phone video{width:100%;height:100%;object-fit:cover}
.ov{position:absolute;left:0;right:0;text-align:center;font-weight:800;padding:0 14px;text-shadow:0 2px 8px #000}
#ovHook{top:9%;font-size:20px;color:#facc15}#ovCap{bottom:20%;font-size:26px}#ovCta{bottom:7%;font-size:15px}
.empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#778;text-align:center;padding:30px}
.tl{padding:8px 0 4px;overflow-x:auto;white-space:nowrap}
.tl .c{display:inline-block;width:62px;height:86px;border-radius:10px;background:#222;margin-left:8px;position:relative;overflow:hidden;vertical-align:top}
.tl .c.sel{outline:2px solid #fff}.tl video{width:100%;height:100%;object-fit:cover}
.tl .c b{position:absolute;bottom:2px;left:4px;font-size:10px;background:#000a;padding:0 3px;border-radius:4px}
.tl .add{background:#fff;color:#000;font-size:30px;text-align:center;line-height:86px}
.bar{display:flex;overflow-x:auto;gap:4px;padding:6px 6px calc(10px + env(safe-area-inset-bottom))}
.bar button{flex:0 0 auto;min-width:78px;padding:8px 6px;font-size:13px;color:#dde}
.bar i{display:block;font-style:normal;font-size:24px;margin-bottom:2px}
.bar i svg{width:22px;height:22px;margin:0 auto;display:block}
#sheet{position:absolute;left:0;right:0;bottom:0;max-height:68%;overflow:auto;background:#fff;color:#111;border-radius:22px 22px 0 0;padding:18px 16px 28px;transform:translateY(105%);transition:.25s;z-index:5}
#sheet.on{transform:none}
#sheet h3{margin:0 0 12px;font-size:19px}
label{display:block;font-size:13px;color:#666;margin:12px 0 5px}
input[type=text],input[type=password],input[type=number],select,textarea{width:100%;padding:12px;border:1px solid #dcdfe4;border-radius:12px;font:inherit;background:#f7f8fa}
textarea{min-height:110px}
.row{display:flex;gap:10px}.row>*{flex:1}
.btn{display:block;width:100%;margin-top:14px;padding:14px;border-radius:14px;background:#111;color:#fff;font-weight:700;text-align:center}
.btn.alt{background:#eef0f3;color:#111}
.pills{display:flex;flex-wrap:wrap;gap:8px}
.pills button{padding:9px 13px;border-radius:999px;background:#eef0f3;font-weight:600;font-size:14px}
.pills button.on{background:#111;color:#fff}
.tog{display:flex;justify-content:space-between;align-items:center;padding:10px 0;font-weight:600}
.tog input{width:22px;height:22px}
#msg{margin-top:12px;font-size:14px;color:#555}#msg.err{color:#d00}
.bg{position:absolute;inset:0;background:#0007;z-index:4;display:none}.bg.on{display:block}
progress{width:100%;height:8px;margin-top:10px}
.res video{width:100%;border-radius:14px;margin-top:12px;background:#000}
</style></head><body>

<div id="home" class="screen on">
  <h1>Projects</h1>
  <div class="grid" id="grid"><button class="card new" id="newBtn">+</button></div>
  <p class="hint">Tap + to make a new Reel. Finished reels from this session show here.</p>
  <button class="fab" id="fab">+</button>
</div>

<div id="editor" class="screen">
  <div class="top"><button id="closeBtn" style="font-size:26px">✕</button><div class="t">New project</div>
    <button class="chip" id="qChip">1080p</button><button class="next" id="nextBtn">Next ›</button></div>
  <div class="stage"><div class="phone" id="phone">
    <div class="empty" id="empty">Tap + below to add your video clips<br>or just write a script and make a voice reel.</div>
    <video id="pv" muted loop playsinline autoplay style="display:none"></video>
    <div class="ov" id="ovHook"></div><div class="ov" id="ovCap"></div><div class="ov" id="ovCta"></div>
  </div></div>
  <div class="tl" id="tl"><span class="c add" id="addClip">+</span></div>
  <div class="bar" id="bar">
    <button data-p="audio"><i>🎵</i>Audio</button><button data-p="text"><i>Aa</i>Text</button>
    <button data-p="voice"><i><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg></i>Voice</button><button data-p="caps"><i>CC</i>Captions</button>
    <button data-p="fx"><i>✨</i>Effects</button><button data-p="adjust"><i>🎚️</i>Adjust</button>
    <button data-p="graphics"><i>🖼️</i>Graphics</button>
  </div>
  <div class="bg" id="bg"></div>
  <div id="sheet">
    <div data-pn="audio"><h3>Audio</h3>
      <label>Your voiceover (optional)</label><input type="file" id="fAudio" accept="audio/*,video/*">
      <label>Background music (optional)</label><input type="file" id="fBgm" accept="audio/*">
      <label>Logo (optional)</label><input type="file" id="fLogo" accept="image/*"></div>
    <div data-pn="text"><h3>Text</h3>
      <label>Hook (top)</label><input type="text" id="hook" value="WAIT FOR THIS...">
      <label>Call to action (bottom)</label><input type="text" id="cta" value="FOLLOW FOR MORE">
      <label>Narration script</label><textarea id="script" placeholder="Write or paste your script"></textarea></div>
    <div data-pn="voice"><h3>Voice</h3>
      <div class="tog">Use AI voice for the script<input type="checkbox" id="useVoice" checked></div>
      <label>Gemini API key</label><input type="password" id="gkey" placeholder="Paste once, saved on this phone">
      <div class="row"><div><label>Voice engine</label><select id="eng"><option value="gemini">Gemini</option><option value="neural">Neural (free)</option></select></div>
      <div><label>Language</label><select id="lang"><option>Hinglish (Roman)</option><option>Hindi</option><option>English</option><option>Urdu</option></select></div></div>
      <div class="row"><div><label>Gemini voice</label><select id="gv"><option value="Aoede">Aoede (warm)</option><option value="Kore">Kore (calm)</option><option value="Fenrir">Fenrir (bold)</option><option value="Puck">Puck (fast)</option><option value="Charon">Charon (deep)</option></select></div>
      <div><label>Neural voice</label><select id="nv"><option value="hi-IN-MadhurNeural">Hindi Male</option><option value="hi-IN-SwaraNeural">Hindi Female</option><option value="en-US-AndrewNeural">US Male</option><option value="en-US-AriaNeural">US Female</option></select></div></div>
      <label>Topic for AI Write</label><input type="text" id="topic" placeholder="e.g. Surah Al Mulk ke fayde">
      <button class="btn" id="aiWrite">✨ AI Write script</button></div>
    <div data-pn="caps"><h3>Captions</h3><div class="pills" id="capPills"></div>
      <div class="tog" style="margin-top:10px">Show captions<input type="checkbox" id="capOn" checked></div>
      <button class="btn alt" id="autoCap">🎤 Auto-generate captions from audio</button>
      <div id="autoCapMsg" style="font-size:13px;color:#8aa;margin-top:6px"></div></div>
    <div data-pn="fx"><h3>Effects</h3><label>Motion</label><div class="pills" id="fxPills"></div>
      <div class="tog">Zoom punch<input type="checkbox" id="zoom" checked></div>
      <div class="tog">Camera shake<input type="checkbox" id="shake" checked></div>
      <div class="tog">Sound effects<input type="checkbox" id="sfx" checked></div></div>
    <div data-pn="adjust"><h3>Adjust</h3>
      <label>Color grade</label><div class="pills" id="gradePills"></div>
      <label>Brightness <span id="vBri">0</span></label><input type="range" id="adjBri" min="-0.3" max="0.3" step="0.01" value="0">
      <label>Contrast <span id="vCon">1.0</span></label><input type="range" id="adjCon" min="0.5" max="1.8" step="0.01" value="1">
      <label>Saturation <span id="vSat">1.0</span></label><input type="range" id="adjSat" min="0" max="2" step="0.01" value="1">
      <label>Sharpness <span id="vShp">0.8</span></label><input type="range" id="adjShp" min="0" max="2" step="0.01" value="0.8"></div>
    <div data-pn="graphics"><h3>Graphics</h3>
      <label>Sticker</label><div class="pills" id="stickPills"></div>
      <label>In/Out wipe</label><div class="pills" id="wipePills"></div>
      <label>Style filter</label><div class="pills" id="stylePills"></div>
      <label>3D / card</label><div class="pills" id="td3Pills"></div></div>
    <div data-pn="trim"><h3>Trim clip</h3><div class="row"><div><label>Start (sec)</label><input type="number" id="ts" min="0" step="0.1" value="0"></div>
      <div><label>End (sec, 0 = full)</label><input type="number" id="te" min="0" step="0.1" value="0"></div></div>
      <button class="btn" id="trimOk">Done</button><button class="btn alt" id="rmClip">Remove clip</button></div>
    <div data-pn="export"><h3>Export</h3><label>Quality</label><div class="pills" id="qPills"></div>
      <label>Frame rate</label><div class="pills" id="fPills"></div>
      <button class="btn" id="go">Render Reel</button><progress id="pg" value="0" max="100" style="display:none"></progress>
      <div id="msg"></div><div class="res" id="res"></div></div>
  </div>
  <input type="file" id="fClip" accept="video/*,image/*" multiple hidden>
</div>

<script>
const $=id=>document.getElementById(id);
const S={clips:[],sel:-1,cap:"hormozi_pro",fx:"cinema_zoom",q:"1080p",fps:30,grade:"hdr_viral",stick:"none",wipe:"none",style:"none",td3:"none",customCaps:""};
const CAPS=[["hormozi_pro","Hormozi Pop"],["mrbeast_impact","Beast Impact"],["solid_yellow_box","Yellow Box"],["solid_red_viral","Red Pill"],["neon_cyan_glow","Neon Glow"],["karaoke_sweep","Karaoke"],["single_word_slam","Word Slam"],["gradient_fire","Fire"],["cinematic_serif","Documentary"],["clean_glass_box","Glass Bar"]];
const FX=[["none","None"],["cinema_zoom","Cinema Zoom"],["camera_pan","Camera Pan"],["pulse","Beat Pulse"],["explode","Explode"],["nod","Rhythm Nod"]];
const GRADES=[["none","None"],["hdr_viral","HDR Viral"],["oppenheimer","Oppenheimer"],["hollywood","Hollywood"],["retro_print","Retro"],["hd_dark","HD Dark"],["snow_blue","Snow Blue"],["cinematic_teal","Teal"],["dark_mystery","Dark Mystery"],["cyber_neon","Cyber Neon"],["natural","Natural"]];
const STICKERS=[["none","None"],["live_badge","Live Badge"],["subscribe","Subscribe"],["like","Like"]];
const WIPES=[["none","None"],["wipe_in_center","Wipe In"],["wipe_out_center","Wipe Out"],["blink_shut","Blink Shut"],["wipe_in_heart","Heart In"]];
const STYLES=[["none","None"],["sparkle","Sparkle"],["blur","Blur"],["pixel","Pixelate"]];
const TD3=[["none","None"],["newspaper_headline","Newspaper"],["flight_map","Flight Map"],["3d_tunnel","3D Tunnel"],["3d_card","3D Card"]];
function pills(el,list,key,cb){el.innerHTML="";list.forEach(([v,l])=>{const b=document.createElement("button");b.textContent=l||v;b.className=S[key]==v?"on":"";b.onclick=()=>{S[key]=v;pills(el,list,key,cb);cb&&cb()};el.appendChild(b)})}
pills($("capPills"),CAPS,"cap",ov);pills($("fxPills"),FX,"fx");
pills($("qPills"),[["1080p"],["2k"],["4k"]],"q",()=>$("qChip").textContent=S.q);pills($("fPills"),[[30],[60]],"fps");
pills($("gradePills"),GRADES,"grade");pills($("stickPills"),STICKERS,"stick");
pills($("wipePills"),WIPES,"wipe");pills($("stylePills"),STYLES,"style");pills($("td3Pills"),TD3,"td3");
[["adjBri","vBri"],["adjCon","vCon"],["adjSat","vSat"],["adjShp","vShp"]].forEach(([inId,outId])=>{
  $(inId).oninput=()=>{$(outId).textContent=(+$(inId).value).toFixed(2)}});
try{$("gkey").value=localStorage.getItem("gk")||"";$("script").value=localStorage.getItem("sc")||""}catch(e){}
$("gkey").oninput=()=>{try{localStorage.setItem("gk",$("gkey").value)}catch(e){}};
$("script").oninput=()=>{try{localStorage.setItem("sc",$("script").value)}catch(e){}};
function show(id){document.querySelectorAll(".screen").forEach(s=>s.classList.remove("on"));$(id).classList.add("on")}
function open_(p){document.querySelectorAll("#sheet>div").forEach(d=>d.style.display=d.dataset.pn==p?"block":"none");$("sheet").classList.add("on");$("bg").classList.add("on")}
function shut(){$("sheet").classList.remove("on");$("bg").classList.remove("on")}
$("bg").onclick=shut;
$("newBtn").onclick=$("fab").onclick=()=>show("editor");
$("closeBtn").onclick=()=>{shut();show("home")};
document.querySelectorAll("#bar button").forEach(b=>b.onclick=()=>open_(b.dataset.p));
$("qChip").onclick=()=>open_("export");$("nextBtn").onclick=()=>open_("export");
function ov(){$("ovHook").textContent=$("hook").value;$("ovCta").textContent=$("cta").value;$("ovCap").textContent=$("capOn").checked?"CAPTIONS":""}
["hook","cta","capOn"].forEach(i=>$(i).oninput=ov);ov();
$("addClip").onclick=()=>$("fClip").click();
$("fClip").onchange=e=>{[...e.target.files].forEach(f=>S.clips.push({f,u:URL.createObjectURL(f),s:0,e:0}));e.target.value="";draw();if(S.sel<0)pick(0)};
function draw(){const tl=$("tl");tl.innerHTML="";S.clips.forEach((c,i)=>{const d=document.createElement("span");d.className="c"+(i==S.sel?" sel":"");d.innerHTML=(c.f.type.startsWith("video")?`<video src="${c.u}#t=0.5" muted></video>`:`<img src="${c.u}" style="width:100%;height:100%;object-fit:cover">`)+`<b>${i+1}</b>`;d.onclick=()=>{pick(i);$("ts").value=c.s;$("te").value=c.e;open_("trim")};tl.appendChild(d)});tl.appendChild($("addClip"))}
function pick(i){S.sel=i;const c=S.clips[i],v=$("pv");if(c){v.src=c.u;v.style.display="block";$("empty").style.display="none"}else{v.style.display="none";$("empty").style.display="flex"}draw()}
$("trimOk").onclick=()=>{const c=S.clips[S.sel];c.s=+$("ts").value||0;c.e=+$("te").value||0;shut()};
$("rmClip").onclick=()=>{S.clips.splice(S.sel,1);S.sel=-1;pick(S.clips.length?0:-1);shut()};
function say(t,err,p){const m=$("msg");m.textContent=t;m.className=err?"err":"";const g=$("pg");g.style.display=p==null?"none":"block";if(p!=null)g.value=p}
$("aiWrite").onclick=async()=>{const topic=$("topic").value.trim();if(!topic){alert("Topic likho pehle");return}
  $("aiWrite").textContent="Writing...";try{const r=await fetch("/api/generate-script",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({topic,language:$("lang").value,style:"Mystery Suspense",api_key:$("gkey").value.trim()})});
  const d=await r.json();if(!r.ok)throw new Error(d.detail||"Failed");if(d.script)$("script").value=d.script;if(d.hook)$("hook").value=d.hook;if(d.cta)$("cta").value=d.cta;ov();$("script").oninput();open_("text")}
  catch(e){alert(e.message)}$("aiWrite").textContent="✨ AI Write script"};
$("autoCap").onclick=async()=>{
  const media=$("fAudio").files[0]||(S.clips[0]&&S.clips[0].f);
  if(!media){$("autoCapMsg").textContent="Pehle ek voice/audio ya clip add karo.";return}
  $("autoCap").disabled=true;$("autoCapMsg").textContent="Transcribing...";
  try{const fd=new FormData();fd.append("media",media);
    const r=await fetch("/api/transcribe",{method:"POST",body:fd});const j=await r.json();
    if(!r.ok)throw new Error(j.detail||"Failed");
    S.customCaps=JSON.stringify(j.words||[]);
    $("autoCapMsg").textContent=`Done — ${((j.words||[]).length)} words captured. Captions will auto-sync on render.`;
  }catch(e){$("autoCapMsg").textContent="Error: "+e.message}
  $("autoCap").disabled=false};
$("go").onclick=async()=>{
  const sc=$("script").value.trim();if(!S.clips.length&&!sc&&!$("fAudio").files[0]){say("Add a clip or write a script first.",1);return}
  const fd=new FormData();S.clips.forEach(c=>fd.append("clips",c.f));fd.append("clip_trims_json",JSON.stringify(S.clips.map(c=>({start:c.s,end:c.e}))));
  if($("fAudio").files[0])fd.append("audio",$("fAudio").files[0]);if($("fBgm").files[0])fd.append("bgm",$("fBgm").files[0]);if($("fLogo").files[0])fd.append("logo",$("fLogo").files[0]);
  const o={script_text:sc,use_ai_voice:$("useVoice").checked&&!!sc&&!$("fAudio").files[0],voice_engine:$("eng").value,gemini_voice:$("gv").value,ai_voice:$("nv").value,gemini_key:$("gkey").value.trim(),
   quality:S.q,fps:S.fps,motion_mode:S.fx,caption_style:S.cap,hook_text:$("hook").value,cta_text:$("cta").value,enable_captions:$("capOn").checked,enable_zoom:$("zoom").checked,enable_shake:$("shake").checked,enable_sfx:$("sfx").checked,
   color_grade:S.grade,sticker_type:S.stick,wipe_mode:S.wipe,style_fx:S.style,fx_3d:S.td3,custom_captions_json:S.customCaps,
   adj_brightness:+$("adjBri").value,adj_contrast:+$("adjCon").value,adj_saturation:+$("adjSat").value,adj_sharpness:+$("adjShp").value};
  Object.entries(o).forEach(([k,v])=>fd.append(k,v));$("go").disabled=true;$("res").innerHTML="";say("Uploading and starting render...",0,5);
  try{const r=await fetch("/api/render",{method:"POST",body:fd});const j=await r.json();if(!r.ok)throw new Error(j.detail||"Could not start render");
   let p=10;const id=j.job_id;const t=setInterval(async()=>{try{const s=await (await fetch("/api/status/"+encodeURIComponent(id))).json();
    if(s.status=="running"){p=Math.min(92,p+4);say("Rendering your reel...",0,p);return}
    clearInterval(t);$("go").disabled=false;
    if(s.status=="failed"){say("Render failed: "+(s.error||"unknown"),1);return}
    const v=await fetch("/api/video/"+encodeURIComponent(id));if(!v.ok){say("Could not fetch video.",1);return}
    const u=URL.createObjectURL(await v.blob());say("Done! Your reel is ready.",0,100);
    $("res").innerHTML=`<video src="${u}" controls playsinline></video><a class="btn" download="reel.mp4" href="${u}">Download MP4</a>`;
    const c=document.createElement("div");c.className="card";c.innerHTML=`<video src="${u}" muted playsinline></video>`;c.onclick=()=>{show("editor");open_("export")};$("grid").insertBefore(c,$("grid").children[1]||null)
   }catch(e){clearInterval(t);$("go").disabled=false;say("Error: "+e.message,1)}},3000)}
  catch(e){$("go").disabled=false;say("Error: "+e.message,1)}};
</script></body></html>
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
