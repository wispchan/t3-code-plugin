# t3-code-plugin

自用的 **T3 Code 去遥测 + 极薄插件宿主（Plugin Loader）** 构建工具链与链式打包仓库。

> **插件开发与接口文档**：见 [docs/plugin-api.md](./docs/plugin-api.md)（说明本宿主与官方 PR [#40222](https://github.com/pingdotgg/t3code/pull/40222) 插件标准的关系、完整的 `plugin.json` / `WebPluginHost` / `ServerPluginHost` API 参考与最小可运行示例）。

- 复用 [`t3-code-no-telemetry`](https://github.com/wispchan/t3-code-no-telemetry) 发布的 `0001-strip-telemetry.patch` 与 `0002-linux-build-compat.patch`（不重复维护去遥测逻辑）。
- 在此之上叠加 `0003-plugin-loader.patch`，提供兼容官方 PR #40222 `plugin.json`（`apiVersion: 1`）核心子集的前后端双端插件宿主（以及 `Settings -> 插件` 管理页、多文件 ESM 相对导入、URL/zip 安装与双端插件自动同步到远端）。
- 生成的 Arch 包 `t3-code-plugin` 与 `t3-code-no-telemetry` 双包并存（安装为 `/usr/bin/t3-code-plugin` / `T3 Code (Plugin)`，不替换原包，共享 `~/.t3` 数据与插件目录；由于 Electron 单实例锁，同一时间仅运行其中一个桌面窗口）。

## 链式 CI 工作流

1. `t3-code-no-telemetry` 更新并同步 `master` 后，通过 `AUR_SYNC_DISPATCH_REPO` 发送 `repository_dispatch (upstream-push)` 触发本仓 `update-check.yml`（同时有每日 `05:00 UTC` 定时兜底）。
2. `update-check.yml` 拉取最新 `0001 + 0002`，生成 `0003-plugin-loader.patch`，跑完 `unittest`、`bash -n`、`.SRCINFO` diff、`namcap` 与源码遥测扫描。
3. 全部通过后**自动推送到 `dev`** 并直接串联 `sync-master.yml` → `build-arch-pkg.yml`，构建 `t3-code-plugin-<pkgver>-<pkgrel>-x86_64.pkg.tar.zst` 并更新滚动 `pacman-repo` Release；仅在锚点漂移或校验失败时创建去重 Issue。

## 常用命令

```bash
# 导出 flat AUR 配方到 aur/
python3 ./t3clean.py export-aur --out aur --ref v0.1.17 --pkgrel 1

# 对源码树打补丁（0001+0002+0003）
python3 ./t3clean.py patch --source /path/to/t3code-src

# 构建桌面版（切勿放在 /tmp tmpfs 下）
python3 ./t3clean.py build --ref v0.1.17 --target desktop-dir \
  --source ~/.cache/t3-code-plugin-verify/src \
  --cache-dir ~/.cache/t3-code-plugin-verify/cache \
  --output-dir ~/.cache/t3-code-plugin-verify/out

# 构建 Ubuntu 服务端（与 aiseon 的 t3update 完全兼容）
python3 ./t3clean.py build --target server-sea --bootstrap-toolchain --source ...
```

## 插件仓库

配套插件放在独立的 `t3-code-plugins` 仓库（包含 `local.sidechat-status` 与 `local.antigravity-swarm`）。
