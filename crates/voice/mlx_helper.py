#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["mlx-audio==0.6.12", "numpy"]
# ///
"""Chatterbox Turbo on the Apple GPU via MLX, for coseat-voice.

Protocol: one JSON object per stdin line, {"text": str}. For each, stdout gets one
JSON header line {"samples": n, "sample_rate": sr} or {"error": msg}, then n
little-endian float32 samples.
"""
import json
import os
import sys

import numpy as np

MODEL = "mlx-community/chatterbox-turbo-4bit"


def main() -> None:
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # library prints and progress bars go to stderr, never into the audio pipe
    sys.stdout = sys.stderr
    os.environ["TQDM_DISABLE"] = "1"
    from mlx_audio.tts.utils import load_model

    ref = sys.argv[1] if len(sys.argv) > 1 else None
    model = load_model(MODEL)
    out.write(b'{"ready": true}\n')
    out.flush()
    for line in sys.stdin:
        try:
            text = json.loads(line)["text"]
            kw = {"ref_audio": ref} if ref else {}
            parts = [np.asarray(r.audio, dtype=np.float32).reshape(-1) for r in model.generate(text=text, verbose=False, **kw)]
            audio = np.concatenate(parts) if parts else np.zeros(0, np.float32)
            out.write(json.dumps({"samples": int(audio.size), "sample_rate": 24000}).encode() + b"\n")
            out.write(audio.astype("<f4").tobytes())
        except Exception as e:  # report and keep serving
            out.write(json.dumps({"error": f"{type(e).__name__}: {e}"}).encode() + b"\n")
        out.flush()


if __name__ == "__main__":
    main()
