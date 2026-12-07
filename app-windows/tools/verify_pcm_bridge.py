"""End-to-end verification: Rust charoite-win-diag -> Python TapStreamCapture.

Verifies two real contracts on Windows (and macOS/Linux):
1. `charoite-win-diag devices` exits 0 and emits valid JSON AudioInventory.
2. `charoite-win-diag synthetic-stream` writes growing mono s16le PCM files and
   `data/sck_stream.json` (`engine: "wasapi"`), which `src/audio.py` discovers
   as `Системный звук (WASAPI)` / `Микрофон (WASAPI)` and reads non-zero audio
   blocks from both channels concurrently while the writer is still open.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

import numpy as np

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

import audio  # noqa: E402
import charoite_paths  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: verify_pcm_bridge.py <path-to-charoite-win-diag>", file=sys.stderr)
        return 2
    diag_bin = pathlib.Path(sys.argv[1]).resolve()
    assert diag_bin.is_file(), f"binary not found: {diag_bin}"

    # 1. Audio device diagnostic JSON
    inv_res = subprocess.run(
        [str(diag_bin), "devices"], capture_output=True, text=True, timeout=15, check=True
    )
    inv = json.loads(inv_res.stdout)
    assert isinstance(inv.get("devices"), list), inv
    if sys.platform == "win32":
        assert inv.get("wasapi_supported") is True, inv

    # 2. Live dual-channel PCM stream -> TapStreamCapture
    with tempfile.TemporaryDirectory(prefix="charoite-win-e2e-") as td:
        root = pathlib.Path(td)
        os.environ["CHAROITE_ROOT"] = str(root)
        charoite_paths.use_data_root(root, replace=True)

        proc = subprocess.Popen(
            [str(diag_bin), "synthetic-stream", str(root), "3000", "16000"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            ready = proc.stdout.readline().strip()
            assert ready.startswith("READY "), f"unexpected stdout: {ready!r}"
            manifest = json.loads(ready[len("READY "):])
            assert manifest["engine"] == "wasapi"

            disc = audio.discover_captures("auto", 16000)
            assert disc.sources == ["Системный звук (WASAPI)", "Микрофон (WASAPI)"], disc.sources
            assert len(disc.captures) == 2

            for cap in disc.captures:
                cap.start()
            try:
                for cap in disc.captures:
                    got = 0
                    peak = 0.0
                    deadline = time.time() + 2.5
                    while got < 1600 and time.time() < deadline:
                        blk = cap.q.get(timeout=1.5)
                        got += blk.size
                        peak = max(peak, float(np.max(np.abs(blk))))
                    assert got >= 1600, f"{cap.label}: only {got} samples"
                    assert peak > 0.05, f"{cap.label}: silent peak {peak}"
            finally:
                for cap in disc.captures:
                    cap.stop()
        finally:
            proc.wait(timeout=10)
            assert proc.returncode == 0, (proc.returncode, proc.stderr.read() if proc.stderr else "")

    print("E2E Rust -> Python TapStreamCapture PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
