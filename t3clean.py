#!/usr/bin/env python3
"""CLI entrypoint for t3-code-plugin (t3clean-compatible).

Pure Python 3.10+ standard-library tool that chains upstream
t3-code-no-telemetry patches (0001 + 0002) with 0003-plugin-loader.patch,
verifies zero telemetry leakage, builds/deploys Linux desktop and server
artifacts, and exports the AUR/Arch recipe.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from t3clean import DEFAULT_NO_TELEMETRY_REPO_URL, DEFAULT_REF, DEFAULT_REPO_URL  # noqa: E402
from t3clean.aur import export_aur_package  # noqa: E402
from t3clean.builder import BuildOptions, VALID_TARGETS, build_target  # noqa: E402
from t3clean.deployer import (  # noqa: E402
    DeployOptions,
    deploy_server,
    list_backups,
    rollback_server,
)
from t3clean.plugin_patcher import PatchAnchorNotFoundError, patch_plugin_loader  # noqa: E402
from t3clean.source import fetch_source, resolve_latest_github_release  # noqa: E402
from t3clean.upstream_patches import (  # noqa: E402
    apply_upstream_patch_bundle,
    resolve_upstream_patch_bundle,
)
from t3clean.verifier import VerifyOptions, verify_artifact  # noqa: E402


def _add_json_flag(parser: argparse.ArgumentParser, *, root: bool = False) -> None:
    if root:
        parser.add_argument(
            "--json",
            action="store_true",
            default=False,
            help="Emit machine-readable JSON output.",
        )
    else:
        parser.add_argument(
            "--json",
            dest="json_sub",
            action="store_true",
            default=False,
            help="Emit machine-readable JSON output.",
        )


def _wants_json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False) or getattr(args, "json_sub", False))


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _emit_error(message: str, *, as_json: bool) -> int:
    if as_json:
        _emit_json({"ok": False, "error": message})
    else:
        print(f"ERROR: {message}", file=sys.stderr)
    return 1


def _cmd_fetch(args: argparse.Namespace) -> int:
    as_json = _wants_json(args)
    dest = Path(args.dest).expanduser().resolve()
    result = fetch_source(dest=dest, ref=args.ref, repo_url=args.repo_url)
    if as_json:
        _emit_json({"ok": True, "dest": str(dest), **result})
    else:
        print(f"Fetched {result.get('resolved_ref', args.ref)} -> {dest}")
        print(f"  commit : {result.get('commit', 'unknown')}")
        print(f"  version: {result.get('version', 'unknown')}")
    return 0


def _cmd_patch(args: argparse.Namespace) -> int:
    as_json = _wants_json(args)
    source_dir = Path(args.source).expanduser().resolve()
    no_telemetry_dir = Path(args.no_telemetry_dir).expanduser().resolve() if args.no_telemetry_dir else None
    bundle = resolve_upstream_patch_bundle(
        repo_root=REPO_ROOT,
        no_telemetry_dir=no_telemetry_dir,
        no_telemetry_repo_url=args.no_telemetry_repo,
        no_telemetry_tag=args.no_telemetry_tag,
    )
    upstream_applied = apply_upstream_patch_bundle(
        source_dir, bundle, dry_run=bool(args.dry_run)
    )
    results = patch_plugin_loader(source_dir, dry_run=bool(args.dry_run))
    if as_json:
        _emit_json(
            {
                "ok": True,
                "source": str(source_dir),
                "dry_run": bool(args.dry_run),
                "upstream_bundle_origin": bundle.origin,
                "upstream_applied": upstream_applied,
                "results": [asdict(item) for item in results],
            }
        )
    else:
        mode = " (dry-run)" if args.dry_run else ""
        print(f"Patched source tree{mode}: {source_dir}")
        print(
            f"  [UPSTREAM] {bundle.origin} -> "
            f"{'applied 0001+0002' if upstream_applied else 'already patched'}"
        )
        for item in results:
            if item.already_patched and not item.changed:
                status = "ALREADY"
            elif item.changed and args.dry_run:
                status = "DRY-RUN"
            elif item.changed:
                status = "PATCHED"
            else:
                status = "SKIPPED"
            print(f"  [{status:7s}] {item.rule_id}: {item.relative_path} — {item.summary}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    as_json = _wants_json(args)
    artifact_path = Path(args.artifact).expanduser().resolve()
    options = VerifyOptions(
        keep_updater=bool(args.keep_updater),
        strict_offline=bool(args.strict_offline),
    )
    report = verify_artifact(artifact_path, options)
    if as_json:
        _emit_json(
            {
                "ok": report.ok,
                "artifact": str(artifact_path),
                "scanned_files": report.scanned_files,
                "findings": [asdict(item) for item in report.findings],
            }
        )
    else:
        if report.ok:
            print(f"OK: {artifact_path} ({report.scanned_files} file(s) scanned, 0 findings)")
        else:
            print(
                f"FAILED: {artifact_path} ({len(report.findings)} finding(s) in "
                f"{report.scanned_files} file(s) scanned)",
                file=sys.stderr,
            )
            for item in report.findings:
                print(f"  - [{item.rule}] {item.path}: {item.detail}", file=sys.stderr)
    return 0 if report.ok else 1


def _cmd_build(args: argparse.Namespace) -> int:
    as_json = _wants_json(args)
    source_dir = Path(args.source).expanduser().resolve()
    if not source_dir.exists() or args.ref is not None:
        fetch_source(
            dest=source_dir,
            ref=args.ref or DEFAULT_REF,
            repo_url=args.repo_url,
        )

    no_telemetry_dir = Path(args.no_telemetry_dir).expanduser().resolve() if args.no_telemetry_dir else None
    if not args.skip_patch:
        bundle = resolve_upstream_patch_bundle(
            repo_root=REPO_ROOT,
            no_telemetry_dir=no_telemetry_dir,
            no_telemetry_repo_url=args.no_telemetry_repo,
            no_telemetry_tag=args.no_telemetry_tag,
            expected_ref=args.ref,
        )
        apply_upstream_patch_bundle(source_dir, bundle, dry_run=False)
        patch_plugin_loader(source_dir, dry_run=False)

    options = BuildOptions(
        source_dir=source_dir,
        target=args.target,
        arch=args.arch,
        version=args.version,
        output_dir=Path(args.output_dir).expanduser().resolve() if args.output_dir else None,
        cache_dir=Path(args.cache_dir).expanduser().resolve() if args.cache_dir else None,
        jobs=args.jobs,
        bootstrap_toolchain=bool(args.bootstrap_toolchain),
        use_system_electron=bool(args.use_system_electron),
        system_electron_bin=args.system_electron_bin,
        sourcemap=bool(args.sourcemap),
        skip_install=bool(args.skip_install),
        skip_verify=bool(args.skip_verify),
        keep_updater=bool(args.keep_updater),
        keep_cloud=bool(args.keep_cloud),
        strict_offline=bool(args.strict_offline),
        skip_patch=True,  # already applied above
    )
    artifact = build_target(options)
    if as_json:
        _emit_json({"ok": True, "artifact": str(artifact), "target": args.target, "arch": args.arch})
    else:
        print(f"Built & verified artifact: {artifact}")
    return 0


def _cmd_deploy_server(args: argparse.Namespace) -> int:
    as_json = _wants_json(args)
    options = DeployOptions(
        archive_path=Path(args.archive).expanduser().resolve(),
        t3_home=Path(args.t3_home).expanduser().resolve(),
        bin_dir=Path(args.bin_dir).expanduser().resolve(),
        unit_dir=Path(args.unit_dir).expanduser().resolve() if args.unit_dir else None,
        version=args.version,
        clean_anonymous_id=not bool(args.keep_anonymous_id),
        dry_run=bool(args.dry_run),
        skip_verify=bool(args.skip_verify),
        skip_systemctl=bool(args.skip_systemctl),
        max_backups=args.max_backups,
    )
    result = deploy_server(options)
    if as_json:
        _emit_json({"ok": True, **result})
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


def _cmd_rollback_server(args: argparse.Namespace) -> int:
    as_json = _wants_json(args)
    t3_home = Path(args.t3_home).expanduser().resolve()
    if args.list:
        backups = list_backups(t3_home)
        if as_json:
            _emit_json({"ok": True, "backups": backups})
        else:
            for item in backups:
                print(
                    f"{item.get('backup_id')}  version={item.get('previous_version')}  "
                    f"created={item.get('created_at')}"
                )
        return 0

    result = rollback_server(
        t3_home=t3_home,
        bin_dir=Path(args.bin_dir).expanduser().resolve(),
        unit_dir=Path(args.unit_dir).expanduser().resolve() if args.unit_dir else None,
        backup_id=args.backup,
        restore_db=bool(args.restore_db),
        skip_systemctl=bool(args.skip_systemctl),
    )
    if as_json:
        _emit_json({"ok": True, **result})
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


def _cmd_export_aur(args: argparse.Namespace) -> int:
    as_json = _wants_json(args)
    out_dir = Path(args.out).expanduser().resolve()
    no_telemetry_dir = Path(args.no_telemetry_dir).expanduser().resolve() if args.no_telemetry_dir else None
    source_dir = Path(args.source_dir).expanduser().resolve() if args.source_dir else None
    source_tarball = Path(args.source_tarball).expanduser().resolve() if args.source_tarball else None
    result = export_aur_package(
        REPO_ROOT,
        out_dir,
        upstream_ref=args.ref,
        pkgrel=int(args.pkgrel),
        source_dir=source_dir,
        source_tarball=source_tarball,
        source_sha256=args.source_sha256,
        no_telemetry_dir=no_telemetry_dir,
        no_telemetry_repo_url=args.no_telemetry_repo,
        no_telemetry_tag=args.no_telemetry_tag,
        skip_verify=bool(args.skip_verify),
        repo_url=args.repo_url,
    )
    payload = {
        "ok": True,
        "out_dir": str(result.out_dir),
        "ref": result.ref,
        "resolved_ref": result.resolved_ref,
        "pkgver": result.pkgver,
        "pkgrel": result.pkgrel,
        "source_archive": result.source_archive,
        "source_url": result.source_url,
        "source_sha256": result.source_sha256,
        "vp_version": result.vp_version,
        "upstream_origin": result.upstream_origin,
        "upstream_tag": result.upstream_tag,
        "patch_files": list(result.patch_files),
        "verified_files": result.verified_files,
        "files": [str(p) for p in result.files],
    }
    if as_json:
        _emit_json(payload)
    else:
        print(f"Exported AUR recipe -> {result.out_dir}")
        print(f"  upstream : {result.upstream_origin}")
        print(f"  ref      : {result.resolved_ref} (pkgver={result.pkgver}, pkgrel={result.pkgrel})")
        print(f"  patches  : {', '.join(result.patch_files)}")
        print(f"  verified : {result.verified_files} file(s), 0 telemetry findings")
    return 0


def _cmd_latest_release(args: argparse.Namespace) -> int:
    as_json = _wants_json(args)
    data = resolve_latest_github_release(args.repo_url)
    if as_json:
        _emit_json({"ok": True, **data})
    else:
        print(f"{data['tag']} ({data['html_url']})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="t3clean.py",
        description="Toolchain for t3-code-plugin (no-telemetry + minimal plugin loader).",
    )
    _add_json_flag(parser, root=True)
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch upstream T3 Code source.")
    _add_json_flag(p_fetch)
    p_fetch.add_argument("--ref", default=DEFAULT_REF)
    p_fetch.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    p_fetch.add_argument("--dest", required=True)
    p_fetch.set_defaults(func=_cmd_fetch)

    p_patch = sub.add_parser("patch", help="Apply 0001+0002 and 0003-plugin-loader.patch.")
    _add_json_flag(p_patch)
    p_patch.add_argument("--source", required=True)
    p_patch.add_argument("--no-telemetry-dir", default=None)
    p_patch.add_argument("--no-telemetry-repo", default=DEFAULT_NO_TELEMETRY_REPO_URL)
    p_patch.add_argument("--no-telemetry-tag", default=None)
    p_patch.add_argument("--dry-run", action="store_true", default=False)
    p_patch.set_defaults(func=_cmd_patch)

    p_verify = sub.add_parser("verify", help="Scan artifact or source tree for telemetry.")
    _add_json_flag(p_verify)
    p_verify.add_argument("--artifact", required=True)
    p_verify.add_argument("--keep-updater", action="store_true", default=False)
    p_verify.add_argument("--strict-offline", action="store_true", default=False)
    p_verify.set_defaults(func=_cmd_verify)

    p_build = sub.add_parser("build", help="Fetch, patch, build, and verify target artifact.")
    _add_json_flag(p_build)
    p_build.add_argument("--source", required=True)
    p_build.add_argument("--ref", default=None)
    p_build.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    p_build.add_argument("--no-telemetry-dir", default=None)
    p_build.add_argument("--no-telemetry-repo", default=DEFAULT_NO_TELEMETRY_REPO_URL)
    p_build.add_argument("--no-telemetry-tag", default=None)
    p_build.add_argument("--target", choices=VALID_TARGETS, default="desktop-dir")
    p_build.add_argument("--arch", choices=("x64", "arm64"), default="x64")
    p_build.add_argument("--version", default=None)
    p_build.add_argument("--output-dir", default=None)
    p_build.add_argument("--cache-dir", default=None)
    p_build.add_argument("--jobs", type=int, default=None)
    p_build.add_argument("--bootstrap-toolchain", action="store_true", default=False)
    p_build.add_argument("--use-system-electron", action="store_true", default=False)
    p_build.add_argument("--system-electron-bin", default="electron")
    p_build.add_argument("--sourcemap", action="store_true", default=False)
    p_build.add_argument("--skip-install", action="store_true", default=False)
    p_build.add_argument("--skip-verify", action="store_true", default=False)
    p_build.add_argument("--keep-updater", action="store_true", default=False)
    p_build.add_argument("--keep-cloud", action="store_true", default=False)
    p_build.add_argument("--strict-offline", action="store_true", default=False)
    p_build.add_argument("--skip-patch", action="store_true", default=False)
    p_build.set_defaults(func=_cmd_build)

    p_deploy = sub.add_parser("deploy-server", help="Deploy verified server archive.")
    _add_json_flag(p_deploy)
    p_deploy.add_argument("--archive", required=True)
    p_deploy.add_argument("--t3-home", default="~/.t3")
    p_deploy.add_argument("--bin-dir", default="~/.local/bin")
    p_deploy.add_argument("--unit-dir", default=None)
    p_deploy.add_argument("--version", default=None)
    p_deploy.add_argument("--keep-anonymous-id", action="store_true", default=False)
    p_deploy.add_argument("--dry-run", action="store_true", default=False)
    p_deploy.add_argument("--skip-verify", action="store_true", default=False)
    p_deploy.add_argument("--skip-systemctl", action="store_true", default=False)
    p_deploy.add_argument("--max-backups", type=int, default=None)
    p_deploy.set_defaults(func=_cmd_deploy_server)

    p_rb = sub.add_parser("rollback-server", help="List or rollback server backups.")
    _add_json_flag(p_rb)
    p_rb.add_argument("--t3-home", default="~/.t3")
    p_rb.add_argument("--bin-dir", default="~/.local/bin")
    p_rb.add_argument("--unit-dir", default=None)
    p_rb.add_argument("--list", action="store_true", default=False)
    p_rb.add_argument("--backup", default=None)
    p_rb.add_argument("--restore-db", action="store_true", default=False)
    p_rb.add_argument("--skip-systemctl", action="store_true", default=False)
    p_rb.set_defaults(func=_cmd_rollback_server)

    p_aur = sub.add_parser("export-aur", help="Generate flat AUR/Arch recipe in --out.")
    _add_json_flag(p_aur)
    p_aur.add_argument("--out", required=True)
    p_aur.add_argument("--ref", default=DEFAULT_REF)
    p_aur.add_argument("--pkgrel", type=int, default=1)
    p_aur.add_argument("--source-dir", default=None)
    p_aur.add_argument("--source-tarball", default=None)
    p_aur.add_argument("--source-sha256", default=None)
    p_aur.add_argument("--no-telemetry-dir", default=None)
    p_aur.add_argument("--no-telemetry-repo", default=DEFAULT_NO_TELEMETRY_REPO_URL)
    p_aur.add_argument("--no-telemetry-tag", default=None)
    p_aur.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    p_aur.add_argument("--skip-verify", action="store_true", default=False)
    p_aur.set_defaults(func=_cmd_export_aur)

    p_latest = sub.add_parser("latest-release", help="Query latest upstream GitHub release.")
    _add_json_flag(p_latest)
    p_latest.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    p_latest.set_defaults(func=_cmd_latest_release)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = _wants_json(args)
    try:
        return int(args.func(args))
    except PatchAnchorNotFoundError as exc:
        return _emit_error(f"Plugin patch anchor drift: {exc}", as_json=as_json)
    except Exception as exc:  # pragma: no cover - top-level CLI error boundary
        return _emit_error(str(exc), as_json=as_json)


if __name__ == "__main__":
    raise SystemExit(main())
