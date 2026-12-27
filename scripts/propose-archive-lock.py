#!/usr/bin/env python3
"""Propose archive hashes/sizes from exact bytes cross-checked against upstream SHA-512.

Artifact acquisition belongs in the existing native GitHub Actions jobs only.
"""

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from archive_lock import PACKAGES, build_settings, filename, hashes, sha512_sidecar, url_for  # noqa: E402
from artifact_download import download  # noqa: E402
from rpm_lock import ARCHITECTURES, render, require  # noqa: E402


def propose(architecture, version, channel):
    entries = []
    with tempfile.TemporaryDirectory(prefix="archive-lock-") as directory:
        for package in PACKAGES:
            name = filename(package, version, architecture)
            path = Path(directory) / name
            url = url_for(package, version, channel, architecture)
            sidecar = path.with_suffix(".tgz.sha512")
            download(sidecar, url + ".sha512", lambda p: sha512_sidecar(p, name))
            expected = sha512_sidecar(sidecar, name)

            def verify(artifact):
                require(hashes(artifact)[1] == expected, f"upstream SHA-512 mismatch: {name}")

            download(path, url, verify)
            sha256, sha512 = hashes(path)
            entries.append({"package": package, "url": url, "size": path.stat().st_size,
                            "sha256": sha256, "sha512": sha512})
            path.unlink()
    return {"schema_version": 1, "version": version, "channel": channel,
            "architectures": {architecture: entries}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--architecture", choices=ARCHITECTURES, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    version, channel = build_settings(Path(__file__).resolve().parents[1])
    proposal = propose(args.architecture, version, channel)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render(proposal))
    print(render(proposal), end="")


if __name__ == "__main__":
    main()
