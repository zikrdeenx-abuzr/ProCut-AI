# ProCut AI Reel Studio v8 Pro — Engineering Upgrade

## Core Engineering Upgrades (v8 Pro)
- **GPU NVENC Hardware Encoding (`h264_nvenc`):** Automatic detection with zero-crash fallback to `libx264` for faster 2K/4K rendering.
- **True Sidechain Audio Ducking (`sidechaincompress`):** BGM automatically lowers smoothly whenever speech starts and rises during pauses.
- **Pre-Render Caption Spelling Editor (`/api/transcribe`):** Transcribe on GPU first, edit any Hinglish/Urdu/English word or timestamp in the browser, then render with your exact edited captions.
- **Per-Clip Start/End Trimming:** Trim individual clips directly inside the multi-clip timeline before `xfade` merging.
- **Tabbed Mobile-First Studio UI + 1-Click Viral Templates:** Clean 5-tab workspace (`Media & Trim`, `AI Voice`, `15 Captions`, `Motion & BG`, `Adjust & 4K`) with 1-click presets (`Islamic/Spiritual Calm`, `Dark Mystery`, `Space Documentary`, `Hyper Viral Facts`).
- **Healthcheck & Structured Logging:** `/api/health` endpoint and structured logging for production monitoring.

## Deploy on Modal
```bash
pip install modal
modal setup
modal deploy pro_reel_studio_v8_pro.py
```
