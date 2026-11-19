"""Assemble, sign and verify the offline Premiere payload before freezing Synco."""
import argparse
import hashlib
import os
import secrets
import shutil
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIGNER = ("https://raw.githubusercontent.com/Adobe-CEP/CEP-Resources/"
          "ab5e4e3e53a42fad08e1225a22a991bb1ffe73f6/ZXPSignCMD/4.1.3/x64/ZXPSignCmd.exe")
SHA256 = "ffc2223167225ce61d024eb463fc5ad1a1be16133f99ef334a646f7311916c98"


def build(tool=None, output=None, version=None):
    output = Path(output or ROOT / "build/editor-plugins/Synco.zxp")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        temp = Path(temp)
        if not tool:
            tool = temp / "ZXPSignCmd.exe"
            with urllib.request.urlopen(SIGNER, timeout=90) as response:
                tool.write_bytes(response.read())
            if hashlib.sha256(tool.read_bytes()).hexdigest() != SHA256:
                raise ValueError("Adobe signing tool checksum mismatch")
        tool = Path(tool).resolve(strict=True)
        payload = temp / "extension"
        shutil.copytree(ROOT / "plugins/premiere/com.synco.premiere", payload)
        shutil.copytree(ROOT / "plugins/shared", payload, dirs_exist_ok=True)
        manifest = payload / "CSXS/manifest.xml"
        tree = ET.parse(manifest)
        if version:
            tree.getroot().set("ExtensionBundleVersion", version)
            tree.find("ExtensionList/Extension").set("Version", version)
            tree.write(manifest, encoding="utf-8", xml_declaration=True)
        panel_version = tree.getroot().attrib["ExtensionBundleVersion"]
        page = payload / "index.html"
        page.write_bytes(page.read_bytes().replace(b"@SYNCO_VERSION@", panel_version.encode("ascii")))
        password = secrets.token_hex(24)
        certificate = temp / "signing.p12"
        signed = temp / "Synco.zxp"
        for args in (["-selfSignedCert", "NL", "North Holland", "Synco", "Synco", password, certificate],
                     ["-sign", payload, signed, certificate, password], ["-verify", signed]):
            result = subprocess.run([tool, *args], capture_output=True)
            if result.returncode:
                details = (result.stdout + result.stderr).decode(errors="replace").replace(password, "[redacted]")
                raise RuntimeError("Adobe signing failed: " + details)
        with zipfile.ZipFile(signed) as archive:
            if archive.testzip() or "META-INF/signatures.xml" not in archive.namelist():
                raise ValueError("Invalid signed Premiere package")
        signed.replace(output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--signer", default=os.environ.get("SYNCO_ZXPSIGNCMD"))
    parser.add_argument("--version")
    args = parser.parse_args()
    print(build(args.signer, version=args.version))
