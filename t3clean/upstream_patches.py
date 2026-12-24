"""Fetch, resolve, and apply upstream 0001/0002 patches from t3-code-no-telemetry."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.error
import urllib.request

from . import DEFAULT_NO_TELEMETRY_REPO_URL, PATCH_MARKER
from .source import parse_github_repo_slug

UPSTREAM_PATCH_NAMES: tuple[str, str] = (
    "0001-strip-telemetry.patch",
    "0002-linux-build-compat.patch",
)

_TELEMETRY_MARKER_FILE = "apps/server/src/telemetry/AnalyticsService.ts"


@dataclass(frozen=True)
class UpstreamPatchBundle:
    """Resolved 0001/0002 patch series and metadata from t3-code-no-telemetry."""

    source_kind: str  # "local-dir" | "github-release"
    origin: str
    tag: str | None
    pkgver: str | None
    upstream_ref: str | None
    source_sha256: str | None
    vp_version: str | None
    patches: dict[str, str]  # filename -> unified diff text


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def _parse_pkgbuild_var(text: str, name: str) -> str | None:
    match = re.search(rf"^{re.escape(name)}=(['\"]?)([^'\"\n]+)\1$", text, re.MULTILINE)
    return match.group(2).strip() if match else None


def _parse_srcinfo_source_sha256(srcinfo_text: str) -> str | None:
    sources: list[str] = []
    sums: list[str] = []
    for raw_line in srcinfo_text.splitlines():
        line = raw_line.strip()
        if line.startswith("source = "):
            sources.append(line.split("source = ", 1)[1].strip())
        elif line.startswith("sha256sums = "):
            sums.append(line.split("sha256sums = ", 1)[1].strip())
    for idx, src in enumerate(sources):
        if "t3code-" in src and ".tar.gz" in src and idx < len(sums):
            candidate = sums[idx].lower()
            if re.fullmatch(r"[0-9a-f]{64}", candidate):
                return candidate
    return None


def _load_bundle_from_dir(patch_dir: Path) -> UpstreamPatchBundle:
    resolved = patch_dir.expanduser().resolve()
    patches: dict[str, str] = {}
    for name in UPSTREAM_PATCH_NAMES:
        patch_path = resolved / name
        if not patch_path.is_file():
            raise FileNotFoundError(
                f"Missing required upstream patch {name!r} in {resolved}"
            )
        patches[name] = patch_path.read_text(encoding="utf-8")

    pkgver: str | None = None
    vp_version: str | None = None
    source_sha256: str | None = None
    pkgbuild_path = resolved / "PKGBUILD"
    if pkgbuild_path.is_file():
        pkgbuild_text = pkgbuild_path.read_text(encoding="utf-8")
        pkgver = _parse_pkgbuild_var(pkgbuild_text, "pkgver")
        vp_version = _parse_pkgbuild_var(pkgbuild_text, "_vp_version") or None

    srcinfo_path = resolved / ".SRCINFO"
    if srcinfo_path.is_file():
        source_sha256 = _parse_srcinfo_source_sha256(
            srcinfo_path.read_text(encoding="utf-8")
        )

    upstream_ref = f"v{pkgver}" if pkgver and re.match(r"^\d+\.\d+\.\d+", pkgver) else None
    return UpstreamPatchBundle(
        source_kind="local-dir",
        origin=str(resolved),
        tag=None,
        pkgver=pkgver,
        upstream_ref=upstream_ref,
        source_sha256=source_sha256,
        vp_version=vp_version,
        patches=patches,
    )


def _http_get_bytes(url: str, *, token: str | None = None, accept: str = "*/*") -> bytes:
    headers = {
        "Accept": accept,
        "User-Agent": "t3-code-plugin/t3clean",
    }
    auth_token = (token or os.environ.get("GITHUB_TOKEN") or "").strip()
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"Failed to fetch {url}: {exc}") from exc


def fetch_no_telemetry_release_bundle(
    repo_url: str = DEFAULT_NO_TELEMETRY_REPO_URL,
    *,
    tag: str | None = None,
    token: str | None = None,
) -> UpstreamPatchBundle:
    """Download 0001/0002 patches and recipe metadata from t3-code-no-telemetry Releases."""
    owner, repo = parse_github_repo_slug(repo_url)
    if tag:
        api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}"
    else:
        api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"

    payload = json.loads(
        _http_get_bytes(api_url, token=token, accept="application/vnd.github+json").decode("utf-8")
    )
    release_tag = str(payload.get("tag_name") or "").strip()
    assets = {
        str(a.get("name")): str(a.get("browser_download_url"))
        for a in (payload.get("assets") or [])
        if a.get("name") and a.get("browser_download_url")
    }

    patches: dict[str, str] = {}
    for name in UPSTREAM_PATCH_NAMES:
        url = assets.get(name)
        if not url:
            raise RuntimeError(
                f"Release {release_tag or '(unknown)'} of {owner}/{repo} lacks asset {name!r}"
            )
        patches[name] = _http_get_bytes(url, token=token).decode("utf-8")

    pkgver: str | None = None
    vp_version: str | None = None
    source_sha256: str | None = None

    if "PKGBUILD" in assets:
        pkgbuild_text = _http_get_bytes(assets["PKGBUILD"], token=token).decode("utf-8")
        pkgver = _parse_pkgbuild_var(pkgbuild_text, "pkgver")
        vp_version = _parse_pkgbuild_var(pkgbuild_text, "_vp_version") or None

    if ".SRCINFO" in assets:
        srcinfo_text = _http_get_bytes(assets[".SRCINFO"], token=token).decode("utf-8")
        source_sha256 = _parse_srcinfo_source_sha256(srcinfo_text)

    if not pkgver and release_tag:
        m = re.match(r"^v?(\d+\.\d+\.\d+)(?:-\d+)?$", release_tag)
        if m:
            pkgver = m.group(1)

    upstream_ref = f"v{pkgver}" if pkgver else None
    return UpstreamPatchBundle(
        source_kind="github-release",
        origin=f"https://github.com/{owner}/{repo}/releases/tag/{release_tag}",
        tag=release_tag or None,
        pkgver=pkgver,
        upstream_ref=upstream_ref,
        source_sha256=source_sha256,
        vp_version=vp_version,
        patches=patches,
    )


def resolve_upstream_patch_bundle(
    *,
    repo_root: Path | None = None,
    no_telemetry_dir: Path | None = None,
    no_telemetry_repo_url: str = DEFAULT_NO_TELEMETRY_REPO_URL,
    no_telemetry_tag: str | None = None,
    expected_ref: str | None = None,
    token: str | None = None,
) -> UpstreamPatchBundle:
    """Resolve 0001/0002 patches from explicit dir, sibling repo, or GitHub Releases."""
    if no_telemetry_dir is not None:
        return _load_bundle_from_dir(no_telemetry_dir)

    if no_telemetry_tag is None and repo_root is not None:
        sibling = repo_root.resolve().parent / "t3-code-no-telemetry" / "aur"
        if all((sibling / name).is_file() for name in UPSTREAM_PATCH_NAMES):
            bundle = _load_bundle_from_dir(sibling)
            if expected_ref is None or bundle.upstream_ref == expected_ref:
                return bundle

    return fetch_no_telemetry_release_bundle(
        no_telemetry_repo_url,
        tag=no_telemetry_tag,
        token=token,
    )


def apply_patch_text(
    source_dir: Path,
    patch_name: str,
    patch_text: str,
    *,
    dry_run: bool = False,
) -> None:
    """Apply a unified diff string to ``source_dir`` using GNU ``patch -Np1``."""
    patch_bin = shutil.which("patch")
    if not patch_bin:
        raise RuntimeError("GNU 'patch' executable not found in PATH")
    cmd = [patch_bin, "-Np1", "--batch", "--forward"]
    if dry_run:
        cmd.append("--dry-run")
    proc = subprocess.run(
        cmd,
        cwd=str(source_dir),
        input=patch_text,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise RuntimeError(f"Failed to apply patch {patch_name}: {detail}")


def is_no_telemetry_applied(source_dir: Path) -> bool:
    """Return True if 0001-strip-telemetry.patch marker is already present."""
    marker_file = source_dir / _TELEMETRY_MARKER_FILE
    if not marker_file.is_file():
        return False
    return PATCH_MARKER in marker_file.read_text(encoding="utf-8", errors="replace")


def apply_upstream_patch_bundle(
    source_dir: Path,
    bundle: UpstreamPatchBundle,
    *,
    dry_run: bool = False,
) -> bool:
    """Apply 0001 and 0002 idempotently; returns False when already applied."""
    if is_no_telemetry_applied(source_dir):
        return False
    for name in UPSTREAM_PATCH_NAMES:
        text = bundle.patches[name]
        if text:
            apply_patch_text(source_dir, name, text, dry_run=dry_run)
    return True


def patch_checksum(patch_text: str) -> str:
    """Return SHA-256 hex digest of UTF-8 encoded patch content."""
    return _sha256_bytes(patch_text.encode("utf-8"))
