#!/usr/bin/env python3
"""Fetch locked ClickHouse archives; verify every completed attempt before use."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from archive_lock import filename, validate, verify_archive  # noqa: E402
from artifact_download import download  # noqa: E402
from rpm_lock import ARCHITECTURES, read  # noqa: E402


def download_archive(path, entry):
    download(path, entry["url"], lambda artifact: verify_archive(artifact, entry))


def fetch(lock, architecture, version, channel, directory):
    validate(lock, version, channel)
    if architecture not in ARCHITECTURES:
        raise ValueError("unsupported target architecture")
    directory.mkdir(parents=True, exist_ok=True)
    for entry in lock["architectures"][architecture]:
        path = directory / filename(entry["package"], version, architecture)
        download_archive(path, entry)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--architecture", choices=ARCHITECTURES, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--channel", required=True)
    parser.add_argument("--directory", type=Path, default=Path.cwd())
    args = parser.parse_args()
    fetch(read(args.lock), args.architecture, args.version, args.channel, args.directory)


if __name__ == "__main__":
    main()
