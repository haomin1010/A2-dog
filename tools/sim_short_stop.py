from brain.main import short_stop
from brain import asr
from unittest.mock import patch
import io
import numpy as np
import wave

for text in ("菠萝停下。", "停下停下。", "别动", "不要动了", "阿布来，不要动。", "别再动了", "先停一下", "停下来。阿波罗停下来。"):
    assert short_stop(text), text
for text in ("菠萝去六号点", "菠萝继续", "下", "继续", "去八号点", "不要停", "我说了别动", "阿布来，去三号点"):
    assert not short_stop(text), text


def duration(data, moving):
    ticks = iter(np.arange(0, 21, .03))
    with patch.object(asr.subprocess, "Popen") as proc, patch.object(asr.time, "monotonic", side_effect=lambda: next(ticks)):
        proc.return_value.stdout = io.BytesIO(np.repeat(data, 480).astype("<i2").tobytes())
        recorder = asr.Recorder("mock", silence_s=1.4, max_s=20)
        recorder.in_motion = moving if callable(moving) else lambda: moving
        with wave.open(io.BytesIO(recorder.record(False, False))) as audio:
            return audio.getnframes()/16000


clip = [300]*12+[1800]*30+[300]*60
assert duration(clip, True) < 1.7
assert duration(clip, False) > 2.6
assert duration([300]*12+[1800]*200+[300]*60, True) < 3
states = iter([False]*20+[True]*300)
assert duration([300]*12+[1800]*200+[300]*60, lambda: next(states)) < 3
print("PASS stop phrases and speech windows")
