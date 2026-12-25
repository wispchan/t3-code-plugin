#!/usr/bin/env bash
set -euo pipefail

# Build coexisting Debian/Ubuntu (.deb) and Fedora/openSUSE (.rpm) desktop packages
# for t3-code-plugin from a prebuilt linux-unpacked directory.

usage() {
  cat <<'EOF' >&2
Usage: package-linux-deb-rpm.sh \
  --payload <linux-unpacked-dir> \
  --src <upstream-src-dir> \
  --version <pkgver> \
  --release <pkgrel> \
  --out <output-dir>
EOF
  exit 2
}

PAYLOAD_DIR=""
SRC_DIR=""
PKGVER=""
PKGREL="1"
OUT_DIR=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --payload) PAYLOAD_DIR="$2"; shift 2 ;;
    --src)     SRC_DIR="$2"; shift 2 ;;
    --version) PKGVER="$2"; shift 2 ;;
    --release) PKGREL="$2"; shift 2 ;;
    --out)     OUT_DIR="$2"; shift 2 ;;
    *) usage ;;
  esac
done

[[ -n "${PAYLOAD_DIR}" && -n "${SRC_DIR}" && -n "${PKGVER}" && -n "${OUT_DIR}" ]] || usage
[[ -d "${PAYLOAD_DIR}" ]] || { echo "ERROR: payload dir not found: ${PAYLOAD_DIR}" >&2; exit 1; }
[[ -d "${SRC_DIR}" ]] || { echo "ERROR: src dir not found: ${SRC_DIR}" >&2; exit 1; }

PKGNAME="t3-code-plugin"
mkdir -p "${OUT_DIR}"
OUT_DIR="$(cd "${OUT_DIR}" && pwd)"
PAYLOAD_DIR="$(cd "${PAYLOAD_DIR}" && pwd)"
SRC_DIR="$(cd "${SRC_DIR}" && pwd)"

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "${WORK_DIR}"' EXIT

STAGE_ROOT="${WORK_DIR}/stage"
mkdir -p \
  "${STAGE_ROOT}/usr/lib/${PKGNAME}" \
  "${STAGE_ROOT}/usr/bin" \
  "${STAGE_ROOT}/usr/share/applications" \
  "${STAGE_ROOT}/usr/share/pixmaps" \
  "${STAGE_ROOT}/usr/share/licenses/${PKGNAME}"

cp -a "${PAYLOAD_DIR}/." "${STAGE_ROOT}/usr/lib/${PKGNAME}/"
chmod -R a+rX "${STAGE_ROOT}/usr/lib/${PKGNAME}"

cat > "${STAGE_ROOT}/usr/bin/${PKGNAME}" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

# Defense-in-depth telemetry suppression
export T3CODE_TELEMETRY_ENABLED=false
export DO_NOT_TRACK=1

if [[ -z "${CODEX_CLI_PATH-}" ]] && command -v codex >/dev/null 2>&1; then
  export CODEX_CLI_PATH="$(command -v codex)"
fi

extra_flags=()
if [[ -n "${WAYLAND_DISPLAY-}" || "${XDG_SESSION_TYPE-}" == "wayland" ]]; then
  extra_flags+=(--enable-features=UseOzonePlatform --ozone-platform=wayland --ozone-platform-hint=wayland)
else
  extra_flags+=(--ozone-platform-hint=auto)
fi

exec /usr/lib/t3-code-plugin/t3code "${extra_flags[@]}" "$@"
EOF
chmod 0755 "${STAGE_ROOT}/usr/bin/${PKGNAME}"

cat > "${STAGE_ROOT}/usr/share/applications/${PKGNAME}.desktop" <<'EOF'
[Desktop Entry]
Name=T3 Code (Plugin)
GenericName=Coding Agent IDE
Comment=Minimal desktop GUI for coding agents (de-telemetrized + plugin loader)
Exec=t3-code-plugin %U
Terminal=false
Type=Application
Icon=t3-code-plugin
StartupWMClass=com.t3tools.T3Code
StartupNotify=true
Categories=Development;IDE;
MimeType=x-scheme-handler/t3code;
EOF
chmod 0644 "${STAGE_ROOT}/usr/share/applications/${PKGNAME}.desktop"

ICON_SRC="${SRC_DIR}/assets/prod/black-universal-1024.png"
if [[ -f "${ICON_SRC}" ]]; then
  RESIZE_TOOL=""
  if command -v magick >/dev/null 2>&1; then
    RESIZE_TOOL="magick"
  elif command -v convert >/dev/null 2>&1; then
    RESIZE_TOOL="convert"
  fi
  for size in 16 22 24 32 48 64 128 256 512; do
    mkdir -p "${STAGE_ROOT}/usr/share/icons/hicolor/${size}x${size}/apps"
    if [[ -n "${RESIZE_TOOL}" ]]; then
      "${RESIZE_TOOL}" "${ICON_SRC}" -resize "${size}x${size}" \
        "${STAGE_ROOT}/usr/share/icons/hicolor/${size}x${size}/apps/${PKGNAME}.png"
    elif [[ "${size}" == "512" ]]; then
      cp "${ICON_SRC}" "${STAGE_ROOT}/usr/share/icons/hicolor/${size}x${size}/apps/${PKGNAME}.png"
    fi
  done
  if [[ -f "${STAGE_ROOT}/usr/share/icons/hicolor/512x512/apps/${PKGNAME}.png" ]]; then
    cp "${STAGE_ROOT}/usr/share/icons/hicolor/512x512/apps/${PKGNAME}.png" \
      "${STAGE_ROOT}/usr/share/pixmaps/${PKGNAME}.png"
  else
    cp "${ICON_SRC}" "${STAGE_ROOT}/usr/share/pixmaps/${PKGNAME}.png"
  fi
fi

if [[ -f "${SRC_DIR}/LICENSE" ]]; then
  cp "${SRC_DIR}/LICENSE" "${STAGE_ROOT}/usr/share/licenses/${PKGNAME}/LICENSE"
  chmod 0644 "${STAGE_ROOT}/usr/share/licenses/${PKGNAME}/LICENSE"
fi

# ---------------------------------------------------------------------------
# 1. Debian / Ubuntu .deb (amd64)
# ---------------------------------------------------------------------------
DEB_DIR="${WORK_DIR}/deb-root"
mkdir -p "${DEB_DIR}/DEBIAN"
cp -a "${STAGE_ROOT}/." "${DEB_DIR}/"
INSTALLED_KB="$(du -sk "${STAGE_ROOT}" | awk '{print $1}')"

cat > "${DEB_DIR}/DEBIAN/control" <<EOF
Package: ${PKGNAME}
Version: ${PKGVER}-${PKGREL}
Section: devel
Priority: optional
Architecture: amd64
Installed-Size: ${INSTALLED_KB}
Maintainer: Ke Zhang <zhangke23@m.fudan.edu.cn>
Homepage: https://github.com/wispchan/t3-code-plugin
Depends: libasound2t64 | libasound2, libatspi2.0-0t64 | libatspi2.0-0, libgbm1, libgtk-3-0t64 | libgtk-3-0, libnotify4, libnss3, libsecret-1-0, libuuid1, libxss1, libxtst6, xdg-utils
Description: T3 Code desktop application (de-telemetrized + plugin loader)
 Minimal desktop GUI for coding agents built from source with telemetry
 stripped and a minimal plugin loader host. Coexists side-by-side with
 official t3code and t3-code-no-telemetry packages.
EOF

cat > "${DEB_DIR}/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ -f /usr/lib/t3-code-plugin/chrome-sandbox ]; then
  chown root:root /usr/lib/t3-code-plugin/chrome-sandbox || true
  chmod 4755 /usr/lib/t3-code-plugin/chrome-sandbox || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
EOF
chmod 0755 "${DEB_DIR}/DEBIAN/postinst"

cat > "${DEB_DIR}/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
EOF
chmod 0755 "${DEB_DIR}/DEBIAN/postrm"

DEB_OUT="${OUT_DIR}/${PKGNAME}_${PKGVER}-${PKGREL}_amd64.deb"
dpkg-deb --root-owner-group -Zxz --build "${DEB_DIR}" "${DEB_OUT}"
dpkg-deb --info "${DEB_OUT}"

# ---------------------------------------------------------------------------
# 2. Fedora / openSUSE / RHEL .rpm (x86_64)
# ---------------------------------------------------------------------------
RPM_TOP="${WORK_DIR}/rpmbuild"
mkdir -p "${RPM_TOP}"/{BUILD,RPMS,SOURCES,SPECS,SRPMS}

cat > "${RPM_TOP}/SPECS/${PKGNAME}.spec" <<EOF
%global debug_package %{nil}
%global _build_id_links none
%global __os_install_post %{nil}

Name:           ${PKGNAME}
Version:        ${PKGVER}
Release:        ${PKGREL}
Summary:        T3 Code desktop application (de-telemetrized + plugin loader)
License:        MIT
URL:            https://github.com/wispchan/t3-code-plugin
BuildArch:      x86_64
AutoReqProv:    no
Requires:       libgtk-3.so.0()(64bit)
Requires:       libnss3.so()(64bit)
Requires:       libasound.so.2()(64bit)
Requires:       libsecret-1.so.0()(64bit)
Requires:       libgbm.so.1()(64bit)
Requires:       libXtst.so.6()(64bit)
Requires:       libXss.so.1()(64bit)
Requires:       xdg-utils

%description
Minimal desktop GUI for coding agents built from source with telemetry
stripped and a minimal plugin loader host. Coexists side-by-side with
official t3code and t3-code-no-telemetry packages.

%install
mkdir -p %{buildroot}
cp -a "${STAGE_ROOT}/." %{buildroot}/

%post
if [ -f /usr/lib/t3-code-plugin/chrome-sandbox ]; then
  chown root:root /usr/lib/t3-code-plugin/chrome-sandbox || true
  chmod 4755 /usr/lib/t3-code-plugin/chrome-sandbox || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi

%postun
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi

%files
%defattr(-,root,root,-)
/usr/bin/${PKGNAME}
/usr/lib/${PKGNAME}
/usr/share/applications/${PKGNAME}.desktop
/usr/share/icons/hicolor/*/apps/${PKGNAME}.png
/usr/share/pixmaps/${PKGNAME}.png
/usr/share/licenses/${PKGNAME}/LICENSE
EOF

rpmbuild -bb "${RPM_TOP}/SPECS/${PKGNAME}.spec" \
  --define "_topdir ${RPM_TOP}" \
  --define "_binary_payload w6T0.xzdio" \
  --target x86_64

RPM_BUILT="$(find "${RPM_TOP}/RPMS/x86_64" -maxdepth 1 -type f -name "${PKGNAME}-*.rpm" -print -quit)"
[[ -n "${RPM_BUILT}" && -f "${RPM_BUILT}" ]] || { echo "ERROR: built RPM not found" >&2; exit 1; }
RPM_OUT="${OUT_DIR}/${PKGNAME}-${PKGVER}-${PKGREL}.x86_64.rpm"
cp "${RPM_BUILT}" "${RPM_OUT}"
rpm -qp --info "${RPM_OUT}"
rpm -qp --requires "${RPM_OUT}"
ls -lh "${DEB_OUT}" "${RPM_OUT}"
