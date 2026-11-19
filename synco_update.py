# SPDX-License-Identifier: GPL-3.0-or-later
"""Public GitHub release metadata and verified Windows installer downloads."""
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, unquote
from urllib.request import urlopen

REPO = "https://github.com/Sdomit/Synco"
API = "https://api.github.com/repos/Sdomit/Synco/releases"
DAY = 24 * 60 * 60
NUMBER = r"(0|[1-9][0-9]*)"
IDS = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
SEMVER = re.compile(rf"v?{NUMBER}\.{NUMBER}\.{NUMBER}(?:-({IDS}))?(?:\+{IDS})?")


def version_number(value):
    match = SEMVER.fullmatch(value)
    if not match:
        raise ValueError("Invalid semantic version")
    major, minor, patch, pre = match.groups()
    identifiers = []
    for part in pre.split(".") if pre else ():
        if part.isdigit() and len(part) > 1 and part.startswith("0"):
            raise ValueError("Invalid numeric prerelease identifier")
        identifiers.append((0, int(part)) if part.isdigit() else (1, part))
    return int(major), int(minor), int(patch), pre is None, tuple(identifiers)


def read_small(url, limit):
    with urlopen(url, timeout=5) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Release metadata exceeds the size limit")
    return data


def release_info(record, current, include_pre):
    tag = record["tag_name"]
    try:
        key = version_number(tag)
    except (ValueError, TypeError):
        return None
    if (record["draft"] or (not include_pre and (record["prerelease"] or not key[3]))
            or key <= version_number(current)):
        return None
    version = tag.removeprefix("v")
    notes = f"{REPO}/releases/tag/{tag}"
    if unquote(record["html_url"]) != notes:
        raise ValueError("Unexpected release notes URL")
    name = f"Synco-{version}-Setup.exe"
    assets = {}
    for asset in record["assets"]:
        filename = asset["name"]
        if filename in (name, "SHA256SUMS.txt") and asset["state"] == "uploaded":
            if unquote(asset["browser_download_url"]) != f"{REPO}/releases/download/{tag}/{filename}":
                raise ValueError("Unexpected release asset URL")
            assets[filename] = asset
    return dict(tag=tag, version=version, notes=notes, name=name, assets=assets)


def check_update(current, include_pre=False):
    if not include_pre:
        return release_info(json.loads(read_small(API + "/latest", 1024 * 1024)), current, False)
    best = None
    page = 1
    while True:
        records = json.loads(read_small(f"{API}?per_page=100&page={page}", 8 * 1024 * 1024))
        for record in records:
            release = release_info(record, current, True)
            if release and (not best or version_number(release["version"]) > version_number(best["version"])):
                best = release
        if len(records) < 100:
            return best
        page += 1


def release_by_tag(tag, current, include_pre):
    version_number(tag)
    record = json.loads(read_small(f"{API}/tags/{quote(tag, safe='')}", 1024 * 1024))
    info = release_info(record, current, include_pre)
    if not info or info["tag"] != tag:
        raise ValueError("This release is no longer available for this update channel.")
    return info


def expected_hash(release):
    name, assets = release["name"], release["assets"]
    if name not in assets:
        raise ValueError("This release has no Windows installer.")
    digest = assets[name].get("digest")
    if digest is not None:
        match = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", digest)
        if not match:
            raise ValueError("Invalid SHA-256 release digest.")
        return match[1].lower()
    if "SHA256SUMS.txt" in assets:
        lines = read_small(assets["SHA256SUMS.txt"]["browser_download_url"], 65536).decode("utf-8-sig").splitlines()
        pattern = re.compile(r"([0-9a-fA-F]{64}) [ *]" + re.escape(name))
        hashes = [match[1].lower() for line in lines if (match := pattern.fullmatch(line))]
        if len(hashes) == 1:
            return hashes[0]
    raise ValueError("The release has no unique SHA-256 checksum for this installer.")


def download(release, folder, cancel, progress):
    expected = expected_hash(release)
    asset = release["assets"][release["name"]]
    folder.mkdir(parents=True, exist_ok=True)
    size = asset["size"]
    if type(size) is not int or size <= 0:
        raise ValueError("Invalid published installer size.")
    received = 0
    digest = hashlib.sha256()
    output = tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False)
    partial = Path(output.name)
    try:
        with output, urlopen(asset["browser_download_url"], timeout=5) as response:
            while not cancel.is_set():
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                received += len(chunk)
                if received > size:
                    raise ValueError("Installer exceeds the published size.")
                digest.update(chunk)
                output.write(chunk)
                progress(received * 100 // size)
        if cancel.is_set():
            raise InterruptedError("Download cancelled.")
        if received != size or digest.hexdigest() != expected:
            raise ValueError("Installer SHA-256 or size mismatch.")
        target = folder / release["name"]
        partial.replace(target)
        return target, expected
    finally:
        partial.unlink(missing_ok=True)


@contextmanager
def verified_installer(path, expected):
    # Deny writes and renames through the Windows launch, including during the close/save dialog.
    if os.name == "nt":
        import _winapi
        import msvcrt
        handle = _winapi.CreateFile(str(path), 0x80000000, 1, 0, 3, 0, 0)
        stream = os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb")
    else:
        stream = path.open("rb")
    with stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Installer SHA-256 mismatch before launch.")
        yield path
