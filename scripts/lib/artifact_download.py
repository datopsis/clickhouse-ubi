"""Standard-library-only, bounded curl downloads with per-response verification."""

import re
import subprocess
import tempfile
import time
from pathlib import Path

# DNS/connection failures, interrupted connections/transfers, and timeouts.
TRANSIENT_CURL_ERRORS = {5, 6, 7, 18, 28, 52, 55, 56}


def download(path, url, verify):
    """Try a URL at most three times; verification errors always fail closed."""
    with tempfile.TemporaryDirectory(prefix="artifact-headers-") as directory:
        headers = Path(directory) / "headers"
        for attempt in range(3):
            path.unlink(missing_ok=True)
            headers.unlink(missing_ok=True)
            result = subprocess.run([
                "curl", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
                "--tlsv1.2", "--connect-timeout", "30", "--max-time", "300",
                "--dump-header", str(headers), "--write-out", "%{http_code}",
                "--output", str(path), url,
            ], capture_output=True, text=True)
            status = int(result.stdout.strip() or "0")
            if result.returncode == 0:
                try:
                    # Only the final response counts after redirects/proxy negotiation.
                    response = re.split(r"(?m)^HTTP/[^ ]+ ", headers.read_text())[-1]
                    lengths = re.findall(r"(?im)^content-length: *([0-9]+) *$", response)
                    if len(lengths) != 1 or path.stat().st_size != int(lengths[0]):
                        raise ValueError(f"size mismatch or missing Content-Length: {url}")
                    verify(path)
                except Exception:
                    path.unlink(missing_ok=True)
                    raise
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
