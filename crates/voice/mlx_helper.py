#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["mlx-audio==0.6.12", "numpy"]
# ///
"""Chatterbox Turbo on the Apple GPU via MLX, for coseat-voice.

Protocol: one JSON object per stdin line, {"text": str, "interval": seconds}. For each,
stdout gets audio as it is generated: JSON header lines {"samples": n} each followed by
n little-endian float32 samples (24 kHz mono), then {"done": true}; or {"error": msg}.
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
    kw = {"ref_audio": ref} if ref else {}
    model = load_model(MODEL)
    # One short warm-up so the first real request doesn't pay for kernel compilation.
    for _ in model.generate(text="Hi.", verbose=False, stream=True, streaming_interval=0.6, **kw):
        pass
    out.write(b'{"ready": true}\n')
    out.flush()
    for line in sys.stdin:
        try:
            req = json.loads(line)
            interval = float(req.get("interval", 0.6))
            for r in model.generate(text=req["text"], verbose=False, stream=True, streaming_interval=interval, **kw):
                audio = np.asarray(r.audio, dtype=np.float32).reshape(-1)
                if audio.size:
                    out.write(json.dumps({"samples": int(audio.size)}).encode() + b"\n")
                    out.write(audio.astype("<f4").tobytes())
                    out.flush()
            out.write(b'{"done": true}\n')
        except Exception as e:  # report and keep serving
            out.write(json.dumps({"error": f"{type(e).__name__}: {e}"}).encode() + b"\n")
        out.flush()


if __name__ == "__main__":
    main()
