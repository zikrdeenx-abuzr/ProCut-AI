"""
ProCut AI Reel Studio v8 Pro - Google Colab launcher (no Modal needed).

Runs the original pro_reel_studio_v8_pro.py as it is, on the Colab GPU,
and gives you a public link (Cloudflare quick tunnel) that opens on your phone.
"""
import importlib.util
import itertools
import re
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

APP_FILE = Path(__file__).with_name("pro_reel_studio_v8_pro.py")
PORT = 8000


# ---------------------------------------------------------------- Modal shim
class _Chain:
    """Absorbs modal.Image.debian_slim(...).apt_install(...).pip_install(...)."""

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def __call__(self, *a, **k):
        return self


class _Call:
    """Stand-in for modal.FunctionCall: runs the function in a background thread."""

    registry: dict = {}
    _ids = itertools.count(1)

    def __init__(self, fn, args, kwargs):
        self.object_id = f"local-{next(self._ids)}"
        self._done = threading.Event()
        self._result = None
        self._error = None
        _Call.registry[self.object_id] = self
        threading.Thread(target=self._run, args=(fn, args, kwargs), daemon=True).start()

    def _run(self, fn, args, kwargs):
        try:
            self._result = fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001
            import traceback
            print("\n[RENDER ERROR] full details:", flush=True)
            traceback.print_exc()
            sys.stdout.flush()
            self._error = exc
        finally:
            self._done.set()

    def get(self, timeout=None):
        if not self._done.wait(timeout):
            raise TimeoutError("still running")
        if self._error is not None:
            raise self._error
        return self._result

    @staticmethod
    def from_id(object_id):
        return _Call.registry[object_id]


class _Bound:
    def __init__(self, fn):
        self._fn = fn

    def __call__(self, *a, **k):
        return self._fn(*a, **k)

    def remote(self, *a, **k):
        return self._fn(*a, **k)

    def spawn(self, *a, **k):
        return _Call(self._fn, a, k)


class _Method:
    def __init__(self, fn):
        self._fn = fn

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        return _Bound(self._fn.__get__(obj, objtype))


def _build_modal_shim():
    shim = types.ModuleType("modal")
    shim.Image = _Chain()
    shim.FunctionCall = _Call
    shim.method = lambda *a, **k: (lambda fn: _Method(fn))
    shim.asgi_app = lambda *a, **k: (lambda fn: fn)

    def enter(*a, **k):
        def deco(fn):
            fn._is_enter = True
            return fn
        return deco

    shim.enter = enter

    class App:
        def __init__(self, *a, **k):
            pass

        def function(self, *a, **k):
            return lambda fn: fn

        def local_entrypoint(self, *a, **k):
            return lambda fn: fn

        def cls(self, *a, **k):
            def deco(klass):
                enters = [v for v in vars(klass).values() if getattr(v, "_is_enter", False)]
                lock = threading.Lock()
                holder: dict = {}

                def __new__(c, *args, **kwargs):
                    with lock:
                        if "obj" not in holder:  # build once, load models once
                            obj = object.__new__(c)
                            for fn in enters:
                                fn(obj)
                            holder["obj"] = obj
                        return holder["obj"]

                klass.__new__ = staticmethod(__new__)
                return klass
            return deco

    shim.App = App
    return shim


# ------------------------------------------------------------ source patching
WHISPER_OLD = '''        from faster_whisper import WhisperModel
        from rembg import new_session

        self.whisper = WhisperModel("base", device="cuda", compute_type="float16")'''

WHISPER_NEW = '''        from faster_whisper import WhisperModel
        try:
            from rembg import new_session
        except Exception:
            new_session = None

        try:
            self.whisper = WhisperModel("base", device="cuda", compute_type="float16")
        except Exception:
            logger.warning("GPU whisper failed, falling back to CPU")
            self.whisper = WhisperModel("base", device="cpu", compute_type="int8")'''


AUDIO_HELPER = '''
def _load_audio_16k(path):
    import subprocess as _sp
    import numpy as _np
    raw = _sp.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout
    return _np.frombuffer(raw, dtype=_np.float32)

'''

TRANSCRIBE_OLD = "segments, info = self.whisper.transcribe(str(audio_path), **kwargs)"
TRANSCRIBE_NEW = "segments, info = self.whisper.transcribe(_load_audio_16k(audio_path), **kwargs)"


def load_app():
    sys.modules["modal"] = _build_modal_shim()
    source = APP_FILE.read_text(encoding="utf-8")
    if WHISPER_OLD in source:
        source = source.replace(WHISPER_OLD, WHISPER_NEW)
    else:
        print("[warn] whisper block not found, running without GPU fallback patch")
    if TRANSCRIBE_OLD in source:
        source = AUDIO_HELPER + source.replace(TRANSCRIBE_OLD, TRANSCRIBE_NEW)
    else:
        print("[warn] transcribe call not found, audio patch skipped")
    module = types.ModuleType("procut_app")
    module.__file__ = str(APP_FILE)
    sys.modules["procut_app"] = module
    exec(compile(source, str(APP_FILE), "exec"), module.__dict__)
    return module


# ------------------------------------------------------------------- tunnel
def start_tunnel():
    exe = Path("/content/cloudflared") if Path("/content").exists() else Path("cloudflared")
    if not exe.exists():
        subprocess.run(
            ["wget", "-q", "-O", str(exe),
             "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"],
            check=True,
        )
        exe.chmod(0o755)
    proc = subprocess.Popen(
        [str(exe), "tunnel", "--url", f"http://127.0.0.1:{PORT}", "--no-autoupdate"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    pattern = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
    deadline = time.time() + 60
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        found = pattern.search(line)
        if found:
            return found.group(0)
    return None


def main():
    import uvicorn

    print("Loading studio + AI models (first time takes 1-2 minutes)...", flush=True)
    module = load_app()
    module.ProReelEngineV8Pro()  # load whisper once before serving
    api = module.studio_v8_pro_web()

    config = uvicorn.Config(api, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.3)

    url = start_tunnel()
    print("\n" + "=" * 60, flush=True)
    if url:
        print("  YOUR STUDIO LINK (open on phone):\n  " + url, flush=True)
    else:
        print("  Tunnel failed - run this cell again.", flush=True)
    print("  Keep this cell running. Stop it to shut the studio down.", flush=True)
    print("=" * 60 + "\n", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
