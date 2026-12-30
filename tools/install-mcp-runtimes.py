#!/usr/bin/env python3
"""Install the pinned MCP programs that the launchers expect.

usage: install-mcp-runtimes.py [zhtw] [hackmd] [moodle] [playwright]

Installs into ~/.local/share/opencode-extension-manager and skips what is already
there. Every download is checked against a pinned digest before use:

  moodle      official v0.1.4 release archive
  playwright  three npm archives and one Chromium build, without npm or npx
  zhtw        built from the pinned commit with `cargo build --locked`
  hackmd      the same; upstream no longer offers the reviewed archive

A local build is not byte-identical to the reviewed binary, so its digest is saved
as `binary.sha256` next to it, where knowledge-mcp-launcher.py looks for it.
"""

import base64
import hashlib
import io
import os
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LAUNCHER = runpy.run_path(
    str(REPO / "opencode/.config/opencode/scripts/knowledge-mcp-launcher.py")
)
MANAGER = LAUNCHER["MANAGER"]
RUNTIME = MANAGER / "runtime"

MOODLE = (
    (
        "https://github.com/G36maid/moodle-mcp/releases/download/v0.1.4/"
        "moodle-mcp-0.1.4-x86_64-unknown-linux-gnu.tar.gz"
    ),
    "9c35a8524c1ad668ecbfcec76ad487771ac0589fcfa1d963c556aaa598676e29",
)
SOURCES = {
    "zhtw": "https://github.com/sysprog21/zhtw-mcp",
    "hackmd": "https://github.com/sysprog21/hackmd-mcp",
}
# The zhtw source needs this file, generated from OpenCC dictionaries at a pinned commit.
ZHTW_TABLES = (
    "src/engine/s2t_data.rs",
    "30e1907047fc97f3faa59817f26239e5bcdf1bda5fb2fce0142b4d1e3680f0fb",
)
PLAYWRIGHT = "vendor-microsoft-playwright-mcp/0.0.79"
NPM = {
    "@playwright/mcp": (
        "https://registry.npmjs.org/@playwright/mcp/-/mcp-0.0.79.tgz",
        "VpqD4a3vFyGQMY9sh3UJiO6wjcurggkljKfAyCHL0QWGY5m6Ehr3MNsAAHPDHO//n13g0PCjpHatAOiulrqdZQ==",
    ),
    "playwright": (
        "https://registry.npmjs.org/playwright/-/playwright-1.63.0-alpha-2026-08-05.tgz",
        "zbGZUK+JYkoDV3cUgfvh2czTBJL34Gmz5gHVI25xiIpvYSR17Q1M7TS8hnwECUe+IkKaeXbKrSyJTyogm2DVWw==",
    ),
    "playwright-core": (
        "https://registry.npmjs.org/playwright-core/-/playwright-core-1.63.0-alpha-2026-08-05.tgz",
        "YussvUybTfBtyYbGXWh43f+5kNP03wg98M6mu4DphYET7PSbNVajsdLGjWE1xrsjqOw32i2wFlRP7U5mcOpMZg==",
    ),
}
CHROMIUM = (
    (
        "https://storage.googleapis.com/chrome-for-testing-public/152.0.7977.8/linux64/"
        "chrome-linux64.zip"
    ),
    "zmqkBoA6dC/1R6NdwNNHV7u0kOx2IWtOXU7NTG/1ZQxEFYH0f4la05A7UycZ57aki7dHHSvMtmUWI1s6ySnKAQ==",
)


def download(url, expected, algorithm):
    print(f"Downloading {url}", flush=True)
    with urllib.request.urlopen(url, timeout=60) as response:
        data = response.read()
    digest = hashlib.new(algorithm, data).digest()
    actual = (
        digest.hex() if algorithm == "sha256" else base64.b64encode(digest).decode()
    )
    if actual != expected:
        raise SystemExit(f"Digest mismatch, nothing installed: {url}")
    return data


def staging(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix=".staging-", dir=target.parent)


def activate(staged, target):
    if target.exists():
        raise SystemExit(f"{target} exists but is incomplete; move it away first")
    staged.chmod(0o700)
    staged.rename(target)
    print(f"Installed {target}")


def build(name, commit, directory):
    if not shutil.which("cargo"):
        raise SystemExit(f"cargo is needed to build {name}; run `just mcp-runtimes`")
    source = directory / "source"
    git = ["git", "-C", str(source)]
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(
        [*git, "fetch", "-q", "--depth=1", SOURCES[name], commit], check=True
    )
    subprocess.run([*git, "checkout", "-q", "FETCH_HEAD"], check=True)
    head = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    if head != commit:
        raise SystemExit(f"Unexpected commit for {name}: {head}")
    if name == "zhtw":
        tables, expected = ZHTW_TABLES
        subprocess.run(
            [sys.executable, "scripts/gen-s2t-tables.py"], cwd=source, check=True
        )
        if hashlib.sha256((source / tables).read_bytes()).hexdigest() != expected:
            raise SystemExit("Unexpected zhtw conversion tables, nothing installed")
    subprocess.run(["cargo", "build", "--release", "--locked"], cwd=source, check=True)
    return (source / f"target/release/{name}-mcp").read_bytes()


def install_native(name):
    relative, reviewed = LAUNCHER["SERVERS"][name]
    target = RUNTIME / relative
    binary = target / f"{name}-mcp"
    if binary.is_file() and hashlib.sha256(binary.read_bytes()).hexdigest() in LAUNCHER[
        "accepted_digests"
    ](name, target):
        print(f"{name}: already installed")
        return
    with staging(target) as folder:
        folder = Path(folder)
        if name == "moodle":
            with tarfile.open(
                fileobj=io.BytesIO(download(*MOODLE, "sha256"))
            ) as archive:
                member = "moodle-mcp-0.1.4-x86_64-unknown-linux-gnu/moodle-mcp"
                data = archive.extractfile(member).read()
        else:
            data = build(name, Path(relative).name, folder)
        digest = hashlib.sha256(data).hexdigest()
        staged = folder / "runtime"
        staged.mkdir()
        if digest != reviewed:
            if name == "moodle":
                raise SystemExit("Unexpected moodle binary, nothing installed")
            (staged / "binary.sha256").write_text(digest + "\n")
            (staged / "binary.sha256").chmod(0o600)
        (staged / f"{name}-mcp").write_bytes(data)
        (staged / f"{name}-mcp").chmod(0o700)
        if name == "zhtw":
            memory = MANAGER / "state/knowledge-zhtw/translation-memory.json"
            (staged / "project.toml").write_text(f'translation_memory = "{memory}"\n')
        activate(staged, target)


def extract_npm(data, target):
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        members = []
        for member in archive.getmembers():
            member.name = member.name.partition("/")[2]  # drop "package/"
            if member.name:
                members.append(member)
        archive.extractall(target, members=members, filter="data")


def extract_zip(data, target):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            path = Path(archive.extract(info, target))
            mode = info.external_attr >> 16
            if stat.S_ISREG(mode):
                path.chmod(mode & 0o755)


def install_playwright():
    target = RUNTIME / PLAYWRIGHT
    if (target / "node_modules/@playwright/mcp/cli.js").is_file() and os.access(
        target / "browsers/chromium/chrome-linux64/chrome", os.X_OK
    ):
        print("playwright: already installed")
        return
    with staging(target) as folder:
        staged = Path(folder) / "runtime"
        for package, (url, expected) in NPM.items():
            path = staged / "node_modules" / package
            path.mkdir(parents=True)
            extract_npm(download(url, expected, "sha512"), path)
        extract_zip(download(*CHROMIUM, "sha512"), staged / "browsers/chromium")
        activate(staged, target)


def main():
    known = [*LAUNCHER["SERVERS"], "playwright"]
    names = sys.argv[1:] or known
    if set(names) - set(known):
        raise SystemExit(__doc__)
    os.umask(0o077)
    for name in names:
        install_playwright() if name == "playwright" else install_native(name)


if __name__ == "__main__":
    main()
