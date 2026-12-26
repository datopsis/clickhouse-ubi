"""Locked ClickHouse archive URLs and integrity checks."""

import hashlib
import re
from pathlib import Path

from rpm_lock import ARCHITECTURES, require

PACKAGES = ("clickhouse-common-static", "clickhouse-server", "clickhouse-client")


def build_settings(root):
    text = (Path(root) / "Containerfile").read_text()
    versions = set(re.findall(r'^ARG CLICKHOUSE_VERSION="([0-9.]+)"$', text, re.MULTILINE))
    channels = re.findall(r'^ARG CLICKHOUSE_CHANNEL="([a-z]+)"$', text, re.MULTILINE)
    require(len(versions) == 1 and len(channels) == 1, "ambiguous ClickHouse build settings")
    return versions.pop(), channels[0]


def filename(package, version, architecture):
    require(package in PACKAGES and architecture in ARCHITECTURES, "unsupported archive")
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", version), "invalid ClickHouse version")
    return f"{package}-{version}-{architecture}.tgz"


def url_for(package, version, channel, architecture):
    require(channel in ("stable", "lts", "testing"), "invalid ClickHouse channel")
    return f"https://packages.clickhouse.com/tgz/{channel}/{filename(package, version, architecture)}"


def sha512_sidecar(path, expected_filename):
    fields = path.read_text().split()
    require(len(fields) == 2 and re.fullmatch(r"[0-9a-fA-F]{128}", fields[0])
            and fields[1] in (expected_filename, "*" + expected_filename), "invalid SHA-512 sidecar")
    return fields[0].lower()


def hashes(path):
    sha256, sha512 = hashlib.sha256(), hashlib.sha512()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha256.update(chunk)
            sha512.update(chunk)
    return sha256.hexdigest(), sha512.hexdigest()


def verify_archive(path, entry):
    require(path.stat().st_size == entry["size"], f"locked size mismatch: {path.name}")
    sha256, sha512 = hashes(path)
    require(sha256 == entry["sha256"], f"SHA-256 mismatch: {path.name}")
    require(sha512 == entry["sha512"], f"SHA-512 mismatch: {path.name}")


def validate(lock, version, channel):
    require(set(lock) == {"schema_version", "version", "channel", "architectures"}, "invalid archive lock fields")
    require(type(lock["schema_version"]) is int and lock["schema_version"] == 1, "unsupported archive schema")
    require(lock["version"] == version and lock["channel"] == channel, "archive lock/build settings disagree")
    require(set(lock["architectures"]) == set(ARCHITECTURES), "both archive architectures required")
    for architecture, entries in lock["architectures"].items():
        require(isinstance(entries, list) and len(entries) == len(PACKAGES), "missing or duplicate archive")
        for package, entry in zip(PACKAGES, entries):
            require(set(entry) == {"package", "url", "size", "sha256", "sha512"}, "invalid archive fields")
            require(entry["package"] == package, "archive package/order mismatch")
            require(entry["url"] == url_for(package, version, channel, architecture), "archive URL mismatch")
            require(type(entry["size"]) is int and entry["size"] > 0, "invalid archive size")
            for algorithm, length in (("sha256", 64), ("sha512", 128)):
                require(isinstance(entry[algorithm], str)
                        and re.fullmatch(rf"[0-9a-f]{{{length}}}", entry[algorithm]), "invalid archive digest")
