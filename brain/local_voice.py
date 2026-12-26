"""Opt-in local Mandarin transcription and a limited, read-only follow-up window."""
import io
import math
from pathlib import Path
import re
import threading
import time
import wave

from .asr import RATE

MODEL_DIR = Path(__file__).resolve().parents[1] / "data/voice/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"


class LocalASR:
    """No HTTP client, no implicit model download and no cloud fallback."""

    def __init__(self, directory=MODEL_DIR):
        import numpy as np
        import sherpa_onnx
        model = directory / "model.int8.onnx"
        tokens = directory / "tokens.txt"
        if not model.is_file() or not tokens.is_file():
            raise FileNotFoundError(f"缺少本地语音模型或词表，请检查 {directory}")
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model), tokens=str(tokens), language="zh", use_itn=False,
            num_threads=2, provider="cpu")
        self.decode(np.zeros(RATE, dtype=np.float32))  # warm up before connecting to the robot

    def decode(self, samples):
        stream = self.recognizer.create_stream()
        stream.accept_waveform(RATE, samples)
        self.recognizer.decode_stream(stream)
        return re.sub(r"<\|[^|]*\|>", "", stream.result.text).strip()

    def transcribe(self, data):
        import numpy as np
        with wave.open(io.BytesIO(data)) as f:
            if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, RATE):
                raise ValueError("需要 16 kHz 单声道 PCM16")
            samples = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
        return self.decode(samples.astype(np.float32) / 32768.)


class QueryWindow:
    """Only the event loop grants read access. A late reply cannot undo a stop."""

    def __init__(self, clock=time.monotonic, *, enabled=False):
        self.enabled = enabled
        self.clock = clock
        self.lock = threading.Lock()
        self.since = self.until = 0.
        self.version = 0

    def disarm(self):
        with self.lock:
            self.version += 1
            self.since = self.until = 0.
            return self.version

    def replied(self, version, guard):
        with self.lock:
            if not self.enabled or version != self.version:
                return
            self.since = self.clock() + guard.remaining()
            self.until = self.since + 10.

    def accepts(self, onset):
        with self.lock:
            return self.since <= onset < self.until

    def seconds_left(self):
        now = self.clock()
        with self.lock:
            return math.ceil(self.until - now) if self.since <= now < self.until else 0


def named_command(text, match_wake):
    """Return None for unaddressed speech. An empty command means name only."""
    line = re.sub(r"^(?:你好|嗨|嘿|喂|哈喽)[，,。.!！?？、：:\s]*", "", text.strip())
    if len(line) >= 3 and "/" not in line and match_wake(line[:3], ["阿波罗"])[0]:
        return line[3:].strip(" ，,。.！!、：:？?")
    return None


def route_local(text, onset, moving, guard, window, match_wake, short_stop):
    """Never log or dispatch an idle conversation. Queries cannot enter the planner."""
    text = text.strip()
    if not text or guard.echo(text):
        return None
    if moving and short_stop(text):
        return "stop_only", text
    # Even a segment ending after the echo tail may contain the robot's own voice.
    if onset < guard.until or guard.blocked():
        return None
    clean = re.sub(r"[，,。.!！?？、：:\s]", "", text)
    if not clean or "/" in text:
        return None
    # Require the name at the beginning, including when the ASR uses a homophone.
    cmd = named_command(text, match_wake)
    if cmd is not None:
        if cmd in ("结束对话", "退出对话", "不用听了"):
            return "end_queries", ""
        if re.fullmatch(r"(?:请你|请)?(?:不要|别|不用|不许)(?:停|停下|停止|停车|暂停)(?:来|了|吧)?",
                        re.sub(r"[，,。.!！?？、：:\s]", "", cmd)):
            return None
        return "local_wake", cmd
    if window.accepts(onset):
        if clean in ("结束对话", "退出对话", "不用听了"):
            return "end_queries", ""
        return "local_query", text
    return None
