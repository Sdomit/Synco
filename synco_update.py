# SPDX-License-Identifier: GPL-3.0-or-later
import json
import logging
import re
from urllib.parse import urlsplit
from urllib.request import urlopen


def web_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Expected an HTTP or HTTPS URL")
    return url


def version_number(value):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("Expected a three-part version")
    return tuple(map(int, value.split(".")))


def check_update(feed, current):
    try:
        with urlopen(web_url(feed), timeout=5) as response:
            data = response.read(65537)
        if len(data) > 65536:
            raise ValueError("Update feed exceeds 64 KiB")
        release = json.loads(data)
        version = release["version"]
        if version_number(version) > version_number(current):
            notes = release.get("notes", "")
            if not isinstance(notes, str):
                raise ValueError("Expected text release notes")
            return version, web_url(release["url"]), notes
    except Exception as exc:
        logging.getLogger(__name__).warning("Update check failed: %s", exc)
