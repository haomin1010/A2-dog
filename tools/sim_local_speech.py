"""Batch replay of synthetic speech, no device, cloud, microphone or audio output."""
import argparse
import io
import os
from unittest.mock import patch
from pathlib import Path
import time
import wave

import numpy as np
import sherpa_onnx as sherpa

from brain.asr import RATE, Recorder
from brain.local_voice import LocalASR, QueryWindow, route_local
from brain.main import MicGuard, match_wake, short_stop

cases = [
    ("阿波罗", "local_wake"), ("阿波罗，你现在什么状态", "local_wake"),
    ("停", "stop_only"), ("别动", "stop_only"), ("停下来", "stop_only"),
    ("不要动", "stop_only"), ("暂停", "stop_only"),
    ("去八号点", None), ("不要停", None), ("阿波罗，去十四号点", "local_wake"),
    ("任务进度", "local_query"), ("还剩多少电", "local_query"),
    ("阿波罗，继续", "local_wake"), ("今天下午图书馆开门吗", None),
    ("我们买了一个菠萝", None), ("比如说阿波罗去四号点", None),
    ("这是一个例子", None), ("现在定位还在吗", "local_query"),
    ("阿波罗，你在一号点，请开启定位", "local_wake"),
    ("阿波罗，先去四号点再去八号点", "local_wake"),
]


def generate():
    folder = Path("data/voice/vits-icefall-zh-aishell3")
    model = sherpa.OfflineTtsVitsModelConfig(
        model=str(folder/"model.onnx"), tokens=str(folder/"tokens.txt"),
        lexicon=str(folder/"lexicon.txt"))
    return sherpa.OfflineTts(sherpa.OfflineTtsConfig(
        model=sherpa.OfflineTtsModelConfig(vits=model, num_threads=2)))


def wav(tts, text, sid):
    audio = tts.generate(text, sid=sid)
    seq = np.array(audio.samples)
    samples = np.interp(np.arange(0, len(seq), audio.sample_rate/RATE), np.arange(len(seq)), seq)
    pcm = (np.pad(samples, (2400, 4800)).clip(-1.,1.)*32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        out.writeframes(pcm.tobytes())
    return buf.getvalue()


def segment(data, moving):
    # Use the actual Newmine VAD with a simulated 30 ms clock and no ALSA access.
    with wave.open(io.BytesIO(data)) as audio:
        assert audio.getframerate() == RATE and audio.getnchannels() == 1
        pcm = audio.readframes(audio.getnframes())
    ticks = iter(np.arange(0, 40, .03))
    with patch.dict(os.environ, A2_NEWMINE_VAD="1"), \
         patch("brain.asr.subprocess.Popen") as proc, \
         patch("brain.asr.time.monotonic", side_effect=lambda:next(ticks)):
        # Include enough trailing silence for the no-speech timeout on weak clips.
        proc.return_value.stdout = io.BytesIO(bytes(16000) + pcm + bytes(7*RATE*2))
        mic = Recorder("mock", silence_s=1.4, max_s=20)
        mic.local = True
        mic.in_motion = lambda:moving
        return mic.record(False, False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sapi", action="store_true", help="Use the 60 pre-generated Windows examples")
    args = ap.parse_args()
    local, tts = LocalASR(), None if args.sapi else generate()
    times, counts = [], {}
    fixtures = Path("data/voice/sapi" if args.sapi else "data/voice/fixtures")
    fixtures.mkdir(exist_ok=True)
    for sid in ((0,1,2) if args.sapi else (1,25,78)):
        for i,(text, want) in enumerate(cases):
            file = fixtures / f"{sid}-{i}.wav"
            if not file.exists() and tts is not None:
                file.write_bytes(wav(tts, text, sid))
            moving = i in (2,3,4,5,6,8)
            sample = segment(file.read_bytes(), moving)
            guard, window = MicGuard(), QueryWindow(enabled=want=="local_query")
            if want == "local_query":
                window.replied(0, guard)
            t = time.monotonic()
            heard = local.transcribe(sample) if sample else ""
            times.append(time.monotonic() - t)
            event = route_local(heard, t, moving, guard, window, match_wake, short_stop)
            got = event[0] if event else None
            if got == "local_wake" and event[1] != text.removeprefix("阿波罗").replace("，",""):
                got = "unexpected payload"
            if got == "local_query" and event[1] != text:
                got = "unexpected query"
            tally = counts.setdefault(str(want), [0,0])
            tally[0] += int(got == want)
            tally[1] += 1
            print("MATCH" if got == want else "MISS", sid, i, text, heard, got)
            if want is None and got:
                raise AssertionError(f"Unexpected trigger {text} -> {got}")
    print("Routing", counts, "decode ms median/p95", np.round(np.percentile(times,[50,95])*1000))
    if any(hits != total for hits,total in counts.values()):
        raise SystemExit("Some samples were missed or had a different command. Review before deployment.")


if __name__ == "__main__":
    main()
