"""One-command automated release pipeline:
1. Bumps APP_VERSION in app/version.py
2. Runs unit tests (tests/test_improvements.py)
3. Builds TV Streamer.exe + compact TV_Streamer_Patch.zip (~4.5 MB)
   (and full TV Streamer Setup.exe when --full is passed)
4. Automatically commits & pushes source code to GitHub (git add / commit / push)
5. Automatically creates GitHub Release v<version> and uploads the update assets!

Usage:
    .\\.venv\\Scripts\\python.exe publish_release.py 1.0.2 "Viteza mare de descarcare + patch rapid"
    .\\.venv\\Scripts\\python.exe publish_release.py 1.0.2 "Release complet" --full
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from app.version import GITHUB_REPO

ROOT = os.path.dirname(os.path.abspath(__file__))
VERSION_FILE = os.path.join(ROOT, "app", "version.py")


def _run(cmd, check=True, capture=False):
    print(">", " ".join(cmd))
    return subprocess.run(cmd, cwd=ROOT, check=check, capture_output=capture, text=True)


def _bump_version(new_ver: str):
    new_ver = new_ver.strip().lstrip("vV")
    if not re.match(r"^\d+\.\d+\.\d+$", new_ver):
        sys.exit(f"Invalid version '{new_ver}'. Use format X.Y.Z (e.g. 1.0.2).")
    with open(VERSION_FILE, encoding="utf-8") as fh:
        content = fh.read()
    updated, n = re.subn(r'APP_VERSION\s*=\s*"[^"]+"', f'APP_VERSION = "{new_ver}"', content, count=1)
    if n != 1:
        sys.exit("Could not locate APP_VERSION in app/version.py")
    with open(VERSION_FILE, "w", encoding="utf-8") as fh:
        fh.write(updated)
    print(f"Updated APP_VERSION -> {new_ver}")
    return new_ver


def _get_github_token() -> str:
    tok = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if tok:
        return tok
    # Reuse the token already saved by Windows Git Credential Manager for github.com
    try:
        proc = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if line.startswith("password="):
                    val = line.split("=", 1)[1].strip()
                    if val:
                        return val
    except Exception:  # noqa: BLE001
        pass
    return ""


def _git(args, check=True, capture=False):
    safe_root = ROOT.replace("\\", "/")
    return _run(["git", "-c", f"safe.directory={safe_root}", *args], check=check, capture=capture)


def _git_push_changes(ver: str, notes: str, push_tag: bool = False):
    if not os.path.isdir(os.path.join(ROOT, ".git")):
        print("Note: not a git repo yet — skipping git push.")
        return
    _git(["add", "-A"])
    status = _git(["status", "--porcelain"], capture=True)
    if status.stdout.strip():
        msg = f"Release v{ver}" + (f": {notes.splitlines()[0][:60]}" if notes else "")
        _git(["commit", "-m", msg])
    else:
        print("Git working tree already clean.")
    _git(["push", "origin", "HEAD"])
    if push_tag:
        tag = f"v{ver}"
        _git(["tag", "-f", "-a", tag, "-m", notes or f"TV Streamer {tag}"])
        _git(["push", "origin", f"refs/tags/{tag}", "--force"])
        print(f"\nTag {tag} pushed — GitHub Actions will build and publish the release automatically:")
        print(f"https://github.com/{GITHUB_REPO}/actions/workflows/release.yml")


def _gh_api(method: str, url: str, token: str, payload=None, raw_bytes=None, content_type="application/json"):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "TV-Streamer-Publisher/1.0",
    }
    data = None
    if raw_bytes is not None:
        data = raw_bytes
        headers["Content-Type"] = content_type
    elif payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            body = resp.read().decode("utf-8", "replace")
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        detail = e.read()[:400].decode("utf-8", "replace")
        raise RuntimeError(f"GitHub API HTTP {e.code}: {detail}") from None


def _publish_github_release(ver: str, notes: str, files: list[str]):
    tag = f"v{ver}"
    token = _get_github_token()
    if not token:
        print("\nCould not find a GitHub token (set GITHUB_TOKEN or sign in with git push once).")
        print(f"Upload manually at: https://github.com/{GITHUB_REPO}/releases/new?tag={tag}")
        for f in files:
            print("  Asset:", f)
        return

    api_base = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
    # Reuse existing release if tag already exists, else create it
    try:
        rel = _gh_api("GET", f"{api_base}/tags/{urllib.parse.quote(tag)}", token)
        print(f"Found existing GitHub Release {tag}")
    except RuntimeError:
        rel = _gh_api("POST", api_base, token, payload={
            "tag_name": tag,
            "name": f"TV Streamer {tag}",
            "body": notes or f"TV Streamer {tag}",
            "draft": False,
            "prerelease": False,
        })
        print(f"Created GitHub Release {tag}: {rel.get('html_url', '')}")

    upload_tmpl = (rel.get("upload_url") or "").split("{", 1)[0]
    if not upload_tmpl:
        raise RuntimeError("GitHub Release response missing upload_url.")

    existing = {a.get("name"): a.get("id") for a in (rel.get("assets") or [])}
    for fpath in files:
        fname = os.path.basename(fpath)
        if fname in existing:
            _gh_api("DELETE", f"{api_base}/assets/{existing[fname]}", token)
        size_mb = os.path.getsize(fpath) / (1024 * 1024)
        print(f"Uploading {fname} ({size_mb:.2f} MB) to GitHub Release {tag}…")
        with open(fpath, "rb") as fh:
            raw = fh.read()
        up_url = f"{upload_tmpl}?name={urllib.parse.quote(fname)}"
        ctype = "application/zip" if fname.lower().endswith(".zip") else "application/octet-stream"
        _gh_api("POST", up_url, token, raw_bytes=raw, content_type=ctype)
        print(f"Uploaded {fname} OK!")

    print(f"\nRelease LIVE: {rel.get('html_url', f'https://github.com/{GITHUB_REPO}/releases/tag/{tag}')}")


def main():
    ap = argparse.ArgumentParser(description="Build, git push, and publish a TV Streamer release to GitHub.")
    ap.add_argument("version", help="New version number, e.g. 1.0.2")
    ap.add_argument("notes", nargs="?", default="", help="Release notes shown in users' update pop-up")
    ap.add_argument("--full", action="store_true", help="Also rebuild & upload full TV Streamer Setup.exe (140 MB)")
    ap.add_argument("--ci", action="store_true", help="Push commit + tag v<version> and let GitHub Actions build & publish transparently")
    ap.add_argument("--no-push", action="store_true", help="Skip git add/commit/push")
    args = ap.parse_args()

    ver = _bump_version(args.version)

    # 1. Run test suite before building
    _run([sys.executable, os.path.join(ROOT, "tests", "test_improvements.py")])

    if args.ci:
        _git_push_changes(ver, args.notes, push_tag=True)
        return

    # 2. Build TV Streamer.exe + compact ~4.5 MB patch zip
    _run([sys.executable, os.path.join(ROOT, "build_exe.py"), "--with-keys"])
    _run([sys.executable, os.path.join(ROOT, "build_patch.py")])
    assets = [os.path.join(ROOT, "dist", "TV_Streamer_Patch.zip")]

    if args.full:
        _run([sys.executable, os.path.join(ROOT, "build_installer.py")])
        assets.append(os.path.join(ROOT, "dist", "TV Streamer Setup.exe"))

    # 3. Auto git push source code
    if not args.no_push:
        _git_push_changes(ver, args.notes)

    # 4. Auto-create GitHub Release & upload assets
    _publish_github_release(ver, args.notes, assets)


if __name__ == "__main__":
    main()
