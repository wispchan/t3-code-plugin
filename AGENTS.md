# AGENTS.md

Stdlib-only Python 3.10+ toolchain (`t3clean.py`, `t3clean/`) that chains upstream `t3-code-no-telemetry` patches (`0001` + `0002`) with `0003-plugin-loader.patch` to build `t3-code-plugin` desktop and server artifacts.

## Invariants

- **Zero third-party Python dependencies**: strictly Python 3.10+ stdlib.
- **Do not duplicate de-telemetry logic**: always consume `0001-strip-telemetry.patch` and `0002-linux-build-compat.patch` via `t3clean/upstream_patches.py` (sibling `../t3-code-no-telemetry/aur/` locally or GitHub Releases in CI).
- **CLI parity with `t3-code-no-telemetry`**: keep `t3clean.py` flags (`fetch`, `patch`, `verify`, `build`, `deploy-server`, `rollback-server`, `export-aur`, `latest-release`) compatible so `t3update` on Ubuntu (`aiseon`) works unchanged.
- **Chained `master` branch**: strictly 7 files on orphan `master` (`PKGBUILD`, `.SRCINFO`, `0001-strip-telemetry.patch`, `0002-linux-build-compat.patch`, `0003-plugin-loader.patch`, `.gitignore`, `LICENSE`). Keep `.SRCINFO` free of `SKIP` checksums.
- **Build on real disk, never `/tmp`**: run `vp install` / `makepkg` under `$HOME/.cache/` so pnpm hardlinks work.
- **Never touch live `~/.t3/userdata/statev2.sqlite`** during automated verification; always use an isolated `T3CODE_HOME`.

## Verification Gate

```bash
python3 -W error::SyntaxWarning -m unittest discover -s tests -v
bash -n aur/PKGBUILD
(cd aur && diff -u .SRCINFO <(makepkg --printsrcinfo))
namcap aur/PKGBUILD
```
