"""Core constants and package metadata for t3-code-plugin."""

DEFAULT_REPO_URL = "https://github.com/pingdotgg/t3code.git"
DEFAULT_NO_TELEMETRY_REPO_URL = "https://github.com/wispchan/t3-code-no-telemetry.git"
DEFAULT_REF = "v0.1.18"
DEFAULT_NODE_VERSION = "26.15.1"
PATCH_MARKER = "// @t3-no-telemetry-patched"
PLUGIN_PATCH_MARKER = "// @t3-plugin-loader-patched"
PLUGIN_PATCH_FILENAME = "0003-plugin-loader.patch"
DEFAULT_VERSION_SUFFIX = "+notelemetry.plugin"

__all__ = [
    "DEFAULT_REPO_URL",
    "DEFAULT_NO_TELEMETRY_REPO_URL",
    "DEFAULT_REF",
    "DEFAULT_NODE_VERSION",
    "PATCH_MARKER",
    "PLUGIN_PATCH_MARKER",
    "PLUGIN_PATCH_FILENAME",
    "DEFAULT_VERSION_SUFFIX",
]
