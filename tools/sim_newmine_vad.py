"""Offline, no audio devices or ASR calls. Run with PYTHONPATH=."""
import io
import os
from unittest.mock import patch

import numpy as np

from brain import asr


def check(levels, expected, enabled=True):
    pcm = np.repeat(levels, asr.CHUNK).astype("<i2").tobytes()
    ticks = iter(np.arange(0, 20, asr.CHUNK / asr.RATE))
    with patch.dict(os.environ, A2_NEWMINE_VAD=str(int(enabled))), \
            patch.object(asr.subprocess, "Popen") as proc, \
            patch.object(asr.time, "monotonic", side_effect=lambda: next(ticks)):
        proc.return_value.stdout = io.BytesIO(pcm)
        assert bool(asr.Recorder("mock").record(False, False)) == expected


if __name__ == "__main__":
    check([300]*230, False)
    check([300]*20 + [1500]*2 + [300]*208, False)
    check([1900]*20 + [300]*210, True)
    check([300]*12 + [750]*12 + [300]*206, True)
    check([1900]*20 + [300]*210, False, enabled=False)
    print("PASS 5 synthetic VAD cases")
