"""Fetch LibreHardwareMonitorLib (and its HidSharp dependency) from NuGet.

WinFan can read temperatures through LibreHardwareMonitor, the open-source
hardware library used by FanControl and others. Direct fan writes remain
disabled in this build.
This script downloads the official NuGet packages and extracts the two
DLLs WinFan needs into  <repo>/libs/.

Run once after cloning:  python scripts/fetch_lhm.py
"""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path
from urllib.request import urlopen

LIBS = Path(__file__).resolve().parent.parent / "libs"

PACKAGES = [
    # (nuget package id, version, path inside nupkg, output name)
    ("librehardwaremonitorlib", "0.9.4",
     "lib/netstandard2.0/LibreHardwareMonitorLib.dll", "LibreHardwareMonitorLib.dll"),
    ("hidsharp", "2.1.0",
     "lib/netstandard2.0/HidSharp.dll", "HidSharp.dll"),
]


def fetch(package: str, version: str) -> bytes:
    url = f"https://api.nuget.org/v3-flatcontainer/{package}/{version}/{package}.{version}.nupkg"
    print(f"  downloading {url}")
    with urlopen(url) as resp:
        return resp.read()


def main() -> int:
    LIBS.mkdir(exist_ok=True)
    for package, version, inner, out_name in PACKAGES:
        out = LIBS / out_name
        if out.exists():
            print(f"[skip] {out_name} already present")
            continue
        print(f"[get ] {package} {version}")
        data = fetch(package, version)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            out.write_bytes(zf.read(inner))
        print(f"[ ok ] {out}")
    print("\nDone. WinFan.bat stays non-elevated and may use labelled demo data when the driver is unavailable.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
