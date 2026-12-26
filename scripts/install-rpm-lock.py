#!/usr/bin/env python3
"""Download verified locked RPMs, then install with every repository disabled."""

import argparse
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from rpm_lock import ARCHITECTURES, identity, read, require, validate, verify_rpm  # noqa: E402


# curl exit codes for DNS/connection failures, interrupted transfers and timeouts.
TRANSIENT_CURL_ERRORS = {5, 6, 7, 18, 28, 52, 55, 56}


def download_rpm(path, entry):
    """Retry transport failures only; reject unverified completed responses."""
    with tempfile.TemporaryDirectory(prefix="rpm-headers-") as directory:
        headers = Path(directory) / "headers"
        for attempt in range(3):
            path.unlink(missing_ok=True)
            headers.unlink(missing_ok=True)
            result = subprocess.run([
                "curl", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
                "--tlsv1.2", "--connect-timeout", "30", "--max-time", "300",
                "--dump-header", str(headers), "--write-out", "%{http_code}",
                "--output", str(path), entry["url"],
            ], capture_output=True, text=True)
            status = int(result.stdout.strip() or "0")
            if result.returncode == 0:
                # Use the final response after redirects/proxy negotiation. Missing
                # length fails closed: the lock has no independent size field.
                response = re.split(r"(?m)^HTTP/[^ ]+ ", headers.read_text())[-1]
                lengths = re.findall(r"(?im)^content-length: *([0-9]+) *$", response)
                require(len(lengths) == 1 and path.stat().st_size == int(lengths[0]),
                        f"size mismatch or missing Content-Length: {entry['nevra']}")
                verify_rpm(path, entry)
                return
            error = subprocess.CalledProcessError(
                result.returncode, result.args, output=result.stdout, stderr=result.stderr)
            retry = (not (400 <= status <= 499 and status != 429)
                     and (result.returncode in TRANSIENT_CURL_ERRORS
                          or (result.returncode == 22 and (status == 429 or 500 <= status <= 599))))
            path.unlink(missing_ok=True)
            if not retry or attempt == 2:
                raise error
            time.sleep(2 ** attempt)


def install(lock, architecture, root):
    require(architecture in ARCHITECTURES, "unsupported target architecture")
    entries = lock["architectures"][architecture]
    with tempfile.TemporaryDirectory(prefix="locked-rpms-") as directory:
        paths = []
        for entry in entries:
            path = Path(directory) / identity(entry)[2]
            download_rpm(path, entry)
            paths.append(str(path))
        # Import only the keys shipped by the digest-pinned UBI builder.
        root.mkdir(parents=True, exist_ok=True)
        subprocess.run(["rpm", "--root", str(root), "--import",
                        "/etc/pki/rpm-gpg/RPM-GPG-KEY-redhat-release"], check=True)
        subprocess.run([
            "dnf", "install", "-y", "--disablerepo=*", f"--installroot={root}",
            "--releasever=9", "--setopt=install_weak_deps=0", "--setopt=keepcache=0",
            "--setopt=localpkg_gpgcheck=1", *paths,
        ], check=True)
        installed = subprocess.check_output([
            "rpm", "--root", str(root), "-qa", "--qf",
            "%{NAME}-%{EPOCHNUM}:%{VERSION}-%{RELEASE}.%{ARCH}\n",
        ], text=True).splitlines()
        installed = sorted(p for p in installed if not p.startswith("gpg-pubkey-"))
        require(installed == sorted(e["nevra"] for e in entries), "installed RPM inventory differs from lock")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--architecture", choices=ARCHITECTURES, required=True)
    parser.add_argument("--builder-image", required=True)
    parser.add_argument("--runtime-image", required=True)
    args = parser.parse_args()
    lock = read(args.lock)
    validate(lock)
    require(lock["base_images"] == {"builder": args.builder_image, "runtime": args.runtime_image},
            "build argument base pins disagree with lock")
    # Every package inherited from Micro must also be supplied by the locked
    # full overlay, so a base refresh cannot silently introduce an unlisted RPM.
    inherited = subprocess.check_output([
        "rpm", "--dbpath", "/tmp/micro-rpm-db", "-qa", "--qf", "%{NAME}\n",
    ], text=True).splitlines()
    inherited = {name for name in inherited if name != "gpg-pubkey"}
    locked_names = {identity(e)[0] for e in lock["architectures"][args.architecture]}
    require(inherited and inherited <= locked_names, "Micro contains RPMs absent from lock")
    install(lock, args.architecture, Path("/runtime"))


if __name__ == "__main__":
    main()
