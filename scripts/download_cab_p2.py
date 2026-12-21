"""Download the pinned CAB files needed for the P2 tool-level evaluation."""
from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build_cab_testset import REVISION, SOURCE_HASHES, sha256  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--outdir", type=Path, default=Path("data/cab_source"))
    args = ap.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    root = f"https://huggingface.co/datasets/BlueZeros/ClinicalAgentBench/resolve/{REVISION}"
    for name, expected in SOURCE_HASHES.items():
        target = args.outdir / name
        if target.is_file():
            if sha256(target) != expected:
                raise ValueError(f"Existing CAB file has unexpected hash: {target}")
            print(f"[verified] {target}")
            continue
        folder = "mimic_iv" if name.endswith(".sqlite") else "test"
        url = f"{root}/{folder}/{name}"
        req = urllib.request.Request(url, headers={"User-Agent": "PatientFilterAgent-P2/1.0"})
        temporary = target.with_name(target.name + ".part")
        try:
            with urllib.request.urlopen(req, timeout=180) as response, temporary.open("wb") as destination:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    destination.write(chunk)
            if sha256(temporary) != expected:
                raise ValueError(f"Downloaded CAB file has unexpected hash: {name}")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        print(f"[downloaded] {target} ({target.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
