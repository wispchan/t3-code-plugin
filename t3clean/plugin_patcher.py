"""Deterministic, idempotent plugin-loader source patcher for T3 Code (v0.1.17).

Generates ``0003-plugin-loader.patch`` on top of upstream ``t3code`` (after
``0001-strip-telemetry.patch`` and ``0002-linux-build-compat.patch``).

Heavy host logic lives in 5 newly added files so upstream changes only touch
tiny, stable glue anchors:
  New files:
    - packages/client-runtime/src/state/pluginHooks.ts
    - apps/server/src/plugins/PluginLoader.ts
    - apps/web/src/plugins/pluginRuntime.ts
    - apps/web/src/components/settings/PluginsSettingsPanel.tsx
    - apps/web/src/routes/_chat.settings.plugins.tsx
  Patched anchors:
    - packages/client-runtime/package.json
    - packages/client-runtime/src/state/threadInbox.ts
    - packages/client-runtime/src/state/threadStatus.ts
    - apps/server/src/server.ts
    - apps/desktop/src/electron/ElectronProtocol.ts
    - apps/web/src/main.tsx
    - apps/web/src/components/settings/settingsSearch.ts
    - apps/web/src/components/settings/SettingsSidebarNav.tsx
    - apps/web/src/routes/_chat.settings.tsx
    - apps/web/src/routeTree.gen.ts
    - apps/web/src/components/Sidebar.tsx
    - apps/web/src/components/sidebar/SidebarThreadRow.tsx
    - apps/web/src/rightPanelStore.ts
    - apps/web/src/closedViewStore.ts
    - apps/web/src/components/chat/ChatRightPanel.tsx
    - apps/web/src/components/RightPanelTabs.tsx
    - apps/web/src/components/chat/RightPanelSurfaceContent.tsx
    - apps/web/src/components/chat/ThreadSubagentsPanel.tsx
    - apps/web/src/lib/copyThreadReference.ts
    - apps/web/src/components/ChatMarkdown.tsx
"""

from __future__ import annotations

from dataclasses import dataclass
import difflib
from pathlib import Path
from typing import Callable

from . import PLUGIN_PATCH_FILENAME, PLUGIN_PATCH_MARKER


class PatchAnchorNotFoundError(RuntimeError):
    """Raised when an expected upstream file or semantic anchor is missing."""


@dataclass(frozen=True)
class FilePatchResult:
    """Outcome summary for one file created or modified by the plugin patcher."""

    relative_path: str
    rule_id: str
    changed: bool
    already_patched: bool
    summary: str


# ---------------------------------------------------------------------------
# Newly added TypeScript / TSX host files
# ---------------------------------------------------------------------------

_PLUGIN_HOOKS_TS = r'''// @t3-plugin-loader-patched
import type { EnvironmentThreadShell } from "./models.ts";

export interface PluginThreadActivity {
  readonly working?: boolean | undefined;
  readonly onlyWorking?: boolean | undefined;
  readonly label?: string | undefined;
  readonly startedAt?: string | null | undefined;
  readonly runningCount?: number | undefined;
  readonly unseenCount?: number | undefined;
  readonly badgeLabel?: string | undefined;
}

export type PluginThreadActivityResolver = (
  thread: EnvironmentThreadShell,
) => PluginThreadActivity | null | undefined;

const activityResolvers = new Map<string, PluginThreadActivityResolver>();
const hookListeners = new Set<() => void>();
let hookVersion = 0;

function emitHookChange(): void {
  hookVersion += 1;
  for (const listener of [...hookListeners]) {
    try {
      listener();
    } catch {
      // Keep remaining subscribers running if one listener throws.
    }
  }
}

export function subscribePluginHooks(listener: () => void): () => void {
  hookListeners.add(listener);
  return () => {
    hookListeners.delete(listener);
  };
}

export function getPluginHooksVersion(): number {
  return hookVersion;
}

export function notifyPluginThreadActivityChanged(): void {
  emitHookChange();
}

export function registerPluginThreadActivityResolver(
  id: string,
  resolver: PluginThreadActivityResolver,
): () => void {
  activityResolvers.set(id, resolver);
  emitHookChange();
  return () => {
    if (activityResolvers.get(id) === resolver) {
      activityResolvers.delete(id);
      emitHookChange();
    }
  };
}

export function resolvePluginThreadActivity(
  thread: EnvironmentThreadShell | null | undefined,
): PluginThreadActivity | null {
  if (!thread || activityResolvers.size === 0) return null;
  let merged: PluginThreadActivity | null = null;
  for (const resolver of activityResolvers.values()) {
    let next: PluginThreadActivity | null | undefined;
    try {
      next = resolver(thread);
    } catch {
      continue;
    }
    if (!next) continue;
    if (merged === null) {
      merged = next;
    } else {
      const prev: PluginThreadActivity = merged;
      merged = {
        ...prev,
        ...next,
        working: Boolean(prev.working || next.working),
        onlyWorking: Boolean(prev.onlyWorking ?? next.onlyWorking),
        runningCount: (prev.runningCount ?? 0) + (next.runningCount ?? 0),
        unseenCount: (prev.unseenCount ?? 0) + (next.unseenCount ?? 0),
        startedAt: prev.startedAt ?? next.startedAt ?? null,
        label: next.label ?? prev.label,
        badgeLabel: next.badgeLabel ?? prev.badgeLabel,
      };
    }
  }
  return merged;
}
'''

_SERVER_PLUGIN_LOADER_TS = r'''// @t3-plugin-loader-patched
// oxlint-disable effecttsgo/node-builtin-import -- Plugin loader manages local disk plugin dirs and dynamic ESM imports.
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodeModule from "node:module";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeZlib from "node:zlib";

import {
  AuthOrchestrationReadScope,
  AuthSettingsWriteScope,
} from "@t3tools/contracts/auth";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { isProviderNativeSubagentThread } from "@t3tools/contracts/orchestrationV2";
import * as Digest from "effect/crypto/Digest";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as HttpRouter from "effect/http/HttpRouter";
import * as HttpServerRequest from "effect/http/HttpServerRequest";
import * as HttpServerRespondable from "effect/http/HttpServerRespondable";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import { authenticateMediaRequest } from "../auth/http.ts";
import * as ServerConfig from "../config.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import {
  antigravityManagedPath,
  antigravityProfileRoot,
} from "../provider/acp/AntigravityProfilePaths.ts";
import { resolveAntigravityInstanceDirectories } from "../provider/antigravityAuthSupport.ts";
import { requestUrl } from "../requestUrl.ts";

export const PLUGIN_API_VERSION = 1;
export const PLUGINS_ROUTE_PREFIX = "/api/plugins";
const PLUGIN_ID_RE = /^[a-z0-9][a-z0-9._-]{0,127}$/;
const NATIVE_ID_RE = /^[A-Za-z0-9-]{1,64}$/;
const ENTRY_PATH_RE = /^(?!\/)(?!.*(?:^|\/)\.\.(?:\/|$))[^\\\u0000?#:]+$/;
const MAX_BUNDLE_FILES = 100;
const MAX_BUNDLE_BYTES = 5 * 1024 * 1024;
const MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024;
const BUNDLE_SKIP_NAMES = new Set([
  ".git",
  "node_modules",
  ".cache",
  ".DS_Store",
  "__MACOSX",
  "tests",
  "__tests__",
]);
const BUNDLE_TEST_FILE_RE = /\.test\.(?:[cm]?js|tsx?|jsx)$/;

const MIME_BY_EXT: Readonly<Record<string, string>> = {
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".cjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".woff2": "font/woff2",
  ".html": "text/html; charset=utf-8",
  ".txt": "text/plain; charset=utf-8",
};

const NO_STORE_HEADERS = {
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
} as const;

export interface PluginConfigField {
  readonly key: string;
  readonly type: "boolean" | "string" | "number";
  readonly label?: string;
  readonly description?: string;
  readonly default?: boolean | string | number;
}

export interface PluginManifest {
  readonly id: string;
  readonly apiVersion: 1;
  readonly name: string;
  readonly version: string;
  readonly description?: string;
  readonly iconUrl?: string;
  readonly sourceUrl?: string;
  readonly entries?: {
    readonly web?: string;
    readonly server?: string;
    readonly mobile?: string;
    readonly desktop?: string;
  };
  readonly permissions?: readonly string[];
  readonly configSchema?: readonly PluginConfigField[];
}

interface PersistedPluginEntry {
  enabled?: boolean;
  config?: Record<string, unknown>;
}

interface PersistedPluginState {
  plugins: Record<string, PersistedPluginEntry>;
}

interface PluginHttpRequestContext {
  readonly request: HttpServerRequest.HttpServerRequest;
  readonly method: string;
  readonly url: URL;
  readonly pathname: string;
  readonly subPath: string;
  readonly query: Record<string, string>;
  readonly headers: Record<string, string | undefined>;
  readonly wsTicket: string | null;
  readonly readBody: () => Promise<Uint8Array>;
  readonly readJson: () => Promise<unknown>;
}

type PluginHttpHandler = (ctx: PluginHttpRequestContext) => unknown;
type PluginCommandHandler = {
  readonly run: (input: unknown) => unknown;
};

interface PluginRecord {
  readonly dirName: string;
  readonly pluginDir: string;
  readonly realDir: string;
  readonly manifest: PluginManifest;
  readonly installKind: "symlink" | "directory";
  readonly symlinkTarget: string | null;
}

interface ActiveGeneration {
  readonly pluginId: string;
  readonly dirName: string;
  readonly pluginDir: string;
  readonly realDir: string;
  readonly manifest: PluginManifest;
  readonly installKind: "symlink" | "directory";
  readonly symlinkTarget: string | null;
  readonly contentHash: string;
  readonly revision: number;
  readonly enabled: boolean;
  status: "active" | "disabled" | "error";
  error?: string;
  config: Record<string, unknown>;
  readonly commands: Map<string, PluginCommandHandler>;
  readonly httpExact: Map<string, PluginHttpHandler>;
  readonly httpPrefixes: Array<{
    readonly method: string;
    readonly prefix: string;
    readonly handler: PluginHttpHandler;
  }>;
  readonly disposers: Array<() => void | Promise<void>>;
  inFlight: number;
  retired: boolean;
  disposed: boolean;
}

interface ThreadContextPayload {
  readonly threadId: string;
  readonly coordinatorThreadId: string;
  readonly isSubagent: boolean;
  readonly thread: {
    readonly id: string;
    readonly title: string | null;
    readonly providerInstanceId: string | null;
    readonly lineage: unknown;
  };
  readonly subagents: readonly {
    readonly title: string | null;
    readonly childThreadId: string | null;
    readonly driver: string;
    readonly origin: string;
  }[];
  readonly antigravity: {
    readonly rootSessionId: string;
    readonly profileRoot: string;
    readonly appDataDir: string;
    readonly sidecarEntryPath: string | null;
  } | null;
}

function errorMessage(cause: unknown): string {
  if (cause instanceof Error) {
    return cause.stack ? `${cause.message}\n${cause.stack}` : cause.message;
  }
  return String(cause);
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isSafeRelativeEntry(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0 && ENTRY_PATH_RE.test(value.trim());
}

function validateManifest(raw: unknown): PluginManifest {
  if (!isPlainRecord(raw)) {
    throw new Error("plugin.json must be a JSON object.");
  }
  const id = typeof raw.id === "string" ? raw.id.trim() : "";
  if (!PLUGIN_ID_RE.test(id)) {
    throw new Error(`Invalid plugin id: ${JSON.stringify(raw.id)}`);
  }
  if (raw.apiVersion !== 1) {
    throw new Error(`Unsupported plugin apiVersion: ${JSON.stringify(raw.apiVersion)} (expected 1)`);
  }
  const name = typeof raw.name === "string" ? raw.name.trim() : "";
  const version = typeof raw.version === "string" ? raw.version.trim() : "";
  if (!name || !version) {
    throw new Error("plugin.json requires non-empty name and version fields.");
  }
  let entries: PluginManifest["entries"] | undefined;
  if (raw.entries !== undefined) {
    if (!isPlainRecord(raw.entries)) throw new Error("plugin.json entries must be an object.");
    const parsedEntries: Record<string, string> = {};
    for (const key of ["web", "server", "mobile", "desktop"] as const) {
      const value = raw.entries[key];
      if (value === undefined) continue;
      if (!isSafeRelativeEntry(value)) {
        throw new Error(`Invalid plugin entry path for ${key}: ${JSON.stringify(value)}`);
      }
      parsedEntries[key] = value.trim();
    }
    entries = parsedEntries;
  }
  const permissions = Array.isArray(raw.permissions)
    ? raw.permissions.filter((item): item is string => typeof item === "string" && item.trim().length > 0)
    : undefined;
  const configSchema: PluginConfigField[] = [];
  if (Array.isArray(raw.configSchema)) {
    for (const field of raw.configSchema) {
      if (!isPlainRecord(field)) continue;
      const key = typeof field.key === "string" ? field.key.trim() : "";
      const type = field.type;
      if (!key || (type !== "boolean" && type !== "string" && type !== "number")) continue;
      configSchema.push({
        key,
        type,
        ...(typeof field.label === "string" ? { label: field.label } : {}),
        ...(typeof field.description === "string" ? { description: field.description } : {}),
        ...(field.default !== undefined &&
        (typeof field.default === "boolean" ||
          typeof field.default === "string" ||
          typeof field.default === "number")
          ? { default: field.default }
          : {}),
      });
    }
  }
  return {
    id,
    apiVersion: 1,
    name,
    version,
    ...(typeof raw.description === "string" ? { description: raw.description } : {}),
    ...(typeof raw.iconUrl === "string" ? { iconUrl: raw.iconUrl } : {}),
    ...(typeof raw.sourceUrl === "string" ? { sourceUrl: raw.sourceUrl } : {}),
    ...(entries ? { entries } : {}),
    ...(permissions ? { permissions } : {}),
    ...(configSchema.length > 0 ? { configSchema } : {}),
  };
}

function mergeConfigWithDefaults(
  manifest: PluginManifest,
  stored: Record<string, unknown> | undefined,
): Record<string, unknown> {
  const merged: Record<string, unknown> = {};
  for (const field of manifest.configSchema ?? []) {
    if (field.default !== undefined) merged[field.key] = field.default;
  }
  if (stored) {
    for (const [k, v] of Object.entries(stored)) merged[k] = v;
  }
  return merged;
}

function isWithinRoot(root: string, candidate: string): boolean {
  const rel = NodePath.relative(root, candidate);
  return rel === "" || (!rel.startsWith("..") && !NodePath.isAbsolute(rel));
}

async function resolveContainedFile(realRoot: string, relativePath: string): Promise<string | null> {
  if (!isSafeRelativeEntry(relativePath)) return null;
  const candidate = NodePath.resolve(realRoot, relativePath);
  if (!isWithinRoot(realRoot, candidate)) return null;
  const realCandidate = await NodeFSP.realpath(candidate).catch(() => null);
  if (!realCandidate || !isWithinRoot(realRoot, realCandidate)) return null;
  const stat = await NodeFSP.stat(realCandidate).catch(() => null);
  if (!stat || !stat.isFile()) return null;
  return realCandidate;
}

async function copyDirectoryRecursive(src: string, dest: string): Promise<void> {
  await NodeFSP.mkdir(dest, { recursive: true });
  const entries = await NodeFSP.readdir(src, { withFileTypes: true });
  for (const entry of entries) {
    if (entry.name === ".git" || entry.name === "node_modules") continue;
    const from = NodePath.join(src, entry.name);
    const to = NodePath.join(dest, entry.name);
    if (entry.isDirectory()) {
      await copyDirectoryRecursive(from, to);
    } else if (entry.isFile()) {
      await NodeFSP.copyFile(from, to);
    }
  }
}

function normalizeRelativePosix(rawPath: string): string {
  const cleaned = rawPath.trim().replaceAll("\\", "/").replace(/^(?:\.\/)+/, "").replace(/\/{2,}/g, "/");
  return cleaned.replace(/^\/+/, "");
}

function appendQueryToSpecifier(specifier: string, querySuffix: string): string {
  if (!querySuffix || (!specifier.startsWith("./") && !specifier.startsWith("../"))) {
    return specifier;
  }
  const hashIndex = specifier.indexOf("#");
  const base = hashIndex >= 0 ? specifier.slice(0, hashIndex) : specifier;
  const fragment = hashIndex >= 0 ? specifier.slice(hashIndex) : "";
  const sep = base.includes("?") ? "&" : "?";
  return `${base}${sep}${querySuffix}${fragment}`;
}

/**
 * Propagates `rev`/`t`/`wsTicket` query parameters onto relative ESM import/export specifiers
 * so nested relative web modules work cleanly under both wsTicket auth (Electron) and hot reload.
 */
function rewriteRelativeEsmSpecifiers(code: string, querySuffix: string): string {
  if (!querySuffix) return code;
  let out = "";
  let i = 0;
  const len = code.length;
  let lastWord = "";
  let prevCharWasDot = false;
  let afterImportParen = false;

  const isIdentStart = (ch: string) => /[A-Za-z_$]/.test(ch);
  const isIdentPart = (ch: string) => /[A-Za-z0-9_$]/.test(ch);

  while (i < len) {
    const ch = code[i]!;
    const next = i + 1 < len ? code[i + 1]! : "";

    // Line comment
    if (ch === "/" && next === "/") {
      const start = i;
      i += 2;
      while (i < len && code[i] !== "\n") i += 1;
      out += code.slice(start, i);
      continue;
    }

    // Block comment
    if (ch === "/" && next === "*") {
      const start = i;
      i += 2;
      while (i + 1 < len && !(code[i] === "*" && code[i + 1] === "/")) i += 1;
      i = Math.min(len, i + 2);
      out += code.slice(start, i);
      continue;
    }

    // Whitespace preserves preceding keyword state
    if (/\s/.test(ch)) {
      out += ch;
      i += 1;
      continue;
    }

    // Template literal (emit verbatim without rewriting inside)
    if (ch === "`") {
      const start = i;
      i += 1;
      while (i < len) {
        if (code[i] === "\\") {
          i += 2;
          continue;
        }
        if (code[i] === "`") {
          i += 1;
          break;
        }
        i += 1;
      }
      out += code.slice(start, i);
      lastWord = "";
      prevCharWasDot = false;
      afterImportParen = false;
      continue;
    }

    // Quoted string literal
    if (ch === "'" || ch === '"') {
      const quote = ch;
      const start = i;
      i += 1;
      let hasNewline = false;
      while (i < len) {
        if (code[i] === "\\") {
          i += 2;
          continue;
        }
        if (code[i] === "\n" || code[i] === "\r") {
          hasNewline = true;
        }
        if (code[i] === quote) {
          i += 1;
          break;
        }
        i += 1;
      }
      const rawLiteral = code.slice(start, i);
      const isModuleContext =
        !prevCharWasDot &&
        (lastWord === "from" || lastWord === "import" || afterImportParen);
      if (isModuleContext && !hasNewline && rawLiteral.length >= 4 && rawLiteral.endsWith(quote)) {
        const inner = rawLiteral.slice(1, -1);
        const rewritten = appendQueryToSpecifier(inner, querySuffix);
        out += `${quote}${rewritten}${quote}`;
      } else {
        out += rawLiteral;
      }
      lastWord = "";
      prevCharWasDot = false;
      afterImportParen = false;
      continue;
    }

    // Identifier
    if (isIdentStart(ch)) {
      const start = i;
      i += 1;
      while (i < len && isIdentPart(code[i]!)) i += 1;
      const word = code.slice(start, i);
      out += word;
      lastWord = prevCharWasDot ? "" : word;
      prevCharWasDot = false;
      afterImportParen = false;
      continue;
    }

    // Open paren immediately after `import` -> dynamic `import("./...")`
    if (ch === "(") {
      out += ch;
      i += 1;
      afterImportParen = lastWord === "import" && !prevCharWasDot;
      lastWord = "";
      prevCharWasDot = false;
      continue;
    }

    if (ch === ".") {
      out += ch;
      i += 1;
      prevCharWasDot = true;
      lastWord = "";
      afterImportParen = false;
      continue;
    }

    out += ch;
    i += 1;
    lastWord = "";
    prevCharWasDot = false;
    afterImportParen = false;
  }

  return out;
}

interface CollectedBundleFile {
  readonly path: string;
  readonly bytes: Buffer;
}

interface CollectedPluginBundle {
  readonly files: readonly CollectedBundleFile[];
  readonly totalBytes: number;
  readonly contentHash: string;
}

async function collectPluginBundleFiles(realRoot: string): Promise<CollectedPluginBundle> {
  const files: CollectedBundleFile[] = [];
  let totalBytes = 0;

  async function walk(currentDir: string, relPrefix: string): Promise<void> {
    const entries = await NodeFSP.readdir(currentDir, { withFileTypes: true });
    entries.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    for (const entry of entries) {
      if (BUNDLE_SKIP_NAMES.has(entry.name)) continue;
      if (entry.name.startsWith(".") && entry.name !== ".well-known") continue;
      if (BUNDLE_TEST_FILE_RE.test(entry.name)) continue;

      const absPath = NodePath.join(currentDir, entry.name);
      const relPath = relPrefix ? `${relPrefix}/${entry.name}` : entry.name;
      const realEntry = await NodeFSP.realpath(absPath).catch(() => null);
      if (!realEntry || !isWithinRoot(realRoot, realEntry)) continue;
      const stat = await NodeFSP.stat(realEntry).catch(() => null);
      if (!stat) continue;

      if (stat.isDirectory()) {
        await walk(realEntry, relPath);
      } else if (stat.isFile()) {
        if (files.length >= MAX_BUNDLE_FILES) {
          throw new Error(`Plugin bundle exceeds limit of ${MAX_BUNDLE_FILES} files.`);
        }
        totalBytes += stat.size;
        if (totalBytes > MAX_BUNDLE_BYTES) {
          throw new Error(
            `Plugin bundle exceeds maximum size of ${Math.round(MAX_BUNDLE_BYTES / (1024 * 1024))} MiB.`,
          );
        }
        const bytes = await NodeFSP.readFile(realEntry);
        files.push({ path: relPath, bytes });
      }
    }
  }

  await walk(realRoot, "");
  const hash = NodeCrypto.createHash("sha256");
  for (const file of files) {
    hash.update(file.path, "utf8");
    hash.update("\0", "utf8");
    hash.update(file.bytes);
    hash.update("\0", "utf8");
  }
  return {
    files,
    totalBytes,
    contentHash: hash.digest("hex").slice(0, 12),
  };
}

async function computePluginContentHash(realRoot: string): Promise<string> {
  try {
    const bundle = await collectPluginBundleFiles(realRoot);
    return bundle.contentHash;
  } catch {
    return "oversized";
  }
}

function shouldSkipArchivePath(rawPath: string): boolean {
  const parts = rawPath.split("/").filter(Boolean);
  if (parts.length === 0) return true;
  for (const part of parts) {
    if (BUNDLE_SKIP_NAMES.has(part)) return true;
    if (part.startsWith(".") && part !== ".well-known") return true;
  }
  const fileName = parts[parts.length - 1]!;
  return BUNDLE_TEST_FILE_RE.test(fileName);
}

function assertSafeArchiveEntryPath(rawPath: string): string {
  const cleaned = rawPath.replaceAll("\\", "/").replace(/^(?:\.\/)+/, "").replace(/\/+$/, "");
  if (!cleaned || cleaned.startsWith("/") || cleaned.split("/").includes("..")) {
    throw new Error(`Unsafe archive path: ${JSON.stringify(rawPath)}`);
  }
  if (!ENTRY_PATH_RE.test(cleaned)) {
    throw new Error(`Invalid archive path: ${JSON.stringify(rawPath)}`);
  }
  return cleaned;
}

/** Pure Node ZIP extractor (STORE + DEFLATE via node:zlib) with zip-slip and size limits. */
function extractZipBuffer(buf: Buffer): CollectedBundleFile[] {
  let eocdOffset = -1;
  const minOffset = Math.max(0, buf.length - 65557);
  for (let i = buf.length - 22; i >= minOffset; i -= 1) {
    if (buf.readUInt32LE(i) === 0x06054b50) {
      eocdOffset = i;
      break;
    }
  }
  if (eocdOffset < 0) {
    throw new Error("Invalid ZIP archive (missing central directory).");
  }
  const entryCount = buf.readUInt16LE(eocdOffset + 10);
  const cdOffset = buf.readUInt32LE(eocdOffset + 16);
  let pos = cdOffset;
  const files: CollectedBundleFile[] = [];
  let totalBytes = 0;

  for (let idx = 0; idx < entryCount; idx += 1) {
    if (pos + 46 > buf.length || buf.readUInt32LE(pos) !== 0x02014b50) {
      throw new Error("Corrupted ZIP central directory header.");
    }
    const compression = buf.readUInt16LE(pos + 10);
    const compressedSize = buf.readUInt32LE(pos + 20);
    const uncompressedSize = buf.readUInt32LE(pos + 24);
    const nameLen = buf.readUInt16LE(pos + 28);
    const extraLen = buf.readUInt16LE(pos + 30);
    const commentLen = buf.readUInt16LE(pos + 32);
    const localHeaderOffset = buf.readUInt32LE(pos + 42);
    const rawName = buf.subarray(pos + 46, pos + 46 + nameLen).toString("utf8");
    pos += 46 + nameLen + extraLen + commentLen;

    if (rawName.endsWith("/")) continue;
    const relPath = assertSafeArchiveEntryPath(rawName);
    if (shouldSkipArchivePath(relPath)) continue;

    if (files.length >= MAX_BUNDLE_FILES) {
      throw new Error(`Archive exceeds maximum of ${MAX_BUNDLE_FILES} files.`);
    }
    if (uncompressedSize > MAX_BUNDLE_BYTES || totalBytes + uncompressedSize > MAX_BUNDLE_BYTES) {
      throw new Error(`Archive exceeds maximum uncompressed size of ${Math.round(MAX_BUNDLE_BYTES / (1024 * 1024))} MiB.`);
    }
    if (localHeaderOffset + 30 > buf.length || buf.readUInt32LE(localHeaderOffset) !== 0x04034b50) {
      throw new Error(`Corrupted ZIP local header for ${relPath}`);
    }
    const localNameLen = buf.readUInt16LE(localHeaderOffset + 26);
    const localExtraLen = buf.readUInt16LE(localHeaderOffset + 28);
    const dataStart = localHeaderOffset + 30 + localNameLen + localExtraLen;
    const compressedSlice = buf.subarray(dataStart, dataStart + compressedSize);

    let data: Buffer;
    if (compression === 0) {
      data = Buffer.from(compressedSlice);
    } else if (compression === 8) {
      data = NodeZlib.inflateRawSync(compressedSlice, { maxOutputLength: MAX_BUNDLE_BYTES });
    } else {
      throw new Error(`Unsupported ZIP compression method ${compression} for ${relPath}`);
    }
    totalBytes += data.length;
    if (totalBytes > MAX_BUNDLE_BYTES) {
      throw new Error(`Archive exceeds maximum uncompressed size of ${Math.round(MAX_BUNDLE_BYTES / (1024 * 1024))} MiB.`);
    }
    files.push({ path: relPath, bytes: data });
  }
  return files;
}

/** Pure Node TAR / TAR.GZ extractor supporting ustar, PAX long paths, and GNU LongLink. */
function extractTarBuffer(rawBuf: Buffer): CollectedBundleFile[] {
  const isGzip = rawBuf.length >= 2 && rawBuf[0] === 0x1f && rawBuf[1] === 0x8b;
  const tarBuf = isGzip
    ? NodeZlib.gunzipSync(rawBuf, { maxOutputLength: 24 * 1024 * 1024 })
    : rawBuf;
  const files: CollectedBundleFile[] = [];
  let totalBytes = 0;
  let offset = 0;
  let nextLongPath: string | null = null;

  const readStr = (start: number, len: number) => {
    const slice = tarBuf.subarray(start, start + len);
    const zero = slice.indexOf(0);
    return (zero >= 0 ? slice.subarray(0, zero) : slice).toString("utf8");
  };

  while (offset + 512 <= tarBuf.length) {
    const header = tarBuf.subarray(offset, offset + 512);
    let allZero = true;
    for (let i = 0; i < 512; i += 1) {
      if (header[i] !== 0) {
        allZero = false;
        break;
      }
    }
    if (allZero) break;

    const name = readStr(offset, 100);
    const sizeText = readStr(offset + 124, 12).trim();
    const size = sizeText ? Number.parseInt(sizeText, 8) : 0;
    const typeFlag = String.fromCharCode(tarBuf[offset + 156] ?? 0);
    const prefix = readStr(offset + 345, 155);
    if (!Number.isFinite(size) || size < 0) {
      throw new Error("Invalid TAR entry size.");
    }
    const dataStart = offset + 512;
    const dataEnd = dataStart + size;
    if (dataEnd > tarBuf.length) {
      throw new Error("Truncated TAR archive.");
    }
    const dataSlice = tarBuf.subarray(dataStart, dataEnd);
    offset = dataStart + Math.ceil(size / 512) * 512;

    // PAX extended header (`x`) -> parse `path=...`
    if (typeFlag === "x") {
      const text = dataSlice.toString("utf8");
      let p = 0;
      while (p < text.length) {
        const sp = text.indexOf(" ", p);
        if (sp < 0) break;
        const recLen = Number.parseInt(text.slice(p, sp), 10);
        if (!Number.isFinite(recLen) || recLen <= 0) break;
        const record = text.slice(sp + 1, p + recLen).replace(/\n$/, "");
        if (record.startsWith("path=")) {
          nextLongPath = record.slice("path=".length);
        }
        p += recLen;
      }
      continue;
    }
    // GNU LongName (`L`)
    if (typeFlag === "L") {
      nextLongPath = dataSlice.toString("utf8").replace(/\0+$/, "");
      continue;
    }
    if (typeFlag === "g") {
      continue;
    }

    const combinedName = nextLongPath ?? (prefix ? `${prefix}/${name}` : name);
    nextLongPath = null;

    // Only keep regular files (`0` or `\0`)
    if (typeFlag !== "0" && typeFlag !== "\0") continue;
    const relPath = assertSafeArchiveEntryPath(combinedName);
    if (shouldSkipArchivePath(relPath)) continue;

    if (files.length >= MAX_BUNDLE_FILES) {
      throw new Error(`Archive exceeds maximum of ${MAX_BUNDLE_FILES} files.`);
    }
    totalBytes += size;
    if (totalBytes > MAX_BUNDLE_BYTES) {
      throw new Error(`Archive exceeds maximum uncompressed size of ${Math.round(MAX_BUNDLE_BYTES / (1024 * 1024))} MiB.`);
    }
    files.push({ path: relPath, bytes: Buffer.from(dataSlice) });
  }
  return files;
}

function extractArchiveBuffer(buf: Buffer): CollectedBundleFile[] {
  if (buf.length >= 4 && buf[0] === 0x50 && buf[1] === 0x4b && buf[2] === 0x03 && buf[3] === 0x04) {
    return extractZipBuffer(buf);
  }
  return extractTarBuffer(buf);
}

async function fetchBufferWithLimit(
  targetUrl: string,
  headers: Record<string, string>,
): Promise<{ readonly bytes: Buffer; readonly finalUrl: string }> {
  const res = await fetch(targetUrl, {
    headers: { "user-agent": "t3-code-plugin-host/1", ...headers },
    redirect: "follow",
  });
  if (!res.ok) {
    throw new Error(`Download failed (${res.status}) for ${targetUrl}`);
  }
  const chunks: Buffer[] = [];
  let total = 0;
  const reader = res.body?.getReader();
  if (!reader) {
    const arr = Buffer.from(await res.arrayBuffer());
    if (arr.length > MAX_DOWNLOAD_BYTES) {
      throw new Error(`Downloaded archive exceeds ${Math.round(MAX_DOWNLOAD_BYTES / (1024 * 1024))} MiB limit.`);
    }
    return { bytes: arr, finalUrl: res.url || targetUrl };
  }
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    if (value) {
      total += value.byteLength;
      if (total > MAX_DOWNLOAD_BYTES) {
        await reader.cancel().catch(() => undefined);
        throw new Error(`Downloaded archive exceeds ${Math.round(MAX_DOWNLOAD_BYTES / (1024 * 1024))} MiB limit.`);
      }
      chunks.push(Buffer.from(value));
    }
  }
  return { bytes: Buffer.concat(chunks, total), finalUrl: res.url || targetUrl };
}

function isAllowedInstallUrl(parsed: URL): boolean {
  if (parsed.protocol === "https:") return true;
  if (
    parsed.protocol === "http:" &&
    (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost" || parsed.hostname === "::1")
  ) {
    return true;
  }
  return false;
}

async function resolveGitHubReleaseArchive(
  owner: string,
  repo: string,
  tag: string | null,
  hasSubdir: boolean,
  ghHeaders: Record<string, string>,
): Promise<string> {
  if (!hasSubdir) {
    const apiUrl = tag
      ? `https://api.github.com/repos/${owner}/${repo}/releases/tags/${encodeURIComponent(tag)}`
      : `https://api.github.com/repos/${owner}/${repo}/releases/latest`;
    const res = await fetch(apiUrl, {
      headers: {
        accept: "application/vnd.github+json",
        "user-agent": "t3-code-plugin-host/1",
        ...ghHeaders,
      },
    }).catch(() => null);
    if (res?.ok) {
      const rel = (await res.json().catch(() => null)) as {
        assets?: Array<{ name?: string; browser_download_url?: string }>;
        tarball_url?: string;
      } | null;
      const archiveAsset = rel?.assets?.find(
        (asset) =>
          typeof asset.name === "string" &&
          typeof asset.browser_download_url === "string" &&
          /\.(?:zip|tar\.gz|tgz)$/i.test(asset.name),
      );
      if (archiveAsset?.browser_download_url) {
        return archiveAsset.browser_download_url;
      }
      if (typeof rel?.tarball_url === "string" && rel.tarball_url) {
        return rel.tarball_url;
      }
    }
  }
  return tag
    ? `https://api.github.com/repos/${owner}/${repo}/tarball/${encodeURIComponent(tag)}`
    : `https://api.github.com/repos/${owner}/${repo}/tarball`;
}

async function resolveInstallUrlTarget(
  rawInput: string,
  explicitSubdir: string,
): Promise<{ readonly downloadUrl: string; readonly subdir: string; readonly headers: Record<string, string> }> {
  const trimmed = rawInput.trim();
  const subdirOverride = normalizeRelativePosix(explicitSubdir);
  const ghToken = (process.env.GITHUB_TOKEN || process.env.GH_TOKEN || "").trim();
  const ghHeaders: Record<string, string> = ghToken ? { authorization: `Bearer ${ghToken}` } : {};

  // Shorthand: `owner/repo` or `owner/repo@ref`
  const shortMatch = /^([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+?)(?:@([A-Za-z0-9_./-]+))?$/.exec(trimmed);
  if (shortMatch) {
    const owner = shortMatch[1]!;
    const repo = shortMatch[2]!.replace(/\.git$/i, "");
    const ref = shortMatch[3] ?? null;
    const downloadUrl = await resolveGitHubReleaseArchive(
      owner,
      repo,
      ref,
      Boolean(subdirOverride),
      ghHeaders,
    );
    return { downloadUrl, subdir: subdirOverride, headers: ghHeaders };
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error("请输入合法的 HTTPS URL、Release zip/tar.gz 链接或 owner/repo。");
  }
  if (!isAllowedInstallUrl(parsed)) {
    throw new Error("仅支持 https://（或本机 http://127.0.0.1）下载链接。");
  }

  const host = parsed.hostname.toLowerCase();
  if (host === "github.com" || host === "www.github.com") {
    const parts = parsed.pathname.split("/").filter(Boolean);
    if (parts.length >= 2) {
      const owner = parts[0]!;
      const repo = parts[1]!.replace(/\.git$/i, "");

      // Direct release asset / archive URL -> download directly
      if (
        (parts[2] === "releases" && parts[3] === "download") ||
        parts[2] === "archive"
      ) {
        return { downloadUrl: parsed.toString(), subdir: subdirOverride, headers: ghHeaders };
      }
      // `https://github.com/owner/repo/releases/tag/<tag>`
      if (parts[2] === "releases" && parts[3] === "tag" && parts[4]) {
        const tag = decodeURIComponent(parts.slice(4).join("/"));
        const downloadUrl = await resolveGitHubReleaseArchive(
          owner,
          repo,
          tag,
          Boolean(subdirOverride),
          ghHeaders,
        );
        return { downloadUrl, subdir: subdirOverride, headers: ghHeaders };
      }
      // `https://github.com/owner/repo/tree/<ref>/<subdir...>`
      if (parts[2] === "tree" && parts[3]) {
        const ref = decodeURIComponent(parts[3]!);
        const treeSubdir = normalizeRelativePosix(parts.slice(4).map(decodeURIComponent).join("/"));
        const downloadUrl = `https://api.github.com/repos/${owner}/${repo}/tarball/${encodeURIComponent(ref)}`;
        return {
          downloadUrl,
          subdir: subdirOverride || treeSubdir,
          headers: ghHeaders,
        };
      }
      // `https://github.com/owner/repo`
      if (parts.length === 2 || (parts[2] === "releases" && parts.length === 3)) {
        const downloadUrl = await resolveGitHubReleaseArchive(
          owner,
          repo,
          null,
          Boolean(subdirOverride),
          ghHeaders,
        );
        return { downloadUrl, subdir: subdirOverride, headers: ghHeaders };
      }
    }
  }

  return {
    downloadUrl: parsed.toString(),
    subdir: subdirOverride,
    headers: host.endsWith("github.com") || host.endsWith("githubusercontent.com") ? ghHeaders : {},
  };
}

function selectPluginFilesFromArchive(
  rawFiles: readonly CollectedBundleFile[],
  requestedSubdir: string,
):
  | { readonly ok: true; readonly files: readonly CollectedBundleFile[] }
  | { readonly ok: false; readonly error: string; readonly candidates?: readonly string[] } {
  if (rawFiles.length === 0) {
    return { ok: false, error: "压缩包内没有可用文件。" };
  }

  // Strip a single common top-level wrapper folder (standard GitHub archive layout)
  let files = rawFiles;
  const firstSegments = new Set(files.map((f) => f.path.split("/")[0]!));
  if (firstSegments.size === 1 && files.every((f) => f.path.includes("/"))) {
    const prefix = `${[...firstSegments][0]!}/`;
    files = files.map((f) => ({ path: f.path.slice(prefix.length), bytes: f.bytes }));
  }

  const normalizedSubdir = normalizeRelativePosix(requestedSubdir).replace(/\/+$/, "");
  if (normalizedSubdir) {
    const prefix = `${normalizedSubdir}/`;
    const scoped = files
      .filter((f) => f.path.startsWith(prefix))
      .map((f) => ({ path: f.path.slice(prefix.length), bytes: f.bytes }));
    if (!scoped.some((f) => f.path === "plugin.json")) {
      return { ok: false, error: `在子目录 "${normalizedSubdir}" 中未找到 plugin.json。` };
    }
    return { ok: true, files: scoped };
  }

  if (files.some((f) => f.path === "plugin.json")) {
    return { ok: true, files };
  }

  const manifestDirs = files
    .filter((f) => f.path.endsWith("/plugin.json"))
    .map((f) => f.path.slice(0, -"/plugin.json".length))
    .sort((a, b) => a.localeCompare(b));

  if (manifestDirs.length === 1) {
    const onlyDir = manifestDirs[0]!;
    const prefix = `${onlyDir}/`;
    return {
      ok: true,
      files: files
        .filter((f) => f.path.startsWith(prefix))
        .map((f) => ({ path: f.path.slice(prefix.length), bytes: f.bytes })),
    };
  }

  if (manifestDirs.length > 1) {
    return {
      ok: false,
      error: "该仓库包含多个插件，请选择要安装的子目录。",
      candidates: manifestDirs,
    };
  }

  return { ok: false, error: "压缩包中未找到有效的 plugin.json。" };
}

async function disposeGeneration(gen: ActiveGeneration): Promise<void> {
  if (gen.disposed) return;
  gen.disposed = true;
  for (const dispose of [...gen.disposers].reverse()) {
    try {
      await dispose();
    } catch {
      // Keep running remaining disposers.
    }
  }
}

function matchHttpHandler(
  gen: ActiveGeneration,
  method: string,
  subPath: string,
): PluginHttpHandler | null {
  const normalizedMethod = method.toUpperCase();
  const exact =
    gen.httpExact.get(`${normalizedMethod} ${subPath}`) ??
    gen.httpExact.get(`ALL ${subPath}`);
  if (exact) return exact;

  let best: { prefixLen: number; handler: PluginHttpHandler } | null = null;
  for (const entry of gen.httpPrefixes) {
    if (entry.method !== normalizedMethod && entry.method !== "ALL") continue;
    const matches =
      entry.prefix === "/" ||
      subPath === entry.prefix ||
      subPath.startsWith(entry.prefix.endsWith("/") ? entry.prefix : `${entry.prefix}/`);
    if (matches && (best === null || entry.prefix.length > best.prefixLen)) {
      best = { prefixLen: entry.prefix.length, handler: entry.handler };
    }
  }
  return best?.handler ?? null;
}

async function toHttpServerResponse(result: unknown): Promise<HttpServerResponse.HttpServerResponse> {
  if (HttpServerResponse.isHttpServerResponse(result)) {
    return result;
  }
  if (result instanceof Response) {
    const headers: Record<string, string> = {};
    result.headers.forEach((value, key) => {
      headers[key] = value;
    });
    const bytes = new Uint8Array(await result.arrayBuffer());
    return HttpServerResponse.uint8Array(bytes, {
      status: result.status,
      headers,
    });
  }
  if (isPlainRecord(result) && ("status" in result || "body" in result)) {
    const status = typeof result.status === "number" ? result.status : 200;
    const headers: Record<string, string> = {};
    if (isPlainRecord(result.headers)) {
      for (const [k, v] of Object.entries(result.headers)) {
        if (typeof v === "string") headers[k] = v;
      }
    }
    const contentType =
      typeof result.contentType === "string"
        ? result.contentType
        : headers["content-type"] ?? headers["Content-Type"];
    const body = result.body;
    if (body === undefined || body === null) {
      return HttpServerResponse.empty({ status, headers });
    }
    if (body instanceof Uint8Array) {
      return HttpServerResponse.uint8Array(body, {
        status,
        ...(contentType ? { contentType } : {}),
        headers,
      });
    }
    if (typeof body === "string") {
      return HttpServerResponse.text(body, {
        status,
        ...(contentType ? { contentType } : {}),
        headers,
      });
    }
    return HttpServerResponse.jsonUnsafe(body, { status, headers });
  }
  return HttpServerResponse.jsonUnsafe(result ?? null, { headers: NO_STORE_HEADERS });
}

function normalizeRoutePath(routePath: string): { isWildcard: boolean; path: string } {
  const trimmed = routePath.trim();
  if (!trimmed.startsWith("/") || trimmed.split("/").includes("..")) {
    throw new Error(`Invalid plugin HTTP route path: ${JSON.stringify(routePath)}`);
  }
  if (trimmed === "/*") {
    return { isWildcard: true, path: "/" };
  }
  if (trimmed.endsWith("/*")) {
    return { isWildcard: true, path: trimmed.slice(0, -2) || "/" };
  }
  return { isWildcard: false, path: trimmed };
}

function serializePluginStatus(gen: ActiveGeneration) {
  const hasWebEntry = Boolean(gen.manifest.entries?.web);
  const hasServerEntry = Boolean(gen.manifest.entries?.server);
  const pluginKind =
    hasWebEntry && hasServerEntry ? "hybrid" : hasServerEntry ? "server" : "ui";
  const webEntryRel = gen.manifest.entries?.web
    ? normalizeRelativePosix(gen.manifest.entries.web)
    : null;
  const encodedRel = webEntryRel
    ? webEntryRel
        .split("/")
        .map((segment) => encodeURIComponent(segment))
        .join("/")
    : null;
  return {
    manifest: gen.manifest,
    enabled: gen.enabled,
    status: gen.status,
    revision: gen.revision,
    contentHash: gen.contentHash,
    pluginKind,
    ...(gen.error ? { error: gen.error } : {}),
    installKind: gen.installKind,
    symlinkTarget: gen.symlinkTarget,
    config: gen.config,
    hasWebEntry,
    hasServerEntry,
    webEntryUrl: encodedRel
      ? `${PLUGINS_ROUTE_PREFIX}/_host/entry/${encodeURIComponent(gen.pluginId)}/${encodedRel}`
      : null,
  };
}

async function importServerEntry(
  cacheDir: string,
  pluginId: string,
  entryFile: string,
  revision: number,
): Promise<Record<string, unknown>> {
  let targetFile = entryFile;
  if (entryFile.endsWith(".ts") || entryFile.endsWith(".mts")) {
    const stripper = (
      NodeModule as unknown as {
        stripTypeScriptTypes?: (code: string, options?: { mode?: string }) => string;
      }
    ).stripTypeScriptTypes;
    if (typeof stripper !== "function") {
      throw new Error(
        `Runtime does not expose module.stripTypeScriptTypes; compile ${entryFile} to .mjs.`,
      );
    }
    const rawTs = await NodeFSP.readFile(entryFile, "utf8");
    const stripped = stripper(rawTs, { mode: "strip" });
    await NodeFSP.mkdir(cacheDir, { recursive: true });
    const hash = NodeCrypto.createHash("sha256").update(stripped).digest("hex").slice(0, 12);
    targetFile = NodePath.join(cacheDir, `${pluginId}-${revision}-${hash}.mjs`);
    await NodeFSP.writeFile(targetFile, stripped, "utf8");
  }
  const fileUrl = NodeURL.pathToFileURL(targetFile);
  fileUrl.searchParams.set("rev", String(revision));
  fileUrl.searchParams.set("t", String(Date.now()));
  return (await import(fileUrl.href)) as Record<string, unknown>;
}

const makePluginHostRuntime = Effect.gen(function* () {
  const serverConfig = yield* ServerConfig.ServerConfig;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const digest = yield* Digest.Digest;
  const pathService = yield* Path.Path;
  const effectContext = yield* Effect.context<never>();
  const runPromise = Effect.runPromiseWith(effectContext);

  const stateDir = serverConfig.stateDir;
  const pluginsDir = NodePath.join(stateDir, "plugins");
  const cacheDir = NodePath.join(pluginsDir, ".cache");
  const stateFile = NodePath.join(stateDir, "plugins-state.json");

  let revisionCounter = 0;
  let stateCache: PersistedPluginState = { plugins: {} };
  const generations = new Map<string, ActiveGeneration>();
  const brokenEntries = new Map<
    string,
    { dirName: string; pluginDir: string; error: string; installKind: "symlink" | "directory"; symlinkTarget: string | null }
  >();
  let syncQueue: Promise<void> = Promise.resolve();

  const enqueueSync = <T>(fn: () => Promise<T>): Promise<T> => {
    const next = syncQueue.then(fn, fn);
    syncQueue = next.then(
      () => undefined,
      () => undefined,
    );
    return next;
  };

  async function loadPersistedState(): Promise<void> {
    const raw = await NodeFSP.readFile(stateFile, "utf8").catch(() => null);
    if (!raw) {
      stateCache = { plugins: {} };
      return;
    }
    try {
      const parsed = JSON.parse(raw) as unknown;
      if (isPlainRecord(parsed) && isPlainRecord(parsed.plugins)) {
        const plugins: Record<string, PersistedPluginEntry> = {};
        for (const [k, v] of Object.entries(parsed.plugins)) {
          if (!isPlainRecord(v)) continue;
          plugins[k] = {
            ...(typeof v.enabled === "boolean" ? { enabled: v.enabled } : {}),
            ...(isPlainRecord(v.config) ? { config: v.config } : {}),
          };
        }
        stateCache = { plugins };
      }
    } catch {
      stateCache = { plugins: {} };
    }
  }

  async function savePersistedState(): Promise<void> {
    await NodeFSP.mkdir(NodePath.dirname(stateFile), { recursive: true });
    const tmp = `${stateFile}.tmp-${process.pid}-${Date.now()}`;
    await NodeFSP.writeFile(tmp, JSON.stringify(stateCache, null, 2) + "\n", "utf8");
    await NodeFSP.rename(tmp, stateFile);
  }

  async function resolveThreadContext(rawThreadId: string): Promise<ThreadContextPayload | null> {
    if (!rawThreadId || rawThreadId.length > 256) return null;
    const threadId = ThreadId.make(rawThreadId);
    return runPromise(
      Effect.gen(function* () {
        const initial = yield* threads
          .getThreadRecords(threadId, [])
          .pipe(Effect.orElseSucceed(() => undefined));
        if (initial === undefined) return null;

        const isSubagent =
          isProviderNativeSubagentThread(initial.thread) &&
          initial.thread.lineage.parentThreadId !== null;
        const coordinatorThreadId = isSubagent
          ? initial.thread.lineage.parentThreadId!
          : threadId;

        const records = yield* threads
          .getThreadRecords(coordinatorThreadId, [
            "providerThreads",
            "runs",
            "attempts",
            "subagents",
          ])
          .pipe(Effect.orElseSucceed(() => undefined));
        if (records === undefined) return null;

        const agyThreads = records.providerThreads.filter(
          (candidate) => candidate.driver === "antigravity",
        );
        let antigravity: ThreadContextPayload["antigravity"] = null;
        if (agyThreads.length > 0) {
          const latestRun = [...records.runs]
            .reverse()
            .find((run) => agyThreads.some((c) => c.id === run.providerThreadId));
          const providerThread =
            (latestRun ? agyThreads.find((c) => c.id === latestRun.providerThreadId) : undefined) ??
            agyThreads.at(-1);
          if (providerThread) {
            const activeAttempt =
              latestRun?.activeAttemptId != null
                ? records.attempts.find((a) => a.id === latestRun.activeAttemptId)
                : undefined;
            const rootSessionId =
              activeAttempt?.nativeThreadId ?? providerThread.nativeThreadRef?.nativeId;
            if (rootSessionId && NATIVE_ID_RE.test(rootSessionId)) {
              const dirs = yield* resolveAntigravityInstanceDirectories(
                stateDir,
                providerThread.providerInstanceId,
              ).pipe(
                Effect.provideService(Digest.Digest, digest),
                Effect.provideService(Path.Path, pathService),
              );
              const resolvedDisk = yield* Effect.promise(async () => {
                const profileRoot = await antigravityProfileRoot(dirs.profile);
                if (!profileRoot) return null;
                const sidecarEntry = await antigravityManagedPath(
                  profileRoot,
                  [
                    "antigravity-acp",
                    "builtin",
                    "plugins",
                    "swarm",
                    "sidecars",
                    "swarm_board",
                    "main.mjs",
                  ],
                  "file",
                );
                return {
                  profileRoot,
                  appDataDir: NodePath.join(profileRoot, "antigravity-acp"),
                  sidecarEntryPath: sidecarEntry?.path ?? null,
                };
              });
              if (resolvedDisk) {
                antigravity = { rootSessionId, ...resolvedDisk };
              }
            }
          }
        }

        return {
          threadId: rawThreadId,
          coordinatorThreadId,
          isSubagent,
          thread: {
            id: initial.thread.id,
            title: initial.thread.title ?? null,
            providerInstanceId: initial.thread.providerInstanceId ?? null,
            lineage: initial.thread.lineage,
          },
          subagents: records.subagents.map((sub) => ({
            title: sub.title ?? null,
            childThreadId: sub.childThreadId ?? null,
            driver: sub.driver,
            origin: sub.origin,
          })),
          antigravity,
        } satisfies ThreadContextPayload;
      }),
    );
  }

  async function discoverPluginRecords(): Promise<PluginRecord[]> {
    await NodeFSP.mkdir(pluginsDir, { recursive: true });
    brokenEntries.clear();
    const entries = await NodeFSP.readdir(pluginsDir, { withFileTypes: true }).catch(() => []);
    const records: PluginRecord[] = [];
    for (const entry of entries) {
      if (entry.name.startsWith(".")) continue;
      const pluginDir = NodePath.join(pluginsDir, entry.name);
      const lstat = await NodeFSP.lstat(pluginDir).catch(() => null);
      if (!lstat) continue;
      const isSymlink = lstat.isSymbolicLink();
      const symlinkTarget = isSymlink
        ? await NodeFSP.readlink(pluginDir).catch(() => null)
        : null;
      const realDir = await NodeFSP.realpath(pluginDir).catch(() => null);
      if (!realDir) {
        brokenEntries.set(entry.name, {
          dirName: entry.name,
          pluginDir,
          error: `Broken plugin directory or symlink: ${pluginDir}`,
          installKind: isSymlink ? "symlink" : "directory",
          symlinkTarget,
        });
        continue;
      }
      const dirStat = await NodeFSP.stat(realDir).catch(() => null);
      if (!dirStat?.isDirectory()) continue;

      const manifestPath = NodePath.join(realDir, "plugin.json");
      const rawText = await NodeFSP.readFile(manifestPath, "utf8").catch(() => null);
      if (!rawText) continue;
      try {
        const manifest = validateManifest(JSON.parse(rawText));
        records.push({
          dirName: entry.name,
          pluginDir,
          realDir,
          manifest,
          installKind: isSymlink ? "symlink" : "directory",
          symlinkTarget,
        });
      } catch (err) {
        brokenEntries.set(entry.name, {
          dirName: entry.name,
          pluginDir,
          error: errorMessage(err),
          installKind: isSymlink ? "symlink" : "directory",
          symlinkTarget,
        });
      }
    }
    records.sort((a, b) => a.manifest.id.localeCompare(b.manifest.id));
    return records;
  }

  async function activateRecord(record: PluginRecord): Promise<ActiveGeneration> {
    const id = record.manifest.id;
    const saved = stateCache.plugins[id];
    const enabled = saved?.enabled ?? true;
    const config = mergeConfigWithDefaults(record.manifest, saved?.config);
    const contentHash = await computePluginContentHash(record.realDir);
    const revision = ++revisionCounter;

    const gen: ActiveGeneration = {
      pluginId: id,
      dirName: record.dirName,
      pluginDir: record.pluginDir,
      realDir: record.realDir,
      manifest: record.manifest,
      installKind: record.installKind,
      symlinkTarget: record.symlinkTarget,
      contentHash,
      revision,
      enabled,
      status: enabled ? "active" : "disabled",
      config,
      commands: new Map(),
      httpExact: new Map(),
      httpPrefixes: [],
      disposers: [],
      inFlight: 0,
      retired: false,
      disposed: false,
    };

    if (!enabled || !record.manifest.entries?.server) {
      return gen;
    }

    const serverEntry = await resolveContainedFile(record.realDir, record.manifest.entries.server);
    if (!serverEntry) {
      gen.status = "error";
      gen.error = `Server entry not found or escapes plugin dir: ${record.manifest.entries.server}`;
      return gen;
    }

    let registering = true;
    const host = {
      id,
      manifest: record.manifest,
      stateDir,
      pluginDir: record.realDir,
      config,
      onDispose(fn: () => void | Promise<void>) {
        if (typeof fn === "function") gen.disposers.push(fn);
      },
      commands: {
        register(name: string, handler: PluginCommandHandler | ((input: unknown) => unknown)) {
          if (!registering) throw new Error("Commands must be registered during activate().");
          const run = typeof handler === "function" ? handler : handler?.run;
          if (typeof run !== "function") throw new Error(`Invalid command handler for ${name}`);
          gen.commands.set(name, { run });
        },
      },
      http: {
        Response: HttpServerResponse,
        register(method: string, routePath: string, handler: PluginHttpHandler) {
          if (!registering) throw new Error("HTTP handlers must be registered during activate().");
          if (typeof handler !== "function") throw new Error("Invalid HTTP handler.");
          const upper = method.toUpperCase();
          const parsed = normalizeRoutePath(routePath);
          if (parsed.isWildcard) {
            gen.httpPrefixes.push({ method: upper, prefix: parsed.path, handler });
          } else {
            gen.httpExact.set(`${upper} ${parsed.path}`, handler);
          }
        },
      },
      services: {
        resolveThreadContext,
        getThread: async (threadId: string) => {
          const ctx = await resolveThreadContext(threadId);
          return ctx?.thread ?? null;
        },
        getStateDir: () => stateDir,
      },
    };

    try {
      const mod = await importServerEntry(cacheDir, id, serverEntry, revision);
      const activateFn =
        typeof mod.activate === "function"
          ? mod.activate
          : isPlainRecord(mod.default) && typeof mod.default.activate === "function"
            ? mod.default.activate
            : typeof mod.default === "function"
              ? mod.default
              : null;
      if (!activateFn) {
        throw new Error(`Server entry ${record.manifest.entries.server} does not export activate(host).`);
      }
      const maybeDispose = await activateFn(host);
      if (typeof maybeDispose === "function") {
        gen.disposers.push(maybeDispose as () => void | Promise<void>);
      }
    } catch (err) {
      gen.status = "error";
      gen.error = errorMessage(err);
      await disposeGeneration(gen);
    } finally {
      registering = false;
    }

    return gen;
  }

  async function retireGeneration(prev: ActiveGeneration | undefined): Promise<void> {
    if (!prev) return;
    prev.retired = true;
    if (prev.inFlight === 0) {
      await disposeGeneration(prev);
    }
  }

  async function releaseGeneration(gen: ActiveGeneration): Promise<void> {
    gen.inFlight = Math.max(0, gen.inFlight - 1);
    if (gen.retired && gen.inFlight === 0) {
      await disposeGeneration(gen);
    }
  }

  async function syncAll(): Promise<void> {
    return enqueueSync(async () => {
      await loadPersistedState();
      const records = await discoverPluginRecords();
      const seen = new Set<string>();
      for (const record of records) {
        seen.add(record.manifest.id);
        const next = await activateRecord(record);
        const prev = generations.get(record.manifest.id);
        generations.set(record.manifest.id, next);
        await retireGeneration(prev);
      }
      for (const [id, prev] of [...generations.entries()]) {
        if (!seen.has(id)) {
          generations.delete(id);
          await retireGeneration(prev);
        }
      }
    });
  }

  async function reloadOne(id?: string): Promise<void> {
    if (!id) return syncAll();
    return enqueueSync(async () => {
      await loadPersistedState();
      const records = await discoverPluginRecords();
      const record = records.find((r) => r.manifest.id === id);
      const prev = generations.get(id);
      if (!record) {
        if (prev) {
          generations.delete(id);
          await retireGeneration(prev);
        }
        return;
      }
      const next = await activateRecord(record);
      generations.set(id, next);
      await retireGeneration(prev);
    });
  }

  function snapshotPayload() {
    const items = [...generations.values()]
      .sort((a, b) => a.pluginId.localeCompare(b.pluginId))
      .map(serializePluginStatus);
    const errors = [...brokenEntries.values()].sort((a, b) => a.dirName.localeCompare(b.dirName));
    return {
      apiVersion: PLUGIN_API_VERSION,
      stateDirPluginsPath: pluginsDir,
      revision: revisionCounter,
      plugins: items,
      errors,
    };
  }

  // Initial scan on server startup.
  yield* Effect.promise(() => syncAll());

  // Clean up all plugin disposers when the server scope closes.
  yield* Effect.addFinalizer(() =>
    Effect.promise(async () => {
      for (const gen of [...generations.values()]) {
        await retireGeneration(gen);
      }
      generations.clear();
    }),
  );

  async function readRequestJson(request: HttpServerRequest.HttpServerRequest): Promise<unknown> {
    const text = await runPromise(request.text);
    if (!text.trim()) return {};
    return JSON.parse(text);
  }

  const handleRequest = Effect.fn("PluginLoader.handleRequest")(
    function* () {
      const request = yield* HttpServerRequest.HttpServerRequest;
      const urlOpt = requestUrl(request);
      if (Option.isNone(urlOpt)) {
        return HttpServerResponse.text("Bad Request", { status: 400, headers: NO_STORE_HEADERS });
      }
      const url = urlOpt.value;
      const method = request.method.toUpperCase();
      const pathname = url.pathname;
      if (!pathname.startsWith(`${PLUGINS_ROUTE_PREFIX}/`)) {
        return HttpServerResponse.text("Not Found", { status: 404, headers: NO_STORE_HEADERS });
      }
      const rest = pathname.slice(PLUGINS_ROUTE_PREFIX.length + 1);
      const parts = rest.split("/");
      const first = parts[0] ?? "";

      // --- Host management routes ---
      if (first === "_host") {
        const action = parts[1] ?? "";
        if (action === "bootstrap" && method === "GET") {
          yield* authenticateMediaRequest(AuthOrchestrationReadScope);
          return HttpServerResponse.jsonUnsafe(snapshotPayload(), { headers: NO_STORE_HEADERS });
        }

        if (action === "entry" && method === "GET") {
          yield* authenticateMediaRequest(AuthOrchestrationReadScope);
          const pluginId = decodeURIComponent(parts[2] ?? "");
          const gen = generations.get(pluginId);
          if (!gen || !gen.enabled || !gen.manifest.entries?.web) {
            return HttpServerResponse.text("Plugin web entry not available", {
              status: 404,
              headers: NO_STORE_HEADERS,
            });
          }
          const relModulePath =
            parts.length >= 4
              ? parts.slice(3).map(decodeURIComponent).join("/")
              : gen.manifest.entries.web;
          const webFile = yield* Effect.promise(() =>
            resolveContainedFile(gen.realDir, relModulePath),
          );
          if (!webFile) {
            return HttpServerResponse.text("Plugin web module missing", {
              status: 404,
              headers: NO_STORE_HEADERS,
            });
          }
          const ext = NodePath.extname(webFile).toLowerCase();
          if (ext === ".js" || ext === ".mjs") {
            const propagated = new URLSearchParams();
            for (const key of ["rev", "t", "wsTicket"] as const) {
              const value = url.searchParams.get(key);
              if (value) propagated.set(key, value);
            }
            const rawCode = yield* Effect.promise(() => NodeFSP.readFile(webFile, "utf8"));
            const rewritten = rewriteRelativeEsmSpecifiers(rawCode, propagated.toString());
            return HttpServerResponse.text(rewritten, {
              status: 200,
              contentType: "text/javascript; charset=utf-8",
              headers: NO_STORE_HEADERS,
            });
          }
          const bytes = yield* Effect.promise(() => NodeFSP.readFile(webFile));
          return HttpServerResponse.uint8Array(new Uint8Array(bytes), {
            status: 200,
            contentType: MIME_BY_EXT[ext] ?? "application/octet-stream",
            headers: NO_STORE_HEADERS,
          });
        }

        if (action === "assets" && method === "GET") {
          yield* authenticateMediaRequest(AuthOrchestrationReadScope);
          const pluginId = decodeURIComponent(parts[2] ?? "");
          const assetRel = parts.slice(3).map(decodeURIComponent).join("/");
          const gen = generations.get(pluginId);
          if (!gen || !gen.enabled) {
            return HttpServerResponse.text("Plugin not active", {
              status: 404,
              headers: NO_STORE_HEADERS,
            });
          }
          const assetFile = yield* Effect.promise(() => resolveContainedFile(gen.realDir, assetRel));
          if (!assetFile) {
            return HttpServerResponse.text("Asset not found", {
              status: 404,
              headers: NO_STORE_HEADERS,
            });
          }
          const ext = NodePath.extname(assetFile).toLowerCase();
          const contentType = MIME_BY_EXT[ext] ?? "application/octet-stream";
          const bytes = yield* Effect.promise(() => NodeFSP.readFile(assetFile));
          return HttpServerResponse.uint8Array(new Uint8Array(bytes), {
            status: 200,
            contentType,
            headers: NO_STORE_HEADERS,
          });
        }

        // All mutating / export host endpoints require settings-write scope.
        yield* authenticateMediaRequest(AuthSettingsWriteScope);

        if (action === "bundle" && method === "GET") {
          const pluginId = decodeURIComponent(parts[2] ?? "");
          const gen = generations.get(pluginId);
          if (!gen) {
            return HttpServerResponse.jsonUnsafe(
              { error: `Plugin not found: ${pluginId}` },
              { status: 404, headers: NO_STORE_HEADERS },
            );
          }
          const bundleResult = yield* Effect.promise(async () => {
            try {
              const bundle = await collectPluginBundleFiles(gen.realDir);
              return { ok: true as const, bundle };
            } catch (err) {
              return { ok: false as const, error: errorMessage(err) };
            }
          });
          if (!bundleResult.ok) {
            return HttpServerResponse.jsonUnsafe(
              { error: bundleResult.error },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }
          return HttpServerResponse.jsonUnsafe(
            {
              id: gen.pluginId,
              version: gen.manifest.version,
              contentHash: bundleResult.bundle.contentHash,
              totalBytes: bundleResult.bundle.totalBytes,
              files: bundleResult.bundle.files.map((file) => ({
                path: file.path,
                base64: file.bytes.toString("base64"),
              })),
            },
            { headers: NO_STORE_HEADERS },
          );
        }

        if (action === "upload" && method === "POST") {
          const body = (yield* Effect.promise(() => readRequestJson(request))) as Record<string, unknown>;
          const id = typeof body.id === "string" ? body.id.trim() : "";
          const rawFiles = Array.isArray(body.files) ? body.files : null;
          const forceOverwriteSymlink = body.forceOverwriteSymlink === true;
          if (!PLUGIN_ID_RE.test(id) || !rawFiles || rawFiles.length === 0 || rawFiles.length > MAX_BUNDLE_FILES) {
            return HttpServerResponse.jsonUnsafe(
              { error: `Expected valid { id, files } (1..${MAX_BUNDLE_FILES} files).` },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }

          const uploadOutcome = yield* Effect.promise(async () => {
            try {
              const decodedFiles: Array<{ path: string; bytes: Buffer }> = [];
              let totalBytes = 0;
              let manifestBytes: Buffer | null = null;

              for (const item of rawFiles) {
                if (!isPlainRecord(item)) {
                  throw new Error("Each bundle file entry must be an object { path, base64 }.");
                }
                const relPath = typeof item.path === "string" ? normalizeRelativePosix(item.path) : "";
                const b64 = typeof item.base64 === "string" ? item.base64 : null;
                if (!isSafeRelativeEntry(relPath) || b64 === null) {
                  throw new Error(`Invalid bundle file entry: ${JSON.stringify(item.path)}`);
                }
                const bytes = Buffer.from(b64, "base64");
                totalBytes += bytes.length;
                if (totalBytes > MAX_BUNDLE_BYTES) {
                  throw new Error(
                    `Uploaded bundle exceeds maximum size of ${Math.round(MAX_BUNDLE_BYTES / (1024 * 1024))} MiB.`,
                  );
                }
                if (relPath === "plugin.json") manifestBytes = bytes;
                decodedFiles.push({ path: relPath, bytes });
              }

              if (!manifestBytes) {
                throw new Error("Uploaded bundle is missing plugin.json.");
              }
              const manifest = validateManifest(JSON.parse(manifestBytes.toString("utf8")));
              if (manifest.id !== id) {
                throw new Error(`Bundle plugin.json id (${manifest.id}) does not match target id (${id}).`);
              }

              await NodeFSP.mkdir(pluginsDir, { recursive: true });
              const destDir = NodePath.join(pluginsDir, id);
              if (!isWithinRoot(pluginsDir, destDir) || destDir === pluginsDir) {
                throw new Error(`Unsafe plugin destination path for ${id}`);
              }
              const existing = await NodeFSP.lstat(destDir).catch(() => null);
              if (existing?.isSymbolicLink() && !forceOverwriteSymlink) {
                return {
                  ok: false as const,
                  status: 409 as const,
                  isSymlink: true,
                  error: "目标环境上的该插件是软链开发目录，为避免覆盖源码，请确认后再强制覆盖。",
                };
              }

              const tmpDir = NodePath.join(pluginsDir, `.upload-${id}-${process.pid}-${Date.now()}`);
              try {
                await NodeFSP.mkdir(tmpDir, { recursive: true });
                for (const file of decodedFiles) {
                  const target = NodePath.resolve(tmpDir, file.path);
                  if (!isWithinRoot(tmpDir, target)) {
                    throw new Error(`Bundle path escapes target dir: ${file.path}`);
                  }
                  await NodeFSP.mkdir(NodePath.dirname(target), { recursive: true });
                  await NodeFSP.writeFile(target, file.bytes);
                }
                if (existing) {
                  if (existing.isSymbolicLink()) {
                    await NodeFSP.unlink(destDir);
                  } else {
                    await NodeFSP.rm(destDir, { recursive: true, force: true });
                  }
                }
                await NodeFSP.rename(tmpDir, destDir);
              } catch (err) {
                await NodeFSP.rm(tmpDir, { recursive: true, force: true }).catch(() => undefined);
                throw err;
              }

              await loadPersistedState();
              const existingState = stateCache.plugins[id];
              stateCache.plugins[id] = {
                ...(existingState ?? {}),
                enabled: existingState?.enabled ?? true,
              };
              await savePersistedState();
              await reloadOne(id);
              return { ok: true as const, id };
            } catch (err) {
              return {
                ok: false as const,
                status: 400 as const,
                isSymlink: false,
                error: errorMessage(err),
              };
            }
          });

          if (!uploadOutcome.ok) {
            return HttpServerResponse.jsonUnsafe(
              { error: uploadOutcome.error, ...(uploadOutcome.isSymlink ? { isSymlink: true } : {}) },
              { status: uploadOutcome.status, headers: NO_STORE_HEADERS },
            );
          }
          return HttpServerResponse.jsonUnsafe(
            { ...snapshotPayload(), uploadedId: uploadOutcome.id },
            { headers: NO_STORE_HEADERS },
          );
        }

        if (action === "install-url" && method === "POST") {
          const body = (yield* Effect.promise(() => readRequestJson(request))) as Record<string, unknown>;
          const rawUrl = typeof body.url === "string" ? body.url.trim() : "";
          const rawSubdir = typeof body.subdir === "string" ? body.subdir.trim() : "";
          const forceOverwriteSymlink = body.forceOverwriteSymlink === true;
          if (!rawUrl) {
            return HttpServerResponse.jsonUnsafe(
              { error: "请输入 GitHub 仓库地址或 Release zip/tar.gz 链接。" },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }

          const urlOutcome = yield* Effect.promise(async () => {
            try {
              const target = await resolveInstallUrlTarget(rawUrl, rawSubdir);
              const downloaded = await fetchBufferWithLimit(target.downloadUrl, target.headers);
              const extracted = extractArchiveBuffer(downloaded.bytes);
              const selected = selectPluginFilesFromArchive(extracted, target.subdir);
              if (!selected.ok) {
                return {
                  ok: false as const,
                  status: 400 as const,
                  error: selected.error,
                  ...(selected.candidates ? { candidates: selected.candidates } : {}),
                };
              }
              const manifestFile = selected.files.find((f) => f.path === "plugin.json");
              if (!manifestFile) {
                return { ok: false as const, status: 400 as const, error: "插件缺少 plugin.json。" };
              }
              const manifest = validateManifest(JSON.parse(manifestFile.bytes.toString("utf8")));
              const id = manifest.id;

              await NodeFSP.mkdir(pluginsDir, { recursive: true });
              const destDir = NodePath.join(pluginsDir, id);
              if (!isWithinRoot(pluginsDir, destDir) || destDir === pluginsDir) {
                throw new Error(`Unsafe plugin destination path for ${id}`);
              }
              const existing = await NodeFSP.lstat(destDir).catch(() => null);
              if (existing?.isSymbolicLink() && !forceOverwriteSymlink) {
                return {
                  ok: false as const,
                  status: 409 as const,
                  isSymlink: true,
                  error: "目标位置已存在同名软链开发目录，请确认后再强制覆盖。",
                };
              }

              const tmpDir = NodePath.join(pluginsDir, `.urlinstall-${id}-${process.pid}-${Date.now()}`);
              try {
                await NodeFSP.mkdir(tmpDir, { recursive: true });
                for (const file of selected.files) {
                  const fileDest = NodePath.resolve(tmpDir, file.path);
                  if (!isWithinRoot(tmpDir, fileDest)) {
                    throw new Error(`Archive path escapes target dir: ${file.path}`);
                  }
                  await NodeFSP.mkdir(NodePath.dirname(fileDest), { recursive: true });
                  await NodeFSP.writeFile(fileDest, file.bytes);
                }
                if (existing) {
                  if (existing.isSymbolicLink()) {
                    await NodeFSP.unlink(destDir);
                  } else {
                    await NodeFSP.rm(destDir, { recursive: true, force: true });
                  }
                }
                await NodeFSP.rename(tmpDir, destDir);
              } catch (err) {
                await NodeFSP.rm(tmpDir, { recursive: true, force: true }).catch(() => undefined);
                throw err;
              }

              await loadPersistedState();
              const existingState = stateCache.plugins[id];
              stateCache.plugins[id] = {
                ...(existingState ?? {}),
                enabled: existingState?.enabled ?? true,
              };
              await savePersistedState();
              await reloadOne(id);
              return { ok: true as const, id, resolvedUrl: downloaded.finalUrl };
            } catch (err) {
              return {
                ok: false as const,
                status: 400 as const,
                error: errorMessage(err),
              };
            }
          });

          if (!urlOutcome.ok) {
            return HttpServerResponse.jsonUnsafe(
              {
                error: urlOutcome.error,
                ...("isSymlink" in urlOutcome && urlOutcome.isSymlink ? { isSymlink: true } : {}),
                ...("candidates" in urlOutcome && urlOutcome.candidates
                  ? { candidates: urlOutcome.candidates }
                  : {}),
              },
              { status: urlOutcome.status, headers: NO_STORE_HEADERS },
            );
          }
          return HttpServerResponse.jsonUnsafe(
            {
              ...snapshotPayload(),
              installedId: urlOutcome.id,
              resolvedUrl: urlOutcome.resolvedUrl,
            },
            { headers: NO_STORE_HEADERS },
          );
        }

        if (action === "toggle" && method === "POST") {
          const body = (yield* Effect.promise(() => readRequestJson(request))) as Record<string, unknown>;
          const id = typeof body.id === "string" ? body.id.trim() : "";
          const enabled = typeof body.enabled === "boolean" ? body.enabled : null;
          if (!PLUGIN_ID_RE.test(id) || enabled === null) {
            return HttpServerResponse.jsonUnsafe(
              { error: "Expected { id, enabled }" },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }
          yield* Effect.promise(async () => {
            await loadPersistedState();
            stateCache.plugins[id] = { ...(stateCache.plugins[id] ?? {}), enabled };
            await savePersistedState();
            await reloadOne(id);
          });
          return HttpServerResponse.jsonUnsafe(snapshotPayload(), { headers: NO_STORE_HEADERS });
        }

        if (action === "reload" && method === "POST") {
          const body = (yield* Effect.promise(() => readRequestJson(request))) as Record<string, unknown>;
          const id = typeof body.id === "string" && body.id.trim() ? body.id.trim() : undefined;
          yield* Effect.promise(() => reloadOne(id));
          return HttpServerResponse.jsonUnsafe(snapshotPayload(), { headers: NO_STORE_HEADERS });
        }

        if (action === "config" && method === "POST") {
          const body = (yield* Effect.promise(() => readRequestJson(request))) as Record<string, unknown>;
          const id = typeof body.id === "string" ? body.id.trim() : "";
          const nextConfig = isPlainRecord(body.config) ? body.config : null;
          if (!PLUGIN_ID_RE.test(id) || nextConfig === null) {
            return HttpServerResponse.jsonUnsafe(
              { error: "Expected { id, config }" },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }
          yield* Effect.promise(async () => {
            await loadPersistedState();
            stateCache.plugins[id] = { ...(stateCache.plugins[id] ?? {}), config: nextConfig };
            await savePersistedState();
            await reloadOne(id);
          });
          return HttpServerResponse.jsonUnsafe(snapshotPayload(), { headers: NO_STORE_HEADERS });
        }

        if (action === "install" && method === "POST") {
          const body = (yield* Effect.promise(() => readRequestJson(request))) as Record<string, unknown>;
          const rawSourcePath = typeof body.sourcePath === "string" ? body.sourcePath.trim() : "";
          const mode = body.mode === "copy" ? "copy" : "symlink";
          if (!rawSourcePath) {
            return HttpServerResponse.jsonUnsafe(
              { error: "Expected non-empty sourcePath" },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }
          const expandedSource = rawSourcePath.startsWith("~/")
            ? NodePath.join(process.env.HOME ?? "", rawSourcePath.slice(2))
            : rawSourcePath;
          const resolvedSource = NodePath.resolve(expandedSource);
          const installOutcome = yield* Effect.promise(async () => {
            try {
              const manifestRaw = await NodeFSP.readFile(
                NodePath.join(resolvedSource, "plugin.json"),
                "utf8",
              );
              const manifest = validateManifest(JSON.parse(manifestRaw));
              await NodeFSP.mkdir(pluginsDir, { recursive: true });
              const destDir = NodePath.join(pluginsDir, manifest.id);
              const existing = await NodeFSP.lstat(destDir).catch(() => null);
              if (existing) {
                if (existing.isSymbolicLink()) {
                  await NodeFSP.unlink(destDir);
                } else {
                  await NodeFSP.rm(destDir, { recursive: true, force: true });
                }
              }
              if (mode === "symlink") {
                await NodeFSP.symlink(resolvedSource, destDir, "dir");
              } else {
                await copyDirectoryRecursive(resolvedSource, destDir);
              }
              await loadPersistedState();
              stateCache.plugins[manifest.id] = {
                ...(stateCache.plugins[manifest.id] ?? {}),
                enabled: true,
              };
              await savePersistedState();
              await reloadOne(manifest.id);
              return { ok: true as const, id: manifest.id };
            } catch (err) {
              return { ok: false as const, error: errorMessage(err) };
            }
          });
          if (!installOutcome.ok) {
            return HttpServerResponse.jsonUnsafe(
              { error: installOutcome.error },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }
          return HttpServerResponse.jsonUnsafe(
            { ...snapshotPayload(), installedId: installOutcome.id },
            { headers: NO_STORE_HEADERS },
          );
        }

        if (action === "uninstall" && method === "POST") {
          const body = (yield* Effect.promise(() => readRequestJson(request))) as Record<string, unknown>;
          const id = typeof body.id === "string" ? body.id.trim() : "";
          if (!PLUGIN_ID_RE.test(id)) {
            return HttpServerResponse.jsonUnsafe(
              { error: "Expected valid { id }" },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }
          yield* Effect.promise(async () => {
            const gen = generations.get(id);
            const candidatePath = gen?.pluginDir ?? NodePath.join(pluginsDir, id);
            if (isWithinRoot(pluginsDir, candidatePath) && candidatePath !== pluginsDir) {
              const info = await NodeFSP.lstat(candidatePath).catch(() => null);
              if (info?.isSymbolicLink()) {
                await NodeFSP.unlink(candidatePath);
              } else if (info) {
                await NodeFSP.rm(candidatePath, { recursive: true, force: true });
              }
            }
            await reloadOne(id);
          });
          return HttpServerResponse.jsonUnsafe(snapshotPayload(), { headers: NO_STORE_HEADERS });
        }

        return HttpServerResponse.text("Not Found", { status: 404, headers: NO_STORE_HEADERS });
      }

      // --- Plugin invoke & custom HTTP routes ---
      yield* authenticateMediaRequest(AuthOrchestrationReadScope);
      let pluginId: string;
      try {
        pluginId = decodeURIComponent(first);
      } catch {
        return HttpServerResponse.text("Bad Request", { status: 400, headers: NO_STORE_HEADERS });
      }
      const gen = generations.get(pluginId);
      if (!gen || !gen.enabled || gen.status !== "active") {
        return HttpServerResponse.text(`Plugin ${pluginId} is not active`, {
          status: 404,
          headers: NO_STORE_HEADERS,
        });
      }

      const subPath = `/${parts.slice(1).join("/")}`;
      if (subPath === "/_invoke" && method === "POST") {
        const body = (yield* Effect.promise(() => readRequestJson(request))) as Record<string, unknown>;
        const cmdName = typeof body.method === "string" ? body.method.trim() : "";
        const cmd = gen.commands.get(cmdName);
        if (!cmd) {
          return HttpServerResponse.jsonUnsafe(
            { error: `Plugin command not found: ${cmdName}` },
            { status: 404, headers: NO_STORE_HEADERS },
          );
        }
        gen.inFlight += 1;
        try {
          const output = yield* Effect.promise(async () => await cmd.run(body.input));
          return HttpServerResponse.jsonUnsafe({ output }, { headers: NO_STORE_HEADERS });
        } finally {
          yield* Effect.promise(() => releaseGeneration(gen));
        }
      }

      const handler = matchHttpHandler(gen, method, subPath);
      if (!handler) {
        return HttpServerResponse.text("Plugin route not found", {
          status: 404,
          headers: NO_STORE_HEADERS,
        });
      }

      const headers: Record<string, string | undefined> = {};
      for (const [k, v] of Object.entries(request.headers)) {
        headers[k.toLowerCase()] = typeof v === "string" ? v : undefined;
      }
      const query: Record<string, string> = {};
      url.searchParams.forEach((value, key) => {
        query[key] = value;
      });
      const ctx: PluginHttpRequestContext = {
        request,
        method,
        url,
        pathname,
        subPath,
        query,
        headers,
        wsTicket: url.searchParams.get("wsTicket"),
        readBody: async () => new Uint8Array(await runPromise(request.arrayBuffer)),
        readJson: async () => readRequestJson(request),
      };

      gen.inFlight += 1;
      try {
        const rawResult = yield* Effect.promise(async () => {
          const value = await handler(ctx);
          if (Effect.isEffect(value)) {
            return await runPromise(value as Effect.Effect<unknown, unknown, never>);
          }
          return value;
        });
        return yield* Effect.promise(() => toHttpServerResponse(rawResult));
      } finally {
        yield* Effect.promise(() => releaseGeneration(gen));
      }
    },
    (effect) =>
      effect.pipe(
        Effect.catchTags({
          EnvironmentAuthInvalidError: HttpServerRespondable.toResponse,
          EnvironmentInternalError: HttpServerRespondable.toResponse,
          EnvironmentScopeRequiredError: HttpServerRespondable.toResponse,
        }),
        Effect.catch((error) =>
          Effect.logWarning("PluginLoader request failed", { cause: error }).pipe(
            Effect.as(
              HttpServerResponse.jsonUnsafe(
                { error: errorMessage(error) },
                { status: 500, headers: NO_STORE_HEADERS },
              ),
            ),
          ),
        ),
      ),
  );

  return Layer.mergeAll(
    HttpRouter.add("GET", `${PLUGINS_ROUTE_PREFIX}/*`, handleRequest()),
    HttpRouter.add("POST", `${PLUGINS_ROUTE_PREFIX}/*`, handleRequest()),
    HttpRouter.add("PUT", `${PLUGINS_ROUTE_PREFIX}/*`, handleRequest()),
    HttpRouter.add("PATCH", `${PLUGINS_ROUTE_PREFIX}/*`, handleRequest()),
    HttpRouter.add("DELETE", `${PLUGINS_ROUTE_PREFIX}/*`, handleRequest()),
    HttpRouter.add("OPTIONS", `${PLUGINS_ROUTE_PREFIX}/*`, handleRequest()),
  );
});

export const routeLayer = Layer.unwrap(makePluginHostRuntime);
'''

_WEB_PLUGIN_RUNTIME_TS = r'''// @t3-plugin-loader-patched
import { scopedThreadKey } from "@t3tools/client-runtime/environment";
import {
  resolveDeviceHubAccess,
  withDeviceHubQuery,
  type DeviceHubAccess,
} from "@t3tools/client-runtime/state/deviceHubAccess";
import {
  notifyPluginThreadActivityChanged,
  registerPluginThreadActivityResolver,
  type PluginThreadActivityResolver,
} from "@t3tools/client-runtime/state/plugin-hooks";
import { runAtomCommand } from "@t3tools/client-runtime/state/runtime";
import { ThreadId, type EnvironmentId, type ProjectId } from "@t3tools/contracts/baseSchemas";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import * as Atom from "effect/reactivity/Atom";
import * as AtomRegistry from "effect/reactivity/AtomRegistry";
import * as React from "react";
import { useSyncExternalStore, type ComponentType, type ReactNode } from "react";

import { connectionAtomRuntime } from "../connection/runtime";
import { useRightPanelStore } from "../rightPanelStore";
import { appAtomRegistry } from "../rpc/atomRegistry";
import { environmentPresentations } from "../state/presentation";
import { primaryEnvironmentIdAtom } from "../state/primaryEnvironment";
import { environmentSession } from "../state/session";
import { environmentThreadDetails, environmentThreadShells, threadEnvironment } from "../state/threads";
import { toastManager } from "../components/ui/toast";

export interface PluginConfigField {
  readonly key: string;
  readonly type: "boolean" | "string" | "number";
  readonly label?: string;
  readonly description?: string;
  readonly default?: boolean | string | number;
}

export interface PluginManifest {
  readonly id: string;
  readonly apiVersion: 1;
  readonly name: string;
  readonly version: string;
  readonly description?: string;
  readonly iconUrl?: string;
  readonly sourceUrl?: string;
  readonly entries?: {
    readonly web?: string;
    readonly server?: string;
    readonly mobile?: string;
    readonly desktop?: string;
  };
  readonly permissions?: readonly string[];
  readonly configSchema?: readonly PluginConfigField[];
}

export type PluginKind = "ui" | "hybrid" | "server";

export interface PluginStatusEntry {
  readonly manifest: PluginManifest;
  readonly enabled: boolean;
  readonly status: "active" | "disabled" | "error";
  readonly revision: number;
  readonly contentHash?: string;
  readonly pluginKind?: PluginKind;
  readonly error?: string;
  readonly installKind: "symlink" | "directory";
  readonly symlinkTarget: string | null;
  readonly config: Record<string, unknown>;
  readonly hasWebEntry: boolean;
  readonly hasServerEntry: boolean;
  readonly webEntryUrl: string | null;
}

export interface PluginBundleFile {
  readonly path: string;
  readonly base64: string;
}

export interface PluginBundlePayload {
  readonly id: string;
  readonly version: string;
  readonly contentHash: string;
  readonly totalBytes: number;
  readonly files: readonly PluginBundleFile[];
}

export class PluginUploadConflictError extends Error {
  readonly isSymlink = true;
  constructor(message: string) {
    super(message);
    this.name = "PluginUploadConflictError";
  }
}

export class PluginInstallSubdirError extends Error {
  readonly candidates: readonly string[];
  constructor(message: string, candidates: readonly string[]) {
    super(message);
    this.name = "PluginInstallSubdirError";
    this.candidates = candidates;
  }
}

export interface PluginBrokenEntry {
  readonly dirName: string;
  readonly pluginDir: string;
  readonly error: string;
  readonly installKind: "symlink" | "directory";
  readonly symlinkTarget: string | null;
}

export interface PluginBootstrapPayload {
  readonly apiVersion: number;
  readonly stateDirPluginsPath: string;
  readonly revision: number;
  readonly plugins: readonly PluginStatusEntry[];
  readonly errors?: readonly PluginBrokenEntry[];
}

export interface PluginPanelComponentProps {
  readonly threadRef: ScopedThreadRef;
  readonly workspaceRoot?: string | undefined;
}

export interface PluginPanelRegistration {
  readonly id: string;
  readonly title: string;
  readonly description?: string;
  readonly shortcut?: string;
  readonly icon?: string | ComponentType<{ readonly className?: string }>;
  readonly available?: (context: {
    readonly threadRef: ScopedThreadRef;
    readonly projectId?: ProjectId | null;
  }) => boolean;
  readonly quickActionInSubagents?: boolean;
  readonly component: ComponentType<PluginPanelComponentProps>;
}

export interface RegisteredPluginPanel extends PluginPanelRegistration {
  readonly pluginId: string;
  readonly fullId: string;
}

export interface PluginMarkdownLinkMatch {
  readonly label?: string;
  readonly icon?: "network" | "plug" | "link";
  readonly onClick: () => void;
}

export type PluginMarkdownLinkHandler = (context: {
  readonly href: string;
  readonly text: string;
  readonly threadRef: ScopedThreadRef | null;
}) => PluginMarkdownLinkMatch | ReactNode | null | undefined;

interface LoadedWebPlugin {
  readonly id: string;
  readonly revision: number;
  readonly disposers: Array<() => void>;
}

const PLUGINS_HUB_BASE = "/api/plugins";
const AUTO_SYNC_HYBRID_STORAGE_KEY = "t3:plugins:autoSyncHybrid";
const runtimeListeners = new Set<() => void>();
let runtimeVersion = 0;
let autoSyncVersion = 0;

const registeredPanels = new Map<string, RegisteredPluginPanel>();
const allowedMarkdownProtocols = new Map<string, Set<string>>();
const markdownLinkHandlers = new Map<string, PluginMarkdownLinkHandler>();
const loadedWebPlugins = new Map<string, LoadedWebPlugin>();
const clientWebErrors = new Map<string, string>();
const autoSyncSkippedSymlinks = new Set<string>();
let runtimeStarted = false;
let syncChain: Promise<void> = Promise.resolve();
let autoSyncChain: Promise<void> = Promise.resolve();
let lastAutoSyncFingerprint = "";

function emitRuntimeChange(): void {
  runtimeVersion += 1;
  for (const listener of [...runtimeListeners]) {
    try {
      listener();
    } catch {
      // Keep notifying remaining listeners.
    }
  }
}

export function subscribePluginRuntime(listener: () => void): () => void {
  runtimeListeners.add(listener);
  return () => {
    runtimeListeners.delete(listener);
  };
}

export function getPluginRuntimeVersion(): number {
  return runtimeVersion;
}

export function usePluginRuntimeVersion(): number {
  return useSyncExternalStore(subscribePluginRuntime, getPluginRuntimeVersion);
}

export function getPluginAutoSyncVersion(): number {
  return autoSyncVersion;
}

export function usePluginAutoSyncVersion(): number {
  return useSyncExternalStore(subscribePluginRuntime, getPluginAutoSyncVersion);
}

export function getAutoSyncHybridPlugins(): boolean {
  try {
    return window.localStorage.getItem(AUTO_SYNC_HYBRID_STORAGE_KEY) !== "false";
  } catch {
    return true;
  }
}

export function setAutoSyncHybridPlugins(enabled: boolean): void {
  try {
    window.localStorage.setItem(AUTO_SYNC_HYBRID_STORAGE_KEY, enabled ? "true" : "false");
  } catch {
    // Ignore storage errors in restricted environments.
  }
  emitRuntimeChange();
  if (enabled) {
    void autoSyncHybridPluginsToRemotes({ forceCheck: true });
  }
}

export function useAutoSyncHybridPlugins(): boolean {
  usePluginRuntimeVersion();
  return getAutoSyncHybridPlugins();
}

export function isAutoSyncSymlinkSkipped(
  pluginId: string,
  environmentId: EnvironmentId,
): boolean {
  return autoSyncSkippedSymlinks.has(`${pluginId}:${environmentId}`);
}

export function clearAutoSyncSymlinkSkipped(
  pluginId: string,
  environmentId: EnvironmentId,
): void {
  if (autoSyncSkippedSymlinks.delete(`${pluginId}:${environmentId}`)) {
    autoSyncVersion += 1;
    emitRuntimeChange();
  }
}

export interface AutoSyncResult {
  readonly syncedCount: number;
  readonly skippedSymlinks: number;
  readonly failedCount: number;
}

export async function autoSyncHybridPluginsToRemotes(options?: {
  readonly targetEnvironmentId?: EnvironmentId;
  readonly forceCheck?: boolean;
  readonly primaryBootstrap?: PluginBootstrapPayload | null;
}): Promise<AutoSyncResult> {
  let result: AutoSyncResult = { syncedCount: 0, skippedSymlinks: 0, failedCount: 0 };
  const run = async () => {
    if (!getAutoSyncHybridPlugins()) return;
    const primaryEnvId = appAtomRegistry.get(primaryEnvironmentIdAtom);
    if (!primaryEnvId) return;

    const presentations = appAtomRegistry.get(environmentPresentations.presentationsAtom);
    const connectedRemotes: Array<{
      readonly environmentId: EnvironmentId;
      readonly label: string;
    }> = [];
    for (const [envId, presentation] of presentations.entries()) {
      if (envId === primaryEnvId) continue;
      if (presentation.connection.phase !== "connected") continue;
      if (options?.targetEnvironmentId && envId !== options.targetEnvironmentId) continue;
      connectedRemotes.push({
        environmentId: envId,
        label: presentation.entry.target.label,
      });
    }
    if (connectedRemotes.length === 0) return;

    let primaryBootstrap = options?.primaryBootstrap ?? null;
    if (!primaryBootstrap) {
      try {
        primaryBootstrap = await fetchPluginBootstrap(primaryEnvId);
      } catch {
        return;
      }
    }
    if (!primaryBootstrap) return;

    const hybridPlugins = primaryBootstrap.plugins.filter(
      (entry) => entry.enabled && entry.hasServerEntry,
    );
    if (hybridPlugins.length === 0) return;

    const fingerprint = `${primaryEnvId}|${connectedRemotes
      .map((remote) => remote.environmentId)
      .sort()
      .join(",")}|${hybridPlugins
      .map(
        (plugin) =>
          `${plugin.manifest.id}@${plugin.manifest.version}#${plugin.contentHash ?? plugin.revision}`,
      )
      .sort()
      .join(",")}`;
    if (!options?.forceCheck && !options?.targetEnvironmentId && fingerprint === lastAutoSyncFingerprint) {
      return;
    }
    if (!options?.targetEnvironmentId) {
      lastAutoSyncFingerprint = fingerprint;
    }

    let syncedCount = 0;
    let skippedSymlinks = 0;
    let failedCount = 0;
    let stateChanged = false;
    const syncedLabels: string[] = [];

    for (const remote of connectedRemotes) {
      let remoteBootstrap: PluginBootstrapPayload | null;
      try {
        remoteBootstrap = await fetchPluginBootstrap(remote.environmentId);
      } catch {
        continue;
      }
      if (!remoteBootstrap) continue;
      const remoteById = new Map(remoteBootstrap.plugins.map((p) => [p.manifest.id, p]));

      for (const entry of hybridPlugins) {
        const pluginId = entry.manifest.id;
        const skipKey = `${pluginId}:${remote.environmentId}`;
        const remoteEntry = remoteById.get(pluginId) ?? null;
        const needsSync =
          !remoteEntry ||
          (Boolean(entry.contentHash) &&
            Boolean(remoteEntry.contentHash) &&
            entry.contentHash !== remoteEntry.contentHash) ||
          entry.manifest.version !== remoteEntry.manifest.version;

        if (!needsSync) {
          if (autoSyncSkippedSymlinks.delete(skipKey)) stateChanged = true;
          continue;
        }

        if (remoteEntry?.installKind === "symlink") {
          if (!autoSyncSkippedSymlinks.has(skipKey)) {
            autoSyncSkippedSymlinks.add(skipKey);
            stateChanged = true;
          }
          skippedSymlinks += 1;
          continue;
        }

        try {
          await syncPluginToEnvironment(primaryEnvId, remote.environmentId, pluginId);
          if (autoSyncSkippedSymlinks.delete(skipKey)) stateChanged = true;
          syncedCount += 1;
          syncedLabels.push(`${entry.manifest.name} → ${remote.label}`);
        } catch (err) {
          if (err instanceof PluginUploadConflictError) {
            if (!autoSyncSkippedSymlinks.has(skipKey)) {
              autoSyncSkippedSymlinks.add(skipKey);
              stateChanged = true;
            }
            skippedSymlinks += 1;
          } else {
            failedCount += 1;
          }
        }
      }
    }

    result = { syncedCount, skippedSymlinks, failedCount };
    if (syncedCount > 0 || stateChanged) {
      autoSyncVersion += 1;
      emitRuntimeChange();
    }
    if (syncedCount > 0) {
      toastManager.add({
        type: "info",
        title: `已自动同步 ${syncedCount} 项双端插件到远端`,
        description:
          syncedLabels.slice(0, 3).join("，") + (syncedLabels.length > 3 ? " 等" : ""),
      });
    }
  };

  autoSyncChain = autoSyncChain.then(run, run);
  await autoSyncChain;
  return result;
}

export function getClientWebError(pluginId: string): string | null {
  return clientWebErrors.get(pluginId) ?? null;
}

export function getRegisteredPluginPanels(): readonly RegisteredPluginPanel[] {
  return [...registeredPanels.values()];
}

export function findRegisteredPluginPanel(
  pluginId: string,
  panelId: string,
): RegisteredPluginPanel | undefined {
  return registeredPanels.get(`${pluginId}:${panelId}`);
}

export function useRegisteredPluginPanels(
  threadRef: ScopedThreadRef | null,
): readonly RegisteredPluginPanel[] {
  usePluginRuntimeVersion();
  const all = [...registeredPanels.values()];
  if (!threadRef) return all;
  return all.filter((panel) => {
    if (!panel.available) return true;
    try {
      return panel.available({ threadRef });
    } catch {
      return false;
    }
  });
}

export function isPluginAllowedMarkdownHref(href: string): boolean {
  const trimmed = href.trim();
  const colon = trimmed.indexOf(":");
  if (colon <= 0) return false;
  const scheme = trimmed.slice(0, colon + 1).toLowerCase();
  for (const protocols of allowedMarkdownProtocols.values()) {
    if (protocols.has(scheme)) return true;
  }
  return false;
}

export function resolvePluginMarkdownLink(context: {
  readonly href: string;
  readonly text: string;
  readonly threadRef: ScopedThreadRef | null;
}): PluginMarkdownLinkMatch | ReactNode | null {
  for (const handler of markdownLinkHandlers.values()) {
    try {
      const result = handler(context);
      if (result !== null && result !== undefined) return result;
    } catch {
      // Ignore individual handler failures so chat markdown keeps rendering.
    }
  }
  return null;
}

const pluginAccessAtom = Atom.family((environmentId: EnvironmentId) =>
  connectionAtomRuntime
    .atom((get) => {
      const prepared = Option.getOrNull(
        get(environmentSession.preparedConnectionValueAtom(environmentId)),
      );
      if (prepared === null) return Effect.never;
      return resolveDeviceHubAccess({ prepared, hubBasePath: PLUGINS_HUB_BASE });
    })
    .pipe(Atom.setIdleTTL(60_000), Atom.withLabel(`plugin-hub-access:${environmentId}`)),
);

export async function readPluginAccess(
  environmentId: EnvironmentId,
  refresh = false,
): Promise<DeviceHubAccess | null> {
  const atom = pluginAccessAtom(environmentId);
  if (refresh) appAtomRegistry.refresh(atom);
  return Effect.runPromise(
    AtomRegistry.getResult(appAtomRegistry, atom, { suspendOnWaiting: true }).pipe(
      Effect.timeout("10 seconds"),
      Effect.orElseSucceed(() => null),
    ),
  );
}

export async function fetchPluginHost(
  environmentId: EnvironmentId,
  subPath: string,
  init: RequestInit = {},
): Promise<Response> {
  let access = await readPluginAccess(environmentId, false);
  if (!access) {
    throw new Error(`Environment ${environmentId} is not connected.`);
  }
  const buildUrl = (acc: DeviceHubAccess) =>
    withDeviceHubQuery(`${acc.httpBase.replace(/\/+$/, "")}${subPath.startsWith("/") ? subPath : `/${subPath}`}`, acc);
  const doFetch = (acc: DeviceHubAccess) =>
    fetch(buildUrl(acc), {
      ...init,
      credentials: acc.credentials ? "include" : "omit",
      headers: {
        ...(init.body && !(init.headers && "content-type" in Object.fromEntries(new Headers(init.headers).entries()))
          ? { "content-type": "application/json" }
          : {}),
        ...(init.headers ?? {}),
      },
    });
  let res = await doFetch(access);
  if (res.status === 401) {
    const fresh = await readPluginAccess(environmentId, true);
    if (fresh) {
      res = await doFetch(fresh);
    }
  }
  return res;
}

export async function fetchPluginBootstrap(
  environmentId: EnvironmentId,
): Promise<PluginBootstrapPayload | null> {
  const res = await fetchPluginHost(environmentId, "/_host/bootstrap", { method: "GET" });
  if (res.status === 404 || res.status === 501) return null;
  if (!res.ok) {
    throw new Error(`Failed to load plugins (${res.status}): ${await res.text()}`);
  }
  return (await res.json()) as PluginBootstrapPayload;
}

export async function fetchPluginBundle(
  environmentId: EnvironmentId,
  pluginId: string,
): Promise<PluginBundlePayload> {
  const res = await fetchPluginHost(
    environmentId,
    `/_host/bundle/${encodeURIComponent(pluginId)}`,
    { method: "GET" },
  );
  const text = await res.text();
  if (!res.ok) {
    throw new Error(text || `Failed to export plugin bundle (${res.status})`);
  }
  return JSON.parse(text) as PluginBundlePayload;
}

export async function uploadPluginBundle(
  targetEnvironmentId: EnvironmentId,
  bundle: PluginBundlePayload,
  options?: { readonly forceOverwriteSymlink?: boolean },
): Promise<PluginBootstrapPayload> {
  const res = await fetchPluginHost(targetEnvironmentId, "/_host/upload", {
    method: "POST",
    body: JSON.stringify({
      id: bundle.id,
      files: bundle.files,
      ...(options?.forceOverwriteSymlink ? { forceOverwriteSymlink: true } : {}),
    }),
  });
  const text = await res.text();
  if (res.status === 409) {
    let message = text || "目标环境插件为软链开发目录";
    try {
      const parsed = JSON.parse(text) as { error?: string };
      if (parsed.error) message = parsed.error;
    } catch {
      // keep raw text
    }
    throw new PluginUploadConflictError(message);
  }
  if (!res.ok) {
    throw new Error(text || `Failed to upload plugin bundle (${res.status})`);
  }
  return (text ? JSON.parse(text) : {}) as PluginBootstrapPayload;
}

export async function syncPluginToEnvironment(
  sourceEnvironmentId: EnvironmentId,
  targetEnvironmentId: EnvironmentId,
  pluginId: string,
  options?: { readonly forceOverwriteSymlink?: boolean },
): Promise<PluginBootstrapPayload> {
  const bundle = await fetchPluginBundle(sourceEnvironmentId, pluginId);
  return uploadPluginBundle(targetEnvironmentId, bundle, options);
}

export async function installPluginFromUrl(
  environmentId: EnvironmentId,
  input: {
    readonly url: string;
    readonly subdir?: string;
    readonly forceOverwriteSymlink?: boolean;
  },
): Promise<PluginBootstrapPayload & { readonly installedId?: string }> {
  const res = await fetchPluginHost(environmentId, "/_host/install-url", {
    method: "POST",
    body: JSON.stringify({
      url: input.url,
      ...(input.subdir ? { subdir: input.subdir } : {}),
      ...(input.forceOverwriteSymlink ? { forceOverwriteSymlink: true } : {}),
    }),
  });
  const text = await res.text();
  let parsed: { error?: string; isSymlink?: boolean; candidates?: string[] } | null = null;
  try {
    parsed = text ? (JSON.parse(text) as { error?: string; isSymlink?: boolean; candidates?: string[] }) : null;
  } catch {
    parsed = null;
  }
  if (res.status === 409 && parsed?.isSymlink) {
    throw new PluginUploadConflictError(parsed.error ?? "目标位置已存在软链开发目录");
  }
  if (!res.ok) {
    if (Array.isArray(parsed?.candidates) && parsed.candidates.length > 0) {
      throw new PluginInstallSubdirError(
        parsed.error ?? "该仓库包含多个插件，请选择子目录。",
        parsed.candidates,
      );
    }
    throw new Error(parsed?.error || text || `Failed to install from URL (${res.status})`);
  }
  return (parsed ?? {}) as PluginBootstrapPayload & { readonly installedId?: string };
}

export async function postPluginHostAction<T = PluginBootstrapPayload>(
  environmentId: EnvironmentId,
  action: "toggle" | "reload" | "config" | "install" | "uninstall",
  payload: Record<string, unknown>,
): Promise<T> {
  const res = await fetchPluginHost(environmentId, `/_host/${action}`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  const text = await res.text();
  if (!res.ok) {
    throw new Error(text || `Plugin action ${action} failed (${res.status})`);
  }
  return (text ? JSON.parse(text) : {}) as T;
}

function disposeLoadedPlugin(id: string): void {
  const loaded = loadedWebPlugins.get(id);
  if (!loaded) return;
  loadedWebPlugins.delete(id);
  for (const dispose of [...loaded.disposers].reverse()) {
    try {
      dispose();
    } catch {
      // Keep disposing remaining hooks.
    }
  }
}

const curatedModules: Readonly<Record<string, () => Promise<unknown>>> = {
  "state/environments": () => import("../state/environments"),
  "state/entities": () => import("../state/entities"),
  "state/threads": () => import("../state/threads"),
  "state/session": () => import("../state/session"),
  "rpc/atomRegistry": () => import("../rpc/atomRegistry"),
  "rightPanelStore": () => import("../rightPanelStore"),
  "@t3tools/client-runtime/state/deviceHubAccess": () =>
    import("@t3tools/client-runtime/state/deviceHubAccess"),
};

function makeWebPluginHost(
  entry: PluginStatusEntry,
  primaryEnvironmentId: EnvironmentId,
  disposers: Array<() => void>,
) {
  const pluginId = entry.manifest.id;
  const styleElements: HTMLStyleElement[] = [];
  disposers.push(() => {
    for (const el of styleElements) el.remove();
    for (const [key, panel] of [...registeredPanels.entries()]) {
      if (panel.pluginId === pluginId) registeredPanels.delete(key);
    }
    allowedMarkdownProtocols.delete(pluginId);
    markdownLinkHandlers.delete(pluginId);
    emitRuntimeChange();
  });

  const panelIdKey = (panelId: string) => `${pluginId}:${panelId}`;

  return {
    React,
    environmentId: primaryEnvironmentId,
    manifest: entry.manifest,
    config: entry.config,
    style(css: string) {
      const el = document.createElement("style");
      el.dataset.t3Plugin = pluginId;
      el.textContent = css;
      document.head.appendChild(el);
      styleElements.push(el);
    },
    onDispose(fn: () => void) {
      if (typeof fn === "function") disposers.push(fn);
    },
    toast: {
      success: (title: string, description?: string) =>
        toastManager.add({ type: "success", title, ...(description ? { description } : {}) }),
      error: (title: string, description?: string) =>
        toastManager.add({ type: "error", title, ...(description ? { description } : {}) }),
      info: (title: string, description?: string) =>
        toastManager.add({ type: "info", title, ...(description ? { description } : {}) }),
    },
    panels: {
      register(panels: readonly PluginPanelRegistration[]) {
        for (const panel of panels) {
          const fullId = panelIdKey(panel.id);
          registeredPanels.set(fullId, { ...panel, pluginId, fullId });
        }
        emitRuntimeChange();
      },
      open(
        threadRef: ScopedThreadRef,
        panelId: string,
        options?: { readonly proactiveKey?: string; readonly activateExisting?: boolean },
      ) {
        const panel = registeredPanels.get(panelIdKey(panelId));
        useRightPanelStore.getState().openPluginPanel(threadRef, {
          pluginId,
          panelId,
          title: panel?.title ?? panelId,
          ...(options?.proactiveKey !== undefined ? { proactiveKey: options.proactiveKey } : {}),
          ...(options?.activateExisting !== undefined
            ? { activateExisting: options.activateExisting }
            : {}),
        });
      },
      close(threadRef: ScopedThreadRef, panelId: string) {
        const surfaceId = `plugin:${pluginId}:${panelId}`;
        const store = useRightPanelStore.getState();
        const key = scopedThreadKey(threadRef);
        const current = store.byThreadKey[key];
        if (!current) return;
        const found = current.surfaces.find((s) => s.id === surfaceId);
        if (found) store.closeSurface(threadRef, found.id);
      },
    },
    markdown: {
      allowProtocols(protocols: readonly string[]) {
        const set = allowedMarkdownProtocols.get(pluginId) ?? new Set<string>();
        for (const raw of protocols) {
          const norm = raw.trim().toLowerCase();
          if (!norm) continue;
          set.add(norm.endsWith(":") ? norm : `${norm}:`);
        }
        allowedMarkdownProtocols.set(pluginId, set);
        emitRuntimeChange();
      },
      registerLinkHandler(handler: PluginMarkdownLinkHandler) {
        markdownLinkHandlers.set(pluginId, handler);
        emitRuntimeChange();
        return () => {
          if (markdownLinkHandlers.get(pluginId) === handler) {
            markdownLinkHandlers.delete(pluginId);
            emitRuntimeChange();
          }
        };
      },
    },
    threads: {
      registerActivityResolver(resolver: PluginThreadActivityResolver) {
        const unreg = registerPluginThreadActivityResolver(pluginId, resolver);
        disposers.push(unreg);
        return unreg;
      },
      notifyActivityChanged() {
        notifyPluginThreadActivityChanged();
      },
      getAllShells() {
        return appAtomRegistry.get(environmentThreadShells.threadShellsAtom);
      },
      subscribeShells(listener: (shells: ReturnType<typeof appAtomRegistry.get>) => void) {
        const cancel = appAtomRegistry.subscribe(
          environmentThreadShells.threadShellsAtom,
          (value) => listener(value as never),
          { immediate: true },
        );
        disposers.push(cancel);
        return cancel;
      },
      getLastVisitedAt(threadRef: ScopedThreadRef): string | null {
        const dt = appAtomRegistry.get(environmentThreadDetails.lastVisitedAtAtom(threadRef));
        return dt !== null ? DateTime.formatIso(dt) : null;
      },
      async unsettle(threadRef: ScopedThreadRef): Promise<boolean> {
        try {
          const result = await runAtomCommand(
            appAtomRegistry,
            threadEnvironment.unsettle,
            {
              environmentId: threadRef.environmentId,
              input: { threadId: threadRef.threadId, reason: "user" },
            },
            {
              label: threadEnvironment.unsettle.label,
              reportFailure: false,
              reportDefect: false,
            },
          );
          return AsyncResult.isSuccess(result);
        } catch {
          return false;
        }
      },
    },
    rightPanel: {
      openThread(parentThreadRef: ScopedThreadRef, childThreadId: string) {
        useRightPanelStore.getState().openThread(parentThreadRef, ThreadId.make(childThreadId));
      },
      openFile(threadRef: ScopedThreadRef, relativePath: string, revealLine?: number) {
        useRightPanelStore.getState().openFile(threadRef, relativePath, revealLine);
      },
      focusMainComposer() {
        const editor = document.querySelector<HTMLElement>(
          '[data-workspace-area="chat"] [contenteditable="true"], [data-slot="composer-editor"] [contenteditable="true"]',
        );
        editor?.focus();
      },
    },
    modules: {
      ids: () => Object.keys(curatedModules),
      async load<Module = Record<string, unknown>>(id: string): Promise<Module> {
        const loader = curatedModules[id];
        if (!loader) throw new Error(`Unknown host module: ${id}`);
        return (await loader()) as Module;
      },
    },
    http: {
      resolveAccess: (environmentId: EnvironmentId, refresh = false) =>
        readPluginAccess(environmentId, refresh),
      buildUrl: (access: DeviceHubAccess, subPath: string) =>
        withDeviceHubQuery(
          `${access.httpBase.replace(/\/+$/, "")}/${encodeURIComponent(pluginId)}${subPath.startsWith("/") ? subPath : `/${subPath}`}`,
          access,
        ),
      fetch: (environmentId: EnvironmentId, subPath: string, init?: RequestInit) =>
        fetchPluginHost(
          environmentId,
          `/${encodeURIComponent(pluginId)}${subPath.startsWith("/") ? subPath : `/${subPath}`}`,
          init,
        ),
    },
    async invoke(
      method: string,
      input?: unknown,
      options?: { readonly environmentId?: EnvironmentId },
    ): Promise<unknown> {
      const targetEnv = options?.environmentId ?? primaryEnvironmentId;
      const res = await fetchPluginHost(targetEnv, `/${encodeURIComponent(pluginId)}/_invoke`, {
        method: "POST",
        body: JSON.stringify({ method, input }),
      });
      if (!res.ok) {
        throw new Error(`Plugin invoke ${pluginId}.${method} failed (${res.status}): ${await res.text()}`);
      }
      const data = (await res.json()) as { output: unknown };
      return data.output;
    },
  };
}

export async function syncLocalWebPlugins(options?: { forceReload?: boolean }): Promise<void> {
  const run = async () => {
    const primaryEnvId = appAtomRegistry.get(primaryEnvironmentIdAtom);
    if (!primaryEnvId) return;
    let bootstrap: PluginBootstrapPayload | null;
    try {
      bootstrap = await fetchPluginBootstrap(primaryEnvId);
    } catch {
      return;
    }
    if (!bootstrap) return;

    const activeIds = new Set<string>();
    for (const entry of bootstrap.plugins) {
      const id = entry.manifest.id;
      if (!entry.enabled || !entry.hasWebEntry || !entry.webEntryUrl) {
        disposeLoadedPlugin(id);
        clientWebErrors.delete(id);
        continue;
      }
      activeIds.add(id);
      const existing = loadedWebPlugins.get(id);
      if (!options?.forceReload && existing && existing.revision === entry.revision) {
        continue;
      }
      disposeLoadedPlugin(id);
      clientWebErrors.delete(id);
      try {
        const access = await readPluginAccess(primaryEnvId, false);
        if (!access) continue;
        const entrySubPath = entry.webEntryUrl.startsWith(`${PLUGINS_HUB_BASE}/`)
          ? entry.webEntryUrl.slice(PLUGINS_HUB_BASE.length)
          : `/_host/entry/${encodeURIComponent(id)}`;
        const entryBase = `${access.httpBase.replace(/\/+$/, "")}${entrySubPath}?rev=${entry.revision}&t=${Date.now()}`;
        const moduleUrl = withDeviceHubQuery(entryBase, access);
        const mod = (await import(/* @vite-ignore */ moduleUrl)) as Record<string, unknown>;
        const activateFn =
          typeof mod.activate === "function"
            ? mod.activate
            : typeof (mod.default as { activate?: unknown } | undefined)?.activate === "function"
              ? (mod.default as { activate: (...args: unknown[]) => unknown }).activate
              : typeof mod.default === "function"
                ? mod.default
                : null;
        if (!activateFn) {
          throw new Error(`Web entry ${entry.manifest.entries?.web} does not export activate(host).`);
        }
        const disposers: Array<() => void> = [];
        const host = makeWebPluginHost(entry, primaryEnvId, disposers);
        const maybeDispose = await activateFn(host);
        if (typeof maybeDispose === "function") {
          disposers.push(maybeDispose as () => void);
        }
        loadedWebPlugins.set(id, { id, revision: entry.revision, disposers });
      } catch (err) {
        clientWebErrors.set(id, err instanceof Error ? `${err.message}\n${err.stack ?? ""}` : String(err));
      }
    }

    for (const id of [...loadedWebPlugins.keys()]) {
      if (!activeIds.has(id)) {
        disposeLoadedPlugin(id);
        clientWebErrors.delete(id);
      }
    }
    emitRuntimeChange();
    void autoSyncHybridPluginsToRemotes({
      forceCheck: Boolean(options?.forceReload),
      primaryBootstrap: bootstrap,
    });
  };

  syncChain = syncChain.then(run, run);
  return syncChain;
}

export function startPluginRuntime(): void {
  if (runtimeStarted) return;
  runtimeStarted = true;
  (window as unknown as { __T3_PLUGIN_RUNTIME__?: unknown }).__T3_PLUGIN_RUNTIME__ = {
    sync: syncLocalWebPlugins,
    autoSyncRemotes: autoSyncHybridPluginsToRemotes,
    getRegisteredPluginPanels,
  };
  let syncedEnvId: EnvironmentId | null = null;
  appAtomRegistry.subscribe(
    primaryEnvironmentIdAtom,
    (envId) => {
      if (envId && envId !== syncedEnvId) {
        syncedEnvId = envId;
        void syncLocalWebPlugins();
      }
    },
    { immediate: true },
  );
  const knownConnectedRemotes = new Set<EnvironmentId>();
  appAtomRegistry.subscribe(
    environmentPresentations.presentationsAtom,
    (presentations) => {
      const primaryEnvId = appAtomRegistry.get(primaryEnvironmentIdAtom);
      const currentConnected = new Set<EnvironmentId>();
      const newlyConnected: EnvironmentId[] = [];
      for (const [envId, presentation] of presentations.entries()) {
        if (envId === primaryEnvId) continue;
        if (presentation.connection.phase === "connected") {
          currentConnected.add(envId);
          if (!knownConnectedRemotes.has(envId)) {
            newlyConnected.push(envId);
          }
        }
      }
      knownConnectedRemotes.clear();
      for (const envId of currentConnected) knownConnectedRemotes.add(envId);
      for (const envId of newlyConnected) {
        void autoSyncHybridPluginsToRemotes({ targetEnvironmentId: envId, forceCheck: true });
      }
    },
    { immediate: true },
  );
  // Retry briefly until the local server connection finishes handshaking.
  let attempts = 0;
  const timer = window.setInterval(() => {
    attempts += 1;
    if (loadedWebPlugins.size > 0 || attempts >= 15) {
      window.clearInterval(timer);
      return;
    }
    void syncLocalWebPlugins();
  }, 1500);
}
'''

_PLUGINS_SETTINGS_PANEL_TSX = r'''// @t3-plugin-loader-patched
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BlocksIcon,
  ChevronDownIcon,
  CloudDownloadIcon,
  FolderOpenIcon,
  PlusIcon,
  RefreshCwIcon,
} from "lucide-react";

import { cn } from "../../lib/utils";
import { useEnvironments, usePrimaryEnvironmentId } from "../../state/environments";
import {
  PluginInstallSubdirError,
  PluginUploadConflictError,
  clearAutoSyncSymlinkSkipped,
  fetchPluginBootstrap,
  getClientWebError,
  installPluginFromUrl,
  isAutoSyncSymlinkSkipped,
  postPluginHostAction,
  setAutoSyncHybridPlugins,
  syncLocalWebPlugins,
  syncPluginToEnvironment,
  uploadPluginBundle,
  useAutoSyncHybridPlugins,
  usePluginAutoSyncVersion,
  usePluginRuntimeVersion,
  type PluginBootstrapPayload,
  type PluginBundleFile,
  type PluginStatusEntry,
} from "../../plugins/pluginRuntime";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Switch } from "../ui/switch";
import { toastManager } from "../ui/toast";
import { SettingsGroup } from "./SettingsGroup";
import { useSettingsScope } from "./SettingsScopeContext";
import { SettingsPageContainer, SettingsRow, SettingsSection } from "./settingsLayout";

interface RemotePluginSnapshot {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly online: boolean;
  readonly supported: boolean;
  readonly loading: boolean;
  readonly error: string | null;
  readonly pluginsById: ReadonlyMap<string, PluginStatusEntry>;
}

function resolvePluginKindMeta(entry: PluginStatusEntry): {
  readonly label: string;
  readonly shortLabel: string;
  readonly needsRemoteSync: boolean;
} {
  if (entry.hasWebEntry && entry.hasServerEntry) {
    return {
      label: "双端 (UI + 服务端)",
      shortLabel: "双端",
      needsRemoteSync: true,
    };
  }
  if (entry.hasServerEntry) {
    return {
      label: "仅服务端",
      shortLabel: "仅服务端",
      needsRemoteSync: true,
    };
  }
  return {
    label: "仅前端 (UI)",
    shortLabel: "仅前端",
    needsRemoteSync: false,
  };
}

function isRemotePluginOutOfSync(
  entry: PluginStatusEntry,
  remoteEntry: PluginStatusEntry | null,
): boolean {
  if (!remoteEntry) return true;
  if (entry.contentHash && remoteEntry.contentHash && entry.contentHash !== remoteEntry.contentHash) {
    return true;
  }
  return entry.manifest.version !== remoteEntry.manifest.version;
}

function compactSymlinkTail(symlinkTarget: string): string {
  const parts = symlinkTarget.replaceAll("\\", "/").split("/").filter(Boolean);
  return parts.length > 2 ? parts.slice(-2).join("/") : symlinkTarget;
}

function PluginDetailPane(props: {
  readonly entry: PluginStatusEntry;
  readonly isPrimary: boolean;
  readonly busy: boolean;
  readonly onReload: () => void;
  readonly onUninstall: () => void;
  readonly onSaveConfig: (config: Record<string, unknown>, fieldLabel?: string) => void;
}) {
  const { entry } = props;
  const webError = props.isPrimary ? getClientWebError(entry.manifest.id) : null;
  const combinedError = entry.error ?? webError;
  const kindMeta = resolvePluginKindMeta(entry);
  const [draftConfig, setDraftConfig] = useState<Record<string, unknown>>(entry.config);

  useEffect(() => {
    setDraftConfig(entry.config);
  }, [entry.config, entry.revision, entry.manifest.id]);

  const statusBadge = combinedError ? (
    <Badge variant="error" size="sm">
      报错
    </Badge>
  ) : entry.enabled ? (
    <Badge variant="success" size="sm">
      运行中
    </Badge>
  ) : (
    <Badge variant="secondary" size="sm">
      已停用
    </Badge>
  );

  const commitFieldIfChanged = (key: string, nextValue: unknown, label: string) => {
    const savedValue = entry.config[key];
    if (Object.is(savedValue, nextValue)) return;
    const nextConfig = { ...draftConfig, [key]: nextValue };
    setDraftConfig(nextConfig);
    props.onSaveConfig(nextConfig, label);
  };

  return (
    <div className="flex min-w-0 flex-col divide-y divide-border/50">
      <div className="flex items-center justify-between gap-3 px-4 py-3.5 sm:px-5">
        <div className="flex min-w-0 items-baseline gap-2">
          <h3 className="truncate text-sm font-semibold text-foreground">{entry.manifest.name}</h3>
          <span className="shrink-0 font-mono text-xs text-muted-foreground">
            v{entry.manifest.version}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <Button size="xs" variant="outline" disabled={props.busy} onClick={props.onReload}>
            重载
          </Button>
          <Button
            size="xs"
            variant="ghost-destructive"
            disabled={props.busy}
            onClick={props.onUninstall}
          >
            卸载
          </Button>
        </div>
      </div>

      <div className="space-y-3 px-4 py-3.5 sm:px-5">
        {entry.manifest.description ? (
          <p className="text-xs leading-relaxed text-muted-foreground">
            {entry.manifest.description}
          </p>
        ) : null}

        <div className="space-y-2 text-xs">
          <div className="flex items-center justify-between gap-4">
            <span className="shrink-0 text-muted-foreground">状态</span>
            <span>{statusBadge}</span>
          </div>
          <div className="flex items-center justify-between gap-4">
            <span className="shrink-0 text-muted-foreground">插件 ID</span>
            <span className="truncate font-mono text-foreground">{entry.manifest.id}</span>
          </div>
          <div className="flex items-center justify-between gap-4">
            <span className="shrink-0 text-muted-foreground">类型</span>
            <Badge variant={kindMeta.needsRemoteSync ? "info" : "outline"} size="sm">
              {kindMeta.label}
            </Badge>
          </div>
          <div className="flex items-center justify-between gap-4">
            <span className="shrink-0 text-muted-foreground">安装方式</span>
            {entry.installKind === "symlink" && entry.symlinkTarget ? (
              <span
                className="min-w-0 truncate text-right text-foreground"
                title={entry.symlinkTarget}
              >
                软链开发{" "}
                <span className="font-mono text-[11px] text-muted-foreground">
                  → {compactSymlinkTail(entry.symlinkTarget)}
                </span>
              </span>
            ) : (
              <span className="text-foreground">复制安装（独立副本）</span>
            )}
          </div>
        </div>

        {combinedError ? (
          <details className="rounded-md border border-destructive/40 bg-destructive/5 p-2.5 text-xs">
            <summary className="cursor-pointer font-medium text-destructive">查看错误详情</summary>
            <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap font-mono text-[11px]">
              {combinedError}
            </pre>
          </details>
        ) : null}
      </div>

      <div className="space-y-2 px-4 py-3.5 sm:px-5">
        <div className="text-[11px] font-semibold tracking-wide text-muted-foreground">配置项</div>
        {entry.manifest.configSchema && entry.manifest.configSchema.length > 0 ? (
          <div className="divide-y divide-border/40">
            {entry.manifest.configSchema.map((field) => {
              const label = field.label ?? field.key;
              const value = draftConfig[field.key] ?? field.default;
              return (
                <div
                  key={field.key}
                  className="flex items-center justify-between gap-4 py-2.5 first:pt-1 last:pb-0 text-xs"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="font-medium text-foreground">{label}</div>
                    {field.description ? (
                      <div className="text-[11.5px] leading-snug text-muted-foreground">
                        {field.description}
                      </div>
                    ) : null}
                  </div>
                  {field.type === "boolean" ? (
                    <Switch
                      size="sm"
                      checked={Boolean(value)}
                      disabled={props.busy}
                      onCheckedChange={(checked) => {
                        const nextVal = Boolean(checked);
                        const nextConfig = { ...draftConfig, [field.key]: nextVal };
                        setDraftConfig(nextConfig);
                        props.onSaveConfig(nextConfig, label);
                      }}
                    />
                  ) : (
                    <Input
                      className="h-8 w-36 text-xs sm:h-7"
                      type={field.type === "number" ? "number" : "text"}
                      disabled={props.busy}
                      value={value === undefined ? "" : String(value)}
                      onChange={(event) => {
                        const raw = event.target.value;
                        setDraftConfig((prev) => ({
                          ...prev,
                          [field.key]: field.type === "number" ? (raw === "" ? "" : Number(raw)) : raw,
                        }));
                      }}
                      onBlur={(event) => {
                        const raw = event.target.value;
                        const parsed =
                          field.type === "number"
                            ? raw.trim() === ""
                              ? (field.default ?? 0)
                              : Number(raw)
                            : raw;
                        if (field.type === "number" && Number.isNaN(parsed)) return;
                        commitFieldIfChanged(field.key, parsed, label);
                      }}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") {
                          event.currentTarget.blur();
                        }
                      }}
                    />
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="py-1 text-xs text-muted-foreground">此插件暂无可配置项。</div>
        )}
      </div>
    </div>
  );
}

function RemoteSyncPill(props: {
  readonly entry: PluginStatusEntry;
  readonly remote: RemotePluginSnapshot;
  readonly isHybridGroup: boolean;
  readonly autoSyncHybrid: boolean;
  readonly busy: boolean;
  readonly syncingKey: string | null;
  readonly onSync: (targetEnvId: EnvironmentId, targetLabel: string) => void;
}) {
  const { entry, remote, isHybridGroup, autoSyncHybrid } = props;
  const syncKey = `${entry.manifest.id}:${remote.environmentId}`;
  const isSyncing = props.syncingKey === syncKey;
  const remoteEntry = remote.pluginsById.get(entry.manifest.id) ?? null;

  if (!remote.online) {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-lg border border-border/70 bg-background/60 px-2.5 py-1 text-xs opacity-60">
        <span className="size-1.5 shrink-0 rounded-full bg-muted-foreground/70" />
        <span className="font-mono">{remote.label}</span>
        <span className="text-muted-foreground">离线</span>
      </span>
    );
  }

  if (remote.loading) {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-lg border border-border/70 bg-background/60 px-2.5 py-1 text-xs">
        <span className="size-1.5 shrink-0 rounded-full bg-muted-foreground/70" />
        <span className="font-mono">{remote.label}</span>
        <span className="text-muted-foreground">检测中…</span>
      </span>
    );
  }

  if (!remote.supported) {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-lg border border-border/70 bg-background/60 px-2.5 py-1 text-xs">
        <span className="size-1.5 shrink-0 rounded-full bg-muted-foreground/70" />
        <span className="font-mono">{remote.label}</span>
        <span className="text-muted-foreground">未装宿主</span>
      </span>
    );
  }

  if (remote.error) {
    return (
      <span
        className="inline-flex items-center gap-1.5 rounded-lg border border-destructive/40 bg-destructive/5 px-2.5 py-1 text-xs"
        title={remote.error}
      >
        <span className="size-1.5 shrink-0 rounded-full bg-destructive" />
        <span className="font-mono">{remote.label}</span>
        <span className="text-destructive">连接异常</span>
      </span>
    );
  }

  const outOfSync = isRemotePluginOutOfSync(entry, remoteEntry);
  const remoteIsSymlink = remoteEntry?.installKind === "symlink";
  const skippedByAutoSync =
    isHybridGroup &&
    remoteIsSymlink &&
    (isAutoSyncSymlinkSkipped(entry.manifest.id, remote.environmentId) ||
      (autoSyncHybrid && outOfSync));

  let dotClass = "bg-muted-foreground/70";
  let statusText = "未安装";
  let statusTextClass = "text-muted-foreground";
  let actionLabel = "同步";
  let actionVariant: "default" | "outline" | "ghost-muted" = isHybridGroup ? "default" : "outline";

  if (!remoteEntry) {
    dotClass = "bg-muted-foreground/70";
    statusText = "未安装";
    statusTextClass = "text-muted-foreground";
    actionLabel = "同步";
    actionVariant = isHybridGroup ? "default" : "outline";
  } else if (skippedByAutoSync) {
    dotClass = "bg-warning";
    statusText = "软链已跳过";
    statusTextClass = "text-warning-foreground";
    actionLabel = "覆盖";
    actionVariant = "outline";
  } else if (outOfSync) {
    dotClass = "bg-warning";
    statusText = remoteIsSymlink ? "有更新 (软链)" : "有更新";
    statusTextClass = "text-warning-foreground";
    actionLabel = remoteIsSymlink ? "覆盖" : "更新";
    actionVariant = isHybridGroup && !remoteIsSymlink ? "default" : "outline";
  } else {
    dotClass = "bg-success";
    statusText = remoteIsSymlink ? "已同步 (软链)" : "已同步";
    statusTextClass = "text-success-foreground";
    actionLabel = "重推";
    actionVariant = "ghost-muted";
  }

  return (
    <span className="inline-flex items-center gap-1.5 rounded-lg border border-border/70 bg-background/70 py-1 pr-1.5 pl-2.5 text-xs">
      <span className={cn("size-1.5 shrink-0 rounded-full", dotClass)} />
      <span className="font-mono text-foreground">{remote.label}</span>
      <span className={statusTextClass}>{statusText}</span>
      <Button
        size="xs"
        variant={actionVariant}
        disabled={props.busy || isSyncing}
        onClick={() => props.onSync(remote.environmentId, remote.label)}
      >
        {isSyncing ? "同步中…" : actionLabel}
      </Button>
    </span>
  );
}

export function PluginsSettingsPanel() {
  usePluginRuntimeVersion();
  const autoSyncVersion = usePluginAutoSyncVersion();
  const autoSyncHybrid = useAutoSyncHybridPlugins();
  const primaryEnvironmentId = usePrimaryEnvironmentId();
  const { environments: allEnvironments } = useEnvironments();
  const { environment } = useSettingsScope();
  const targetEnvironmentId = environment?.environmentId ?? primaryEnvironmentId;
  const isPrimary = targetEnvironmentId !== null && targetEnvironmentId === primaryEnvironmentId;

  const remoteEnvironments = useMemo(
    () => allEnvironments.filter((env) => env.environmentId !== primaryEnvironmentId),
    [allEnvironments, primaryEnvironmentId],
  );

  const remoteEnvKey = useMemo(
    () =>
      remoteEnvironments
        .map((env) => `${env.environmentId}:${env.connection.phase}:${env.label}`)
        .join("|"),
    [remoteEnvironments],
  );

  const [data, setData] = useState<PluginBootstrapPayload | null>(null);
  const [unsupported, setUnsupported] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [bulkSyncing, setBulkSyncing] = useState(false);
  const [syncingKey, setSyncingKey] = useState<string | null>(null);
  const [selectedPluginId, setSelectedPluginId] = useState<string | null>(null);
  const [remoteSnapshots, setRemoteSnapshots] = useState<readonly RemotePluginSnapshot[]>([]);
  const [addMode, setAddMode] = useState<"local" | "url">("local");
  const [sourcePath, setSourcePath] = useState("");
  const [installMode, setInstallMode] = useState<"symlink" | "copy">("symlink");
  const [remoteUrl, setRemoteUrl] = useState("");
  const [remoteSubdir, setRemoteSubdir] = useState("");
  const [subdirCandidates, setSubdirCandidates] = useState<readonly string[]>([]);
  const folderUploadInputRef = useRef<HTMLInputElement | null>(null);

  const plugins = data?.plugins ?? [];
  const selectedPlugin = useMemo(
    () => plugins.find((entry) => entry.manifest.id === selectedPluginId) ?? plugins[0] ?? null,
    [plugins, selectedPluginId],
  );

  const hybridPlugins = useMemo(
    () => plugins.filter((entry) => entry.hasServerEntry),
    [plugins],
  );
  const uiPlugins = useMemo(
    () => plugins.filter((entry) => !entry.hasServerEntry),
    [plugins],
  );

  const hasOnlineSupportedRemote = useMemo(
    () => remoteSnapshots.some((snap) => snap.online && snap.supported && !snap.error),
    [remoteSnapshots],
  );

  const canPickLocalFolder =
    isPrimary &&
    typeof window !== "undefined" &&
    typeof window.desktopBridge?.pickFolder === "function";

  const refreshRemotes = useCallback(async () => {
    if (!isPrimary || remoteEnvironments.length === 0) {
      setRemoteSnapshots([]);
      return;
    }
    setRemoteSnapshots((prev) => {
      const prevById = new Map(prev.map((snap) => [snap.environmentId, snap]));
      return remoteEnvironments.map((env) => {
        const online = env.connection.phase === "connected";
        const existing = prevById.get(env.environmentId);
        if (!online) {
          return {
            environmentId: env.environmentId,
            label: env.label,
            online: false,
            supported: false,
            loading: false,
            error: null,
            pluginsById: new Map(),
          };
        }
        return {
          environmentId: env.environmentId,
          label: env.label,
          online: true,
          supported: existing?.supported ?? true,
          loading: true,
          error: null,
          pluginsById: existing?.pluginsById ?? new Map(),
        };
      });
    });

    const results = await Promise.all(
      remoteEnvironments.map(async (env): Promise<RemotePluginSnapshot> => {
        if (env.connection.phase !== "connected") {
          return {
            environmentId: env.environmentId,
            label: env.label,
            online: false,
            supported: false,
            loading: false,
            error: null,
            pluginsById: new Map(),
          };
        }
        try {
          const payload = await fetchPluginBootstrap(env.environmentId);
          if (payload === null) {
            return {
              environmentId: env.environmentId,
              label: env.label,
              online: true,
              supported: false,
              loading: false,
              error: null,
              pluginsById: new Map(),
            };
          }
          return {
            environmentId: env.environmentId,
            label: env.label,
            online: true,
            supported: true,
            loading: false,
            error: null,
            pluginsById: new Map(payload.plugins.map((p) => [p.manifest.id, p])),
          };
        } catch (err) {
          return {
            environmentId: env.environmentId,
            label: env.label,
            online: true,
            supported: true,
            loading: false,
            error: err instanceof Error ? err.message : String(err),
            pluginsById: new Map(),
          };
        }
      }),
    );
    setRemoteSnapshots(results);
  }, [isPrimary, remoteEnvironments]);

  const refresh = useCallback(async () => {
    if (!targetEnvironmentId) return;
    setLoading(true);
    setError(null);
    setUnsupported(false);
    try {
      const payload = await fetchPluginBootstrap(targetEnvironmentId);
      if (payload === null) {
        setUnsupported(true);
        setData(null);
      } else {
        setData(payload);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [targetEnvironmentId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    void refreshRemotes();
  }, [refreshRemotes, remoteEnvKey, autoSyncVersion]);

  const handlePickFolder = async () => {
    if (canPickLocalFolder) {
      const picked = await window.desktopBridge
        ?.pickFolder(sourcePath.trim() ? { initialPath: sourcePath.trim() } : undefined)
        .catch(() => null);
      if (typeof picked === "string" && picked.trim().length > 0) {
        setSourcePath(picked.trim());
      }
      return;
    }
    folderUploadInputRef.current?.click();
  };

  const handleBrowserFolderSelected = async (fileList: FileList | null) => {
    if (!targetEnvironmentId || !fileList || fileList.length === 0) return;
    setBusy(true);
    try {
      const skipSegs = new Set([".git", "node_modules", ".cache", ".DS_Store", "tests", "__tests__"]);
      const entries: PluginBundleFile[] = [];
      let manifestId = "";
      let manifestVersion = "0.0.0";
      let totalBytes = 0;

      for (const file of Array.from(fileList)) {
        const rawRel = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
        const parts = rawRel.replaceAll("\\", "/").split("/").filter(Boolean);
        const relParts = parts.length > 1 ? parts.slice(1) : parts;
        if (relParts.length === 0) continue;
        if (relParts.some((seg) => skipSegs.has(seg) || (seg.startsWith(".") && seg !== ".well-known"))) {
          continue;
        }
        const relPath = relParts.join("/");
        const buf = new Uint8Array(await file.arrayBuffer());
        totalBytes += buf.byteLength;
        if (relPath === "plugin.json") {
          const parsed = JSON.parse(new TextDecoder().decode(buf)) as { id?: string; version?: string };
          manifestId = typeof parsed.id === "string" ? parsed.id.trim() : "";
          manifestVersion = typeof parsed.version === "string" ? parsed.version.trim() : "0.0.0";
        }
        let binary = "";
        for (let i = 0; i < buf.byteLength; i += 0x8000) {
          binary += String.fromCharCode(...buf.subarray(i, i + 0x8000));
        }
        entries.push({ path: relPath, base64: btoa(binary) });
      }

      if (!manifestId) {
        throw new Error("所选文件夹根目录下未找到包含合法 id 的 plugin.json。");
      }
      const bundle = {
        id: manifestId,
        version: manifestVersion,
        contentHash: "",
        totalBytes,
        files: entries,
      };
      let next: PluginBootstrapPayload;
      try {
        next = await uploadPluginBundle(targetEnvironmentId, bundle);
      } catch (err) {
        if (err instanceof PluginUploadConflictError) {
          const ok = window.confirm(
            `目标环境已存在同名软链开发插件 (${manifestId})。\n确定覆盖并转为普通目录吗？`,
          );
          if (!ok) return;
          next = await uploadPluginBundle(targetEnvironmentId, bundle, {
            forceOverwriteSymlink: true,
          });
        } else {
          throw err;
        }
      }
      setData(next);
      setSelectedPluginId(manifestId);
      if (isPrimary) {
        await syncLocalWebPlugins({ forceReload: true });
        void refreshRemotes();
      }
      toastManager.add({ type: "success", title: `已上传并安装 ${manifestId}` });
    } catch (err) {
      toastManager.add({
        type: "error",
        title: "上传本地目录失败",
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusy(false);
      if (folderUploadInputRef.current) folderUploadInputRef.current.value = "";
    }
  };

  const handleInstallFromUrl = async (overrideSubdir?: string) => {
    if (!targetEnvironmentId) return;
    const url = remoteUrl.trim();
    const subdir = (overrideSubdir ?? remoteSubdir).trim();
    if (!url) return;
    setBusy(true);
    setSubdirCandidates([]);
    try {
      let next: PluginBootstrapPayload & { readonly installedId?: string };
      try {
        next = await installPluginFromUrl(targetEnvironmentId, {
          url,
          ...(subdir ? { subdir } : {}),
        });
      } catch (err) {
        if (err instanceof PluginUploadConflictError) {
          const ok = window.confirm(
            "目标位置已存在同名软链开发目录。\n确定要从该链接下载并覆盖吗？",
          );
          if (!ok) return;
          next = await installPluginFromUrl(targetEnvironmentId, {
            url,
            ...(subdir ? { subdir } : {}),
            forceOverwriteSymlink: true,
          });
        } else {
          throw err;
        }
      }
      setData(next);
      if (next.installedId) setSelectedPluginId(next.installedId);
      setRemoteUrl("");
      setRemoteSubdir("");
      if (isPrimary) {
        await syncLocalWebPlugins({ forceReload: true });
        void refreshRemotes();
      }
      toastManager.add({
        type: "success",
        title: next.installedId ? `已安装 ${next.installedId}` : "已从链接安装插件",
      });
    } catch (err) {
      if (err instanceof PluginInstallSubdirError) {
        setSubdirCandidates(err.candidates);
        toastManager.add({
          type: "info",
          title: "检测到多插件仓库",
          description: "请在下方点击要安装的子目录。",
        });
      } else {
        toastManager.add({
          type: "error",
          title: "从链接安装失败",
          description: err instanceof Error ? err.message : String(err),
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const runAction = async (
    action: "toggle" | "reload" | "config" | "install" | "uninstall",
    payload: Record<string, unknown>,
    successTitle: string,
    forceReloadWeb = false,
  ) => {
    if (!targetEnvironmentId) return;
    setBusy(true);
    try {
      const prevIds = new Set((data?.plugins ?? []).map((p) => p.manifest.id));
      const next = await postPluginHostAction(targetEnvironmentId, action, payload);
      setData(next);
      if (action === "install") {
        setSourcePath("");
        const newlyAdded = next.plugins.find((p) => !prevIds.has(p.manifest.id));
        if (newlyAdded) setSelectedPluginId(newlyAdded.manifest.id);
      }
      if (isPrimary) {
        await syncLocalWebPlugins({ forceReload: forceReloadWeb });
        void refreshRemotes();
      }
      toastManager.add({ type: "success", title: successTitle });
    } catch (err) {
      toastManager.add({
        type: "error",
        title: "插件操作失败",
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusy(false);
    }
  };

  const handleSyncToRemote = async (
    pluginId: string,
    pluginName: string,
    targetEnvId: EnvironmentId,
    targetLabel: string,
  ) => {
    if (!primaryEnvironmentId) return;
    const key = `${pluginId}:${targetEnvId}`;
    setSyncingKey(key);
    try {
      let nextRemote: PluginBootstrapPayload;
      try {
        nextRemote = await syncPluginToEnvironment(primaryEnvironmentId, targetEnvId, pluginId);
      } catch (err) {
        if (err instanceof PluginUploadConflictError) {
          const confirmed = window.confirm(
            `${targetLabel} 上的「${pluginName}」是软链开发目录。\n确定要用本机副本覆盖并转为普通目录吗？`,
          );
          if (!confirmed) return;
          nextRemote = await syncPluginToEnvironment(primaryEnvironmentId, targetEnvId, pluginId, {
            forceOverwriteSymlink: true,
          });
        } else {
          throw err;
        }
      }
      clearAutoSyncSymlinkSkipped(pluginId, targetEnvId);
      setRemoteSnapshots((prev) =>
        prev.map((snap) =>
          snap.environmentId === targetEnvId
            ? {
                ...snap,
                online: true,
                supported: true,
                loading: false,
                error: null,
                pluginsById: new Map(nextRemote.plugins.map((p) => [p.manifest.id, p])),
              }
            : snap,
        ),
      );
      toastManager.add({
        type: "success",
        title: `已同步 ${pluginName} 到 ${targetLabel}`,
      });
    } catch (err) {
      toastManager.add({
        type: "error",
        title: `同步到 ${targetLabel} 失败`,
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setSyncingKey(null);
    }
  };

  const handleSyncAllHybridToOnlineRemotes = async () => {
    if (!primaryEnvironmentId) return;
    const targets = remoteSnapshots.filter((snap) => snap.online && snap.supported && !snap.error);
    if (targets.length === 0 || hybridPlugins.length === 0) return;

    setBulkSyncing(true);
    let syncedCount = 0;
    let skippedSymlinks = 0;
    let failedCount = 0;
    const updatedByEnv = new Map<EnvironmentId, PluginBootstrapPayload>();

    try {
      for (const remote of targets) {
        for (const entry of hybridPlugins) {
          const remoteEntry = remote.pluginsById.get(entry.manifest.id) ?? null;
          if (!isRemotePluginOutOfSync(entry, remoteEntry)) continue;
          if (remoteEntry?.installKind === "symlink") {
            skippedSymlinks += 1;
            continue;
          }
          try {
            const nextRemote = await syncPluginToEnvironment(
              primaryEnvironmentId,
              remote.environmentId,
              entry.manifest.id,
            );
            clearAutoSyncSymlinkSkipped(entry.manifest.id, remote.environmentId);
            updatedByEnv.set(remote.environmentId, nextRemote);
            syncedCount += 1;
          } catch (err) {
            if (err instanceof PluginUploadConflictError) {
              skippedSymlinks += 1;
            } else {
              failedCount += 1;
            }
          }
        }
      }

      if (updatedByEnv.size > 0) {
        setRemoteSnapshots((prev) =>
          prev.map((snap) => {
            const payload = updatedByEnv.get(snap.environmentId);
            return payload
              ? {
                  ...snap,
                  online: true,
                  supported: true,
                  loading: false,
                  error: null,
                  pluginsById: new Map(payload.plugins.map((p) => [p.manifest.id, p])),
                }
              : snap;
          }),
        );
      }

      if (syncedCount > 0) {
        const extra: string[] = [];
        if (skippedSymlinks > 0) extra.push(`跳过 ${skippedSymlinks} 项远端软链`);
        if (failedCount > 0) extra.push(`${failedCount} 项失败`);
        toastManager.add({
          type: failedCount > 0 ? "info" : "success",
          title: `已同步 ${syncedCount} 项双端插件到在线远端`,
          ...(extra.length > 0 ? { description: extra.join("，") } : {}),
        });
      } else if (skippedSymlinks > 0) {
        toastManager.add({
          type: "info",
          title: `已跳过 ${skippedSymlinks} 项远端软链插件`,
          description: "如需覆盖远端软链目录，请点击对应项的「覆盖」按钮。",
        });
      } else if (failedCount > 0) {
        toastManager.add({
          type: "error",
          title: `批量同步失败（${failedCount} 项）`,
        });
      } else {
        toastManager.add({
          type: "info",
          title: "所有在线远端的双端插件均已是最新",
        });
      }
    } finally {
      setBulkSyncing(false);
    }
  };

  if (!targetEnvironmentId) {
    return (
      <SettingsPageContainer>
        <SettingsSection title="插件">
          <div className="p-4 text-sm text-muted-foreground">当前没有已连接的环境。</div>
        </SettingsSection>
      </SettingsPageContainer>
    );
  }

  if (unsupported) {
    return (
      <SettingsPageContainer>
        <SettingsSection title="插件">
          <div className="space-y-1.5 p-4 text-sm text-muted-foreground">
            <div className="flex items-center gap-2 font-medium text-foreground">
              <BlocksIcon className="size-4" />
              该环境未安装插件宿主
            </div>
            <p className="text-xs leading-relaxed">
              远程环境 <span className="font-mono">{environment?.label ?? targetEnvironmentId}</span>{" "}
              尚未运行 t3-code-plugin 服务端。本机启用的纯前端插件（如侧聊状态）仍会对其会话生效。
            </p>
          </div>
        </SettingsSection>
      </SettingsPageContainer>
    );
  }

  return (
    <SettingsPageContainer>
      {/* ===================== 1. 安装插件 ===================== */}
      <SettingsSection
        title="安装插件"
        description={
          <>
            <strong className="font-medium text-foreground/85">软链安装</strong>
            直接指向本地开发目录，修改代码后点击重载即可生效，适合开发调试；
            <strong className="font-medium text-foreground/85">复制安装</strong>
            会将插件独立拷贝到插件目录中（从 GitHub / Release zip 安装自动采用此方式），适合稳定使用或移除原目录后继续运行。
          </>
        }
      >
        <SettingsRow
          title="插件安装位置"
          control={
            <div className="flex flex-wrap items-center gap-2">
              <span className="max-w-xs truncate font-mono text-xs text-muted-foreground sm:max-w-md">
                {data?.stateDirPluginsPath ?? "读取中…"}
              </span>
              <Button
                size="xs"
                variant="outline"
                disabled={busy || loading}
                onClick={() => void runAction("reload", {}, "已重载全部插件", true)}
              >
                <RefreshCwIcon className="size-3.5" />
                全部重载
              </Button>
            </div>
          }
        />

        <div className="space-y-3 px-3 py-3 sm:px-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-medium text-foreground">安装插件</h3>
            <div className="inline-flex rounded-lg border border-border/70 bg-foreground/[0.04] p-0.5 text-xs">
              <button
                type="button"
                className={cn(
                  "cursor-pointer rounded-md px-2.5 py-1 transition-colors",
                  addMode === "local"
                    ? "bg-background font-medium text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => setAddMode("local")}
              >
                本地目录
              </button>
              <button
                type="button"
                className={cn(
                  "cursor-pointer rounded-md px-2.5 py-1 transition-colors",
                  addMode === "url"
                    ? "bg-background font-medium text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => setAddMode("url")}
              >
                GitHub / Release zip
              </button>
            </div>
          </div>

          <input
            ref={folderUploadInputRef}
            type="file"
            className="hidden"
            multiple
            {...({ webkitdirectory: "", directory: "" } as Record<string, string>)}
            onChange={(event) => void handleBrowserFolderSelected(event.target.files)}
          />

          {addMode === "local" ? (
            <div className="flex flex-wrap items-center gap-2">
              <Input
                className="min-w-48 flex-1 font-mono text-xs"
                placeholder="/path/to/my-plugin"
                value={sourcePath}
                onChange={(event) => setSourcePath(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && sourcePath.trim() && !busy) {
                    void runAction(
                      "install",
                      { sourcePath: sourcePath.trim(), mode: installMode },
                      "已安装插件",
                      true,
                    );
                  }
                }}
              />
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => void handlePickFolder()}
              >
                <FolderOpenIcon className="size-3.5" />
                {canPickLocalFolder ? "选择目录…" : "选择目录上传…"}
              </Button>
              <div className="relative inline-flex items-center">
                <select
                  aria-label="安装方式"
                  className="h-8 cursor-pointer appearance-none rounded-[var(--control-radius)] border border-input bg-background pr-7 pl-2.5 text-xs text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring sm:h-7 dark:bg-input/32"
                  value={installMode}
                  onChange={(event) =>
                    setInstallMode(event.target.value === "copy" ? "copy" : "symlink")
                  }
                >
                  <option value="symlink">软链安装</option>
                  <option value="copy">复制安装</option>
                </select>
                <ChevronDownIcon className="pointer-events-none absolute right-2 size-3.5 text-muted-foreground" />
              </div>
              <Button
                size="sm"
                disabled={busy || !sourcePath.trim()}
                onClick={() =>
                  void runAction(
                    "install",
                    { sourcePath: sourcePath.trim(), mode: installMode },
                    "已安装插件",
                    true,
                  )
                }
              >
                <PlusIcon className="size-3.5" />
                安装
              </Button>
            </div>
          ) : (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  className="min-w-52 flex-1 font-mono text-xs"
                  placeholder="owner/repo 或 https://github.com/.../.zip"
                  value={remoteUrl}
                  onChange={(event) => {
                    setRemoteUrl(event.target.value);
                    if (subdirCandidates.length > 0) setSubdirCandidates([]);
                  }}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && remoteUrl.trim() && !busy) {
                      void handleInstallFromUrl();
                    }
                  }}
                />
                <Input
                  className="w-36 font-mono text-xs"
                  placeholder="子目录（可选）"
                  value={remoteSubdir}
                  onChange={(event) => setRemoteSubdir(event.target.value)}
                />
                <Button
                  size="sm"
                  disabled={busy || !remoteUrl.trim()}
                  onClick={() => void handleInstallFromUrl()}
                >
                  <CloudDownloadIcon className="size-3.5" />
                  下载并安装
                </Button>
              </div>
              {subdirCandidates.length > 0 ? (
                <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-border/60 bg-muted/30 px-2.5 py-2 text-xs">
                  <span className="text-muted-foreground">检测到多插件仓库，点击安装：</span>
                  {subdirCandidates.map((cand) => (
                    <Button
                      key={cand}
                      size="xs"
                      variant="secondary"
                      disabled={busy}
                      onClick={() => {
                        setRemoteSubdir(cand);
                        void handleInstallFromUrl(cand);
                      }}
                    >
                      {cand}
                    </Button>
                  ))}
                </div>
              ) : null}
            </div>
          )}
        </div>
      </SettingsSection>

      {error ? (
        <div className="rounded-xl border border-destructive/40 bg-destructive/5 px-4 py-3 text-xs text-destructive">
          {error}
        </div>
      ) : null}

      {/* ===================== 2. 已安装的插件 ===================== */}
      <SettingsSection
        title="已安装的插件"
        variant="plain"
        titleAction={
          <Badge variant="outline" size="sm" className="ml-1">
            {plugins.length} 个
          </Badge>
        }
        headerAction={
          <Button
            size="xs"
            variant="ghost-muted"
            disabled={loading || busy}
            onClick={() => {
              void refresh();
              if (isPrimary) void refreshRemotes();
            }}
          >
            <RefreshCwIcon className={cn("size-3.5", loading && "animate-spin")} />
            刷新状态
          </Button>
        }
      >
        <div className="@container/plugins space-y-3">
          {plugins.length === 0 ? (
            <SettingsGroup divided={false}>
              <div className="p-6 text-center text-xs text-muted-foreground">
                暂无已安装插件，可在上方选择本地目录或输入链接安装。
              </div>
            </SettingsGroup>
          ) : (
            <SettingsGroup
              divided={false}
              className="overflow-hidden @min-[42rem]/plugins:grid @min-[42rem]/plugins:grid-cols-[15.5rem_minmax(0,1fr)]"
            >
              <div className="border-b border-border/60 bg-foreground/[0.02] @min-[42rem]/plugins:border-r @min-[42rem]/plugins:border-b-0">
                <div className="divide-y divide-border/50">
                  {plugins.map((entry) => {
                    const isSelected = selectedPlugin?.manifest.id === entry.manifest.id;
                    const webError = isPrimary ? getClientWebError(entry.manifest.id) : null;
                    const hasError = Boolean(entry.error ?? webError);
                    const kindMeta = resolvePluginKindMeta(entry);
                    const subtitle = hasError
                      ? "报错"
                      : entry.enabled
                        ? `运行中 · ${kindMeta.shortLabel}`
                        : "已停用";
                    return (
                      <div
                        key={entry.manifest.id}
                        role="button"
                        tabIndex={0}
                        onClick={() => setSelectedPluginId(entry.manifest.id)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            setSelectedPluginId(entry.manifest.id);
                          }
                        }}
                        className={cn(
                          "relative flex cursor-pointer items-center justify-between gap-2.5 px-3.5 py-3 transition-colors outline-none hover:bg-foreground/[0.04] focus-visible:bg-foreground/[0.05]",
                          isSelected &&
                            "bg-foreground/[0.06] dark:bg-foreground/[0.08] before:absolute before:inset-y-1.5 before:left-0 before:w-[2.5px] before:rounded-r before:bg-primary",
                        )}
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-baseline gap-1.5">
                            <span className="truncate text-[13px] font-medium text-foreground">
                              {entry.manifest.name}
                            </span>
                            <span className="shrink-0 font-mono text-[10.5px] text-muted-foreground">
                              v{entry.manifest.version}
                            </span>
                          </div>
                          <div
                            className={cn(
                              "mt-0.5 truncate text-[11px]",
                              hasError ? "text-destructive" : "text-muted-foreground",
                            )}
                          >
                            {subtitle}
                          </div>
                        </div>
                        <div
                          onClick={(event) => event.stopPropagation()}
                          onKeyDown={(event) => event.stopPropagation()}
                        >
                          <Switch
                            size="sm"
                            checked={entry.enabled}
                            disabled={busy}
                            aria-label={`启用 ${entry.manifest.name}`}
                            onCheckedChange={(checked) =>
                              void runAction(
                                "toggle",
                                { id: entry.manifest.id, enabled: Boolean(checked) },
                                checked
                                  ? `已启用 ${entry.manifest.name}`
                                  : `已停用 ${entry.manifest.name}`,
                                true,
                              )
                            }
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>

              <div className="min-w-0">
                {selectedPlugin ? (
                  <PluginDetailPane
                    key={`${selectedPlugin.manifest.id}:${selectedPlugin.revision}`}
                    entry={selectedPlugin}
                    isPrimary={isPrimary}
                    busy={busy}
                    onReload={() =>
                      void runAction(
                        "reload",
                        { id: selectedPlugin.manifest.id },
                        `已重载 ${selectedPlugin.manifest.name}`,
                        true,
                      )
                    }
                    onUninstall={() =>
                      void runAction(
                        "uninstall",
                        { id: selectedPlugin.manifest.id },
                        `已卸载 ${selectedPlugin.manifest.name}`,
                        true,
                      )
                    }
                    onSaveConfig={(config, fieldLabel) =>
                      void runAction(
                        "config",
                        { id: selectedPlugin.manifest.id, config },
                        fieldLabel
                          ? `已保存「${fieldLabel}」`
                          : `已保存 ${selectedPlugin.manifest.name} 配置`,
                        true,
                      )
                    }
                  />
                ) : null}
              </div>
            </SettingsGroup>
          )}

          {data?.errors && data.errors.length > 0 ? (
            <SettingsGroup divided={false} className="border-destructive/40 bg-destructive/5 p-3.5">
              <div className="space-y-2">
                <div className="text-xs font-medium text-destructive">无法加载的插件目录</div>
                {data.errors.map((errEntry) => (
                  <div key={errEntry.dirName} className="text-xs">
                    <div className="font-mono font-medium text-foreground">{errEntry.dirName}</div>
                    <pre className="mt-1 whitespace-pre-wrap font-mono text-[11px] text-muted-foreground">
                      {errEntry.error}
                    </pre>
                  </div>
                ))}
              </div>
            </SettingsGroup>
          ) : null}
        </div>
      </SettingsSection>

      {/* ===================== 3. 插件同步情况 ===================== */}
      {isPrimary ? (
        <SettingsSection
          title="插件同步情况"
          variant="plain"
          description={
            <>
              <strong className="font-medium text-foreground/85">双端（UI + 服务端）</strong>
              及纯服务端插件包含后端逻辑，在哪个环境运行会话就需要同步到对应远端；
              <strong className="font-medium text-foreground/85">仅前端（UI）</strong>
              插件装在本机即可管理全部环境，仅在直接用浏览器访问远端 Web 版时才需要同步。
            </>
          }
        >
          <div className="space-y-3">
            <SettingsGroup>
              <SettingsRow
                title="双端插件自动同步到远端"
                description="在启动、远端连线、安装或本机重载时，自动将变更的双端与服务端插件同步到在线远端并热重载（仅同步代码，保留远端配置；远端软链目录将自动跳过）。"
                control={
                  <Switch
                    checked={autoSyncHybrid}
                    aria-label="双端插件自动同步到远端"
                    onCheckedChange={(checked) => {
                      const next = Boolean(checked);
                      setAutoSyncHybridPlugins(next);
                      toastManager.add({
                        type: "info",
                        title: next ? "已开启双端插件自动同步" : "已关闭双端插件自动同步",
                      });
                    }}
                  />
                }
              />
            </SettingsGroup>

            <SettingsGroup divided={false} className="overflow-hidden">
              {/* Upper list: Hybrid + Server */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 bg-foreground/[0.03] px-4 py-2.5">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-semibold text-foreground">
                    双端（UI + 服务端）插件
                  </span>
                  <Badge variant="info" size="sm">
                    {hybridPlugins.length}
                  </Badge>
                </div>
                <Button
                  size="xs"
                  variant="outline"
                  disabled={
                    busy ||
                    bulkSyncing ||
                    hybridPlugins.length === 0 ||
                    !hasOnlineSupportedRemote
                  }
                  onClick={() => void handleSyncAllHybridToOnlineRemotes()}
                >
                  {bulkSyncing ? "同步中…" : "全部同步到在线远端"}
                </Button>
              </div>

              {hybridPlugins.length === 0 ? (
                <div className="px-4 py-3 text-xs text-muted-foreground">暂无双端或服务端插件。</div>
              ) : (
                <div className="divide-y divide-border/50">
                  {hybridPlugins.map((entry) => (
                    <div
                      key={entry.manifest.id}
                      className="flex flex-wrap items-center justify-between gap-2.5 px-4 py-3"
                    >
                      <span className="text-[13px] font-medium text-foreground">
                        {entry.manifest.name}
                      </span>
                      <div className="flex flex-wrap items-center gap-2">
                        {remoteSnapshots.length === 0 ? (
                          <span className="text-xs text-muted-foreground">暂无远端环境</span>
                        ) : (
                          remoteSnapshots.map((remote) => (
                            <RemoteSyncPill
                              key={remote.environmentId}
                              entry={entry}
                              remote={remote}
                              isHybridGroup={true}
                              autoSyncHybrid={autoSyncHybrid}
                              busy={busy || bulkSyncing}
                              syncingKey={syncingKey}
                              onSync={(envId, label) =>
                                void handleSyncToRemote(
                                  entry.manifest.id,
                                  entry.manifest.name,
                                  envId,
                                  label,
                                )
                              }
                            />
                          ))
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {/* Lower list: UI-only */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-y border-border/60 bg-foreground/[0.03] px-4 py-2.5">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-semibold text-foreground">仅前端（UI）插件</span>
                  <Badge variant="outline" size="sm">
                    {uiPlugins.length}
                  </Badge>
                </div>
                <span className="text-[11px] text-muted-foreground">
                  按需手动同步（供直连远端 Web 版）
                </span>
              </div>

              {uiPlugins.length === 0 ? (
                <div className="px-4 py-3 text-xs text-muted-foreground">暂无仅前端插件。</div>
              ) : (
                <div className="divide-y divide-border/50">
                  {uiPlugins.map((entry) => (
                    <div
                      key={entry.manifest.id}
                      className="flex flex-wrap items-center justify-between gap-2.5 px-4 py-3"
                    >
                      <span className="text-[13px] font-medium text-foreground">
                        {entry.manifest.name}
                      </span>
                      <div className="flex flex-wrap items-center gap-2">
                        {remoteSnapshots.length === 0 ? (
                          <span className="text-xs text-muted-foreground">暂无远端环境</span>
                        ) : (
                          remoteSnapshots.map((remote) => (
                            <RemoteSyncPill
                              key={remote.environmentId}
                              entry={entry}
                              remote={remote}
                              isHybridGroup={false}
                              autoSyncHybrid={autoSyncHybrid}
                              busy={busy || bulkSyncing}
                              syncingKey={syncingKey}
                              onSync={(envId, label) =>
                                void handleSyncToRemote(
                                  entry.manifest.id,
                                  entry.manifest.name,
                                  envId,
                                  label,
                                )
                              }
                            />
                          ))
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </SettingsGroup>
          </div>
        </SettingsSection>
      ) : null}
    </SettingsPageContainer>
  );
}
'''

_SETTINGS_PLUGINS_ROUTE_TSX = r'''// @t3-plugin-loader-patched
import { createFileRoute } from "@tanstack/react-router";
import { PluginsSettingsPanel } from "../components/settings/PluginsSettingsPanel";

export const Route = createFileRoute("/_chat/settings/plugins")({
  component: PluginsSettingsPanel,
});
'''

NEW_PLUGIN_FILES: tuple[tuple[str, str, str], ...] = (
    ("plugin-hooks-module", "packages/client-runtime/src/state/pluginHooks.ts", _PLUGIN_HOOKS_TS),
    ("server-plugin-loader", "apps/server/src/plugins/PluginLoader.ts", _SERVER_PLUGIN_LOADER_TS),
    ("web-plugin-runtime", "apps/web/src/plugins/pluginRuntime.ts", _WEB_PLUGIN_RUNTIME_TS),
    ("web-plugins-settings", "apps/web/src/components/settings/PluginsSettingsPanel.tsx", _PLUGINS_SETTINGS_PANEL_TSX),
    ("web-plugins-route", "apps/web/src/routes/_chat.settings.plugins.tsx", _SETTINGS_PLUGINS_ROUTE_TSX),
)


# ---------------------------------------------------------------------------
# Thin surgical replacement helpers
# ---------------------------------------------------------------------------

def _replace_once(source: str, old: str, new: str, *, rule_id: str, rel_path: str) -> str:
    count = source.count(old)
    if count != 1:
        raise PatchAnchorNotFoundError(
            f"[{rule_id}] {rel_path}: expected anchor exactly once (found {count}): {old[:100]!r}"
        )
    return source.replace(old, new, 1)


def _patch_client_runtime_package_json(source: str) -> tuple[str, str]:
    string_needle = '    "./state/thread-status": "./src/state/threadStatus.ts",'
    if string_needle in source:
        insertion = (
            '    "./state/plugin-hooks": "./src/state/pluginHooks.ts",\n'
            + string_needle
        )
        out = _replace_once(
            source,
            string_needle,
            insertion,
            rule_id="client-runtime-exports",
            rel_path="packages/client-runtime/package.json",
        )
        return out, "export ./state/plugin-hooks"

    needle = '    "./state/thread-status": {'
    insertion = (
        '    "./state/plugin-hooks": {\n'
        '      "types": "./src/state/pluginHooks.ts",\n'
        '      "default": "./src/state/pluginHooks.ts"\n'
        '    },\n'
        + needle
    )
    out = _replace_once(source, needle, insertion, rule_id="client-runtime-exports", rel_path="packages/client-runtime/package.json")
    return out, "export ./state/plugin-hooks"


def _patch_thread_inbox(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        'import { effectiveSnoozed } from "./threadSettled.ts";',
        'import { effectiveSnoozed } from "./threadSettled.ts";\n'
        'import { resolvePluginThreadActivity } from "./pluginHooks.ts"; // @t3-plugin-loader-patched',
        rule_id="thread-inbox-hook",
        rel_path="packages/client-runtime/src/state/threadInbox.ts",
    )
    out = _replace_once(
        out,
        '  if (thread.remoteWorking) return true;',
        '  if (thread.remoteWorking) return true;\n'
        '  if (resolvePluginThreadActivity(thread as EnvironmentThreadShell)?.working) return true;',
        rule_id="thread-inbox-hook",
        rel_path="packages/client-runtime/src/state/threadInbox.ts",
    )
    return out, "check resolvePluginThreadActivity in isThreadWorking"


def _patch_thread_status(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        'import { hasUnseenRunFailure } from "./threadSettled.ts";',
        'import { hasUnseenRunFailure } from "./threadSettled.ts";\n'
        'import { resolvePluginThreadActivity } from "./pluginHooks.ts"; // @t3-plugin-loader-patched\n'
        'export {\n'
        '  getPluginHooksVersion,\n'
        '  notifyPluginThreadActivityChanged,\n'
        '  registerPluginThreadActivityResolver,\n'
        '  resolvePluginThreadActivity,\n'
        '  subscribePluginHooks,\n'
        '  type PluginThreadActivity,\n'
        '  type PluginThreadActivityResolver,\n'
        '} from "./pluginHooks.ts";',
        rule_id="thread-status-hook",
        rel_path="packages/client-runtime/src/state/threadStatus.ts",
    )
    out = _replace_once(
        out,
        '  if (thread.remoteWorking) return "working";',
        '  if (thread.remoteWorking) return "working";\n'
        '  if (resolvePluginThreadActivity(thread as EnvironmentThreadShell)?.working) return "working";',
        rule_id="thread-status-hook",
        rel_path="packages/client-runtime/src/state/threadStatus.ts",
    )
    return out, "check resolvePluginThreadActivity in resolveThreadListStatus"


def _patch_server_ts(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        'import * as GuestHttp from "./guest/http.ts";',
        'import * as GuestHttp from "./guest/http.ts";\n'
        'import * as PluginLoader from "./plugins/PluginLoader.ts"; // @t3-plugin-loader-patched',
        rule_id="server-route-hook",
        rel_path="apps/server/src/server.ts",
    )
    out = _replace_once(
        out,
        '    GuestHttp.layer,',
        '    GuestHttp.layer,\n'
        '    PluginLoader.routeLayer,',
        rule_id="server-route-hook",
        rel_path="apps/server/src/server.ts",
    )
    return out, "mount PluginLoader.routeLayer in layerMakeRoutes"


def _patch_electron_protocol_csp(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '  const scriptSources = [\n    "\'self\'",\n    "\'unsafe-inline\'",\n    "\'wasm-unsafe-eval\'",',
        '  const scriptSources = [\n    "\'self\'",\n    "\'unsafe-inline\'",\n    "\'wasm-unsafe-eval\'",\n    "http://127.0.0.1:*",\n    "http://localhost:*", // @t3-plugin-loader-patched',
        rule_id="electron-csp-loopback",
        rel_path="apps/desktop/src/electron/ElectronProtocol.ts",
    )
    return out, "allow loopback plugin ESM imports in Electron CSP"


def _patch_web_main(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        'import { startAppServices } from "./appInit";',
        'import { startAppServices } from "./appInit";\n'
        'import { startPluginRuntime } from "./plugins/pluginRuntime"; // @t3-plugin-loader-patched',
        rule_id="web-main-init",
        rel_path="apps/web/src/main.tsx",
    )
    out = _replace_once(
        out,
        'const router = startAppServices();',
        'const router = startAppServices();\n'
        'startPluginRuntime();',
        rule_id="web-main-init",
        rel_path="apps/web/src/main.tsx",
    )
    return out, "call startPluginRuntime() on startup"


def _patch_settings_search(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '  | "/settings/labs"\n  | "/settings/about"',
        '  | "/settings/labs"\n  | "/settings/plugins" // @t3-plugin-loader-patched\n  | "/settings/about"',
        rule_id="settings-search-plugins",
        rel_path="apps/web/src/components/settings/settingsSearch.ts",
    )
    out = _replace_once(
        out,
        '  "/settings/labs": msg("Labs"),',
        '  "/settings/labs": msg("Labs"),\n  "/settings/plugins": msg("Plugins"),',
        rule_id="settings-search-plugins",
        rel_path="apps/web/src/components/settings/settingsSearch.ts",
    )
    out = _replace_once(
        out,
        '    paths: ["/settings/maintenance", "/settings/labs", "/settings/about", "/settings/archived"],',
        '    paths: ["/settings/maintenance", "/settings/labs", "/settings/plugins", "/settings/about", "/settings/archived"],',
        rule_id="settings-search-plugins",
        rel_path="apps/web/src/components/settings/settingsSearch.ts",
    )
    out = _replace_once(
        out,
        '  "/settings/labs": null,',
        '  "/settings/labs": null,\n  "/settings/plugins": null,',
        rule_id="settings-search-plugins",
        rel_path="apps/web/src/components/settings/settingsSearch.ts",
    )
    return out, "register /settings/plugins in settings navigation"


def _patch_settings_sidebar_nav(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '  PlugIcon,',
        '  BlocksIcon, // @t3-plugin-loader-patched\n  PlugIcon,',
        rule_id="settings-nav-icon",
        rel_path="apps/web/src/components/settings/SettingsSidebarNav.tsx",
    )
    out = _replace_once(
        out,
        '  "/settings/labs": FlaskConicalIcon,',
        '  "/settings/labs": FlaskConicalIcon,\n  "/settings/plugins": BlocksIcon,',
        rule_id="settings-nav-icon",
        rel_path="apps/web/src/components/settings/SettingsSidebarNav.tsx",
    )
    return out, "add BlocksIcon for /settings/plugins"


def _patch_chat_settings_route(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '    pathname === "/settings/tools"\n      ? environment?.environmentId',
        '    pathname === "/settings/tools" ||\n    pathname === "/settings/plugins" // @t3-plugin-loader-patched\n      ? environment?.environmentId',
        rule_id="settings-scope-key",
        rel_path="apps/web/src/routes/_chat.settings.tsx",
    )
    out = _replace_once(
        out,
        '        pathname === "/settings/tools"\n      }',
        '        pathname === "/settings/tools" ||\n        pathname === "/settings/plugins"\n      }',
        rule_id="settings-scope-key",
        rel_path="apps/web/src/routes/_chat.settings.tsx",
    )
    return out, "scope /settings/plugins to single selected environment"


def _patch_route_tree(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        "import { Route as ChatSettingsLabsRouteImport } from './routes/_chat.settings.labs'",
        "import { Route as ChatSettingsLabsRouteImport } from './routes/_chat.settings.labs'\n"
        "import { Route as ChatSettingsPluginsRouteImport } from './routes/_chat.settings.plugins' // @t3-plugin-loader-patched",
        rule_id="route-tree-plugins",
        rel_path="apps/web/src/routeTree.gen.ts",
    )
    out = _replace_once(
        out,
        "const ChatSettingsLabsRoute = ChatSettingsLabsRouteImport.update({\n"
        "  id: '/labs',\n"
        "  path: '/labs',\n"
        "  getParentRoute: () => ChatSettingsRoute,\n"
        "} as any)",
        "const ChatSettingsLabsRoute = ChatSettingsLabsRouteImport.update({\n"
        "  id: '/labs',\n"
        "  path: '/labs',\n"
        "  getParentRoute: () => ChatSettingsRoute,\n"
        "} as any)\n"
        "const ChatSettingsPluginsRoute = ChatSettingsPluginsRouteImport.update({\n"
        "  id: '/plugins',\n"
        "  path: '/plugins',\n"
        "  getParentRoute: () => ChatSettingsRoute,\n"
        "} as any)",
        rule_id="route-tree-plugins",
        rel_path="apps/web/src/routeTree.gen.ts",
    )
    out = out.replace(
        "  '/settings/labs': typeof ChatSettingsLabsRoute\n",
        "  '/settings/labs': typeof ChatSettingsLabsRoute\n"
        "  '/settings/plugins': typeof ChatSettingsPluginsRoute\n",
    )
    out = out.replace(
        "  '/_chat/settings/labs': typeof ChatSettingsLabsRoute\n",
        "  '/_chat/settings/labs': typeof ChatSettingsLabsRoute\n"
        "  '/_chat/settings/plugins': typeof ChatSettingsPluginsRoute\n",
    )
    if out.count("    | '/settings/labs'\n") != 2:
        raise PatchAnchorNotFoundError(
            f"[route-tree-plugins] apps/web/src/routeTree.gen.ts: expected 2 \"    | '/settings/labs'\" entries (found {out.count(chr(32)*4 + '| ' + chr(39) + '/settings/labs' + chr(39) + chr(10))})"
        )
    out = out.replace(
        "    | '/settings/labs'\n",
        "    | '/settings/labs'\n    | '/settings/plugins'\n",
    )
    out = _replace_once(
        out,
        "    | '/_chat/settings/labs'\n",
        "    | '/_chat/settings/labs'\n    | '/_chat/settings/plugins'\n",
        rule_id="route-tree-plugins",
        rel_path="apps/web/src/routeTree.gen.ts",
    )
    out = _replace_once(
        out,
        "    '/_chat/settings/labs': {\n"
        "      id: '/_chat/settings/labs'\n"
        "      path: '/labs'\n"
        "      fullPath: '/settings/labs'\n"
        "      preLoaderRoute: typeof ChatSettingsLabsRouteImport\n"
        "      parentRoute: typeof ChatSettingsRoute\n"
        "    }",
        "    '/_chat/settings/labs': {\n"
        "      id: '/_chat/settings/labs'\n"
        "      path: '/labs'\n"
        "      fullPath: '/settings/labs'\n"
        "      preLoaderRoute: typeof ChatSettingsLabsRouteImport\n"
        "      parentRoute: typeof ChatSettingsRoute\n"
        "    }\n"
        "    '/_chat/settings/plugins': {\n"
        "      id: '/_chat/settings/plugins'\n"
        "      path: '/plugins'\n"
        "      fullPath: '/settings/plugins'\n"
        "      preLoaderRoute: typeof ChatSettingsPluginsRouteImport\n"
        "      parentRoute: typeof ChatSettingsRoute\n"
        "    }",
        rule_id="route-tree-plugins",
        rel_path="apps/web/src/routeTree.gen.ts",
    )
    out = _replace_once(
        out,
        "  ChatSettingsLabsRoute: typeof ChatSettingsLabsRoute\n",
        "  ChatSettingsLabsRoute: typeof ChatSettingsLabsRoute\n"
        "  ChatSettingsPluginsRoute: typeof ChatSettingsPluginsRoute\n",
        rule_id="route-tree-plugins",
        rel_path="apps/web/src/routeTree.gen.ts",
    )
    out = _replace_once(
        out,
        "  ChatSettingsLabsRoute: ChatSettingsLabsRoute,\n",
        "  ChatSettingsLabsRoute: ChatSettingsLabsRoute,\n"
        "  ChatSettingsPluginsRoute: ChatSettingsPluginsRoute,\n",
        rule_id="route-tree-plugins",
        rel_path="apps/web/src/routeTree.gen.ts",
    )
    return out, "add /settings/plugins to routeTree.gen.ts"


def _patch_sidebar_tsx(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        'import { useAtomValue } from "@effect/atom-react";',
        'import { getPluginHooksVersion, subscribePluginHooks } from "@t3tools/client-runtime/state/plugin-hooks"; // @t3-plugin-loader-patched\n'
        'import { useAtomValue } from "@effect/atom-react";',
        rule_id="sidebar-hooks-sub",
        rel_path="apps/web/src/components/Sidebar.tsx",
    )
    out = _replace_once(
        out,
        "  const partition = partitionSidebarThreads({",
        "  const pluginHooksVersion = useSyncExternalStore(subscribePluginHooks, getPluginHooksVersion);\n"
        "  const partition = partitionSidebarThreads({",
        rule_id="sidebar-hooks-sub",
        rel_path="apps/web/src/components/Sidebar.tsx",
    )
    out = _replace_once(
        out,
        "    clockKey: `${snoozeWakeClock}:${inboxReturnsVersion}`,",
        "    clockKey: `${snoozeWakeClock}:${inboxReturnsVersion}:${pluginHooksVersion}`,",
        rule_id="sidebar-hooks-sub",
        rel_path="apps/web/src/components/Sidebar.tsx",
    )
    return out, "re-partition sidebar on plugin activity changes"


def _patch_sidebar_thread_row(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '  GitBranchIcon,',
        '  GitBranchIcon,\n  MessagesSquareIcon, // @t3-plugin-loader-patched',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    out = _replace_once(
        out,
        'import {\n  hasUnseenCompletion,\n  resolveThreadListRowStatus,\n  shouldRecedeThreadListRow,\n  type ThreadListStatus,\n} from "@t3tools/client-runtime/state/thread-status";',
        'import {\n  getPluginHooksVersion,\n  hasUnseenCompletion,\n  resolvePluginThreadActivity,\n  resolveThreadListRowStatus,\n  shouldRecedeThreadListRow,\n  subscribePluginHooks,\n  type ThreadListStatus,\n} from "@t3tools/client-runtime/state/thread-status";',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    out = _replace_once(
        out,
        '    /** The thread works on an active goal. */\n    readonly goal: boolean;\n    readonly woke: boolean;',
        '    /** The thread works on an active goal. */\n    readonly goal: boolean;\n    readonly pluginWorkingLabel?: string | undefined;\n    readonly woke: boolean;',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    out = _replace_once(
        out,
        '          input.status === "preparing"\n'
        '            ? gt`Setting up`\n'
        '            : input.goal\n'
        '              ? gt({ context: "thread status: working on a goal" })`Goal`\n'
        '              : gt({ context: "thread status" })`Working`,',
        '          input.status === "preparing"\n'
        '            ? gt`Setting up`\n'
        '            : input.pluginWorkingLabel\n'
        '              ? input.pluginWorkingLabel\n'
        '              : input.goal\n'
        '                ? gt({ context: "thread status: working on a goal" })`Goal`\n'
        '                : gt({ context: "thread status" })`Working`,',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    out = _replace_once(
        out,
        '  const isUnread = hasUnseenCompletion({ ...thread, lastVisitedAt });\n'
        '  const status = resolveThreadListRowStatus({ ...thread, lastVisitedAt });',
        '  const pluginActivity = resolvePluginThreadActivity(thread);\n'
        '  const isUnread = hasUnseenCompletion({ ...thread, lastVisitedAt });\n'
        '  const status = resolveThreadListRowStatus({ ...thread, lastVisitedAt });',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    out = _replace_once(
        out,
        '      : resolveThreadStatusPresentation(gt, {\n'
        '          status,\n'
        '          goal: thread.goal?.status === "active",\n'
        '          woke: isWoke,\n'
        '          unread: isUnread,\n'
        '        });',
        '      : resolveThreadStatusPresentation(gt, {\n'
        '          status,\n'
        '          goal: thread.goal?.status === "active",\n'
        '          pluginWorkingLabel: pluginActivity?.onlyWorking ? pluginActivity.label : undefined,\n'
        '          woke: isWoke,\n'
        '          unread: isUnread,\n'
        '        });',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    out = _replace_once(
        out,
        '  const durationStart =\n'
        '    status === "preparing" || status === "working"\n'
        '      ? resolveWorkingStartedAt(thread)',
        '  const pluginActivity = resolvePluginThreadActivity(thread as SidebarThreadSummary);\n'
        '  const durationStart =\n'
        '    status === "preparing" || status === "working"\n'
        '      ? pluginActivity?.onlyWorking\n'
        '        ? (pluginActivity.startedAt ?? null)\n'
        '        : resolveWorkingStartedAt(thread)',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    out = _replace_once(
        out,
        '  const shouldRecede = shouldRecedeThreadListRow({\n'
        '    status,\n'
        '    isUnread,\n'
        '    isWoke,\n'
        '    isActive: props.isActive,\n'
        '    isSelected,\n'
        '  });',
        '  useSyncExternalStore(subscribePluginHooks, getPluginHooksVersion);\n'
        '  const pluginRowActivity = resolvePluginThreadActivity(thread);\n'
        '  const shouldRecede = shouldRecedeThreadListRow({\n'
        '    status,\n'
        '    isUnread: isUnread || (pluginRowActivity?.unseenCount ?? 0) > 0,\n'
        '    isWoke,\n'
        '    isActive: props.isActive,\n'
        '    isSelected,\n'
        '  });',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    out = _replace_once(
        out,
        '      case "subagents":\n        return subagentsBadge;',
        '      case "subagents": {\n'
        '        const pRun = pluginRowActivity?.runningCount ?? 0;\n'
        '        const pUnseen = pluginRowActivity?.unseenCount ?? 0;\n'
        '        if (pRun === 0 && pUnseen === 0) return subagentsBadge;\n'
        '        const pLabel = pluginRowActivity?.badgeLabel ?? `${pRun} running`;\n'
        '        const pluginBadge = (\n'
        '          <SharedTooltipTrigger\n'
        '            render={\n'
        '              <span\n'
        '                role="img"\n'
        '                aria-label={pLabel}\n'
        '                className={cn(\n'
        '                  "inline-flex shrink-0 items-center gap-1 text-xs tabular-nums",\n'
        '                  pRun === 0 ? "text-success-foreground" : "text-secondary-label",\n'
        '                )}\n'
        '              />\n'
        '            }\n'
        '            side="top"\n'
        '            label={pLabel}\n'
        '          >\n'
        '            <MessagesSquareIcon\n'
        '              aria-hidden\n'
        '              className={cn(\n'
        '                "size-3.5 shrink-0",\n'
        '                pRun === 0 ? "text-success-foreground" : "text-icon-muted",\n'
        '              )}\n'
        '            />\n'
        '            {pRun > 0 ? pRun : pUnseen}\n'
        '          </SharedTooltipTrigger>\n'
        '        );\n'
        '        return subagentsBadge ? (\n'
        '          <span className="inline-flex shrink-0 items-center gap-1.5">\n'
        '            {subagentsBadge}\n'
        '            {pluginBadge}\n'
        '          </span>\n'
        '        ) : (\n'
        '          pluginBadge\n'
        '        );\n'
        '      }',
        rule_id="sidebar-row-hook",
        rel_path="apps/web/src/components/sidebar/SidebarThreadRow.tsx",
    )
    return out, "render plugin working label, timer, unread state, and badge"


def _patch_right_panel_store(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '  "subagents",\n  "issue",',
        '  "subagents",\n  "plugin", // @t3-plugin-loader-patched\n  "issue",',
        rule_id="right-panel-plugin-kind",
        rel_path="apps/web/src/rightPanelStore.ts",
    )
    out = _replace_once(
        out,
        '  | { id: "subagents"; kind: "subagents" }',
        '  | { id: "subagents"; kind: "subagents" }\n'
        '  | {\n'
        '      id: `plugin:${string}`;\n'
        '      kind: "plugin";\n'
        '      pluginId: string;\n'
        '      panelId: string;\n'
        '      title?: string;\n'
        '    }',
        rule_id="right-panel-plugin-kind",
        rel_path="apps/web/src/rightPanelStore.ts",
    )
    out = _replace_once(
        out,
        '  proactiveSubagentsKey?: string;',
        '  proactiveSubagentsKey?: string;\n  proactivePluginKeys?: Record<string, string>;',
        rule_id="right-panel-plugin-kind",
        rel_path="apps/web/src/rightPanelStore.ts",
    )
    out = _replace_once(
        out,
        '  open: (\n'
        '    ref: ScopedThreadRef,\n'
        '    kind: Exclude<\n'
        '      RightPanelKind,\n'
        '      "file" | "terminal" | "pull-request" | "issue" | "thread" | "linked-thread" | "workflow-run"\n'
        '    >,\n'
        '  ) => void;',
        '  open: (\n'
        '    ref: ScopedThreadRef,\n'
        '    kind: Exclude<\n'
        '      RightPanelKind,\n'
        '      "file" | "terminal" | "pull-request" | "issue" | "thread" | "linked-thread" | "workflow-run" | "plugin"\n'
        '    >,\n'
        '  ) => void;\n'
        '  openPluginPanel: (\n'
        '    ref: ScopedThreadRef,\n'
        '    input: {\n'
        '      readonly pluginId: string;\n'
        '      readonly panelId: string;\n'
        '      readonly title?: string;\n'
        '      readonly proactiveKey?: string;\n'
        '      readonly activateExisting?: boolean;\n'
        '    },\n'
        '  ) => void;',
        rule_id="right-panel-plugin-kind",
        rel_path="apps/web/src/rightPanelStore.ts",
    )
    out = _replace_once(
        out,
        '    | "linked-thread"\n    | "workflow-run"\n  >,\n): RightPanelSurface => {',
        '    | "linked-thread"\n    | "workflow-run"\n    | "plugin"\n  >,\n): RightPanelSurface => {',
        rule_id="right-panel-plugin-kind",
        rel_path="apps/web/src/rightPanelStore.ts",
    )
    out = _replace_once(
        out,
        '      openThread: (ref, threadId) =>',
        '      openPluginPanel: (ref, input) =>\n'
        '        set((state) => {\n'
        '          const key = scopedThreadKey(ref);\n'
        '          const surfaceId = `plugin:${input.pluginId}:${input.panelId}` as const;\n'
        '          const surface: RightPanelSurface = {\n'
        '            id: surfaceId,\n'
        '            kind: "plugin",\n'
        '            pluginId: input.pluginId,\n'
        '            panelId: input.panelId,\n'
        '            ...(input.title ? { title: input.title } : {}),\n'
        '          };\n'
        '          if (input.proactiveKey !== undefined) {\n'
        '            const current = selectThreadRightPanelState(state.byThreadKey, ref);\n'
        '            const prevKeys = current.proactivePluginKeys ?? {};\n'
        '            if (!input.activateExisting && prevKeys[surfaceId] === input.proactiveKey) {\n'
        '              return state;\n'
        '            }\n'
        '            const activate =\n'
        '              !current.isOpen ||\n'
        '              current.surfaces.find((entry) => entry.id === current.activeSurfaceId)?.kind !== "thread";\n'
        '            return automaticUpdate(state, key, (thread) => ({\n'
        '              ...upsertSurface(thread, surface, activate),\n'
        '              proactivePluginKeys: { ...(thread.proactivePluginKeys ?? {}), [surfaceId]: input.proactiveKey! },\n'
        '            }));\n'
        '          }\n'
        '          return userAction(state, key, (current) => upsertSurface(current, surface));\n'
        '        }),\n'
        '      openThread: (ref, threadId) =>',
        rule_id="right-panel-plugin-kind",
        rel_path="apps/web/src/rightPanelStore.ts",
    )
    return out, "add generic plugin surface kind and openPluginPanel"


def _patch_closed_view_store(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '    case "subagents":\n      return surface.id === surface.kind;',
        '    case "subagents":\n      return surface.id === surface.kind;\n'
        '    case "plugin": // @t3-plugin-loader-patched\n'
        '      return typeof surface.pluginId === "string" && typeof surface.panelId === "string";',
        rule_id="closed-view-plugin",
        rel_path="apps/web/src/closedViewStore.ts",
    )
    return out, "validate plugin surfaces in closedViewStore"


def _patch_chat_right_panel(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '      <RightPanelTabs\n        {...tabs}\n        mode="inline"',
        '      <RightPanelTabs\n        {...tabs}\n        threadRef={threadRef} // @t3-plugin-loader-patched\n        mode="inline"',
        rule_id="chat-right-panel-ref",
        rel_path="apps/web/src/components/chat/ChatRightPanel.tsx",
    )
    out = _replace_once(
        out,
        '      <RightPanelTabs\n        {...tabs}\n        mode="sheet"',
        '      <RightPanelTabs\n        {...tabs}\n        threadRef={threadRef}\n        mode="sheet"',
        rule_id="chat-right-panel-ref",
        rel_path="apps/web/src/components/chat/ChatRightPanel.tsx",
    )
    return out, "pass threadRef to RightPanelTabs"


def _patch_right_panel_tabs(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '  MessagesSquare,',
        '  MessagesSquare,\n  Network, // @t3-plugin-loader-patched',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        'import { SharedTooltipTrigger } from "~/components/ui/shared-tooltip";',
        'import { SharedTooltipTrigger } from "~/components/ui/shared-tooltip";\n'
        'import { findRegisteredPluginPanel, useRegisteredPluginPanels } from "~/plugins/pluginRuntime";\n'
        'import { useRightPanelStore } from "~/rightPanelStore";',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '  surfaces: readonly RightPanelSurface[];\n  environmentId: EnvironmentId | null;',
        '  surfaces: readonly RightPanelSurface[];\n  environmentId: EnvironmentId | null;\n  threadRef?: import("@t3tools/contracts/environment").ScopedThreadRef | null | undefined;',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '  sideChatDisabledReason: string | null;\n}) {',
        '  sideChatDisabledReason: string | null;\n  threadRef?: import("@t3tools/contracts/environment").ScopedThreadRef | null | undefined;\n}) {',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '  const [highlight, setHighlight] = useState(-1);\n\n  const actions = [',
        '  const [highlight, setHighlight] = useState(-1);\n'
        '  const pluginPanels = useRegisteredPluginPanels(props.threadRef ?? null);\n\n'
        '  const actions = [',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '    ...(props.onAddSideChat\n'
        '      ? [\n'
        '          {\n'
        '            label: msg("Side chat"),\n'
        '            description: msg("Ask a side question while this thread keeps working."),\n'
        '            icon: MessagesSquare,\n'
        '            shortcut: "S",\n'
        '            available: props.sideChatAvailable && !props.sideChatDisabledReason,\n'
        '            disabledReason:\n'
        '              props.sideChatDisabledReason ?? messages(SURFACE_UNAVAILABLE_HINTS.sideChat),\n'
        '            onClick: props.onAddSideChat,\n'
        '          },\n'
        '        ]\n'
        '      : []),',
        '    ...(props.onAddSideChat\n'
        '      ? [\n'
        '          {\n'
        '            label: msg("Side chat"),\n'
        '            description: msg("Ask a side question while this thread keeps working."),\n'
        '            icon: MessagesSquare,\n'
        '            shortcut: "S",\n'
        '            available: props.sideChatAvailable && !props.sideChatDisabledReason,\n'
        '            disabledReason:\n'
        '              props.sideChatDisabledReason ?? messages(SURFACE_UNAVAILABLE_HINTS.sideChat),\n'
        '            onClick: props.onAddSideChat,\n'
        '          },\n'
        '        ]\n'
        '      : []),\n'
        '    ...pluginPanels.map((panel) => ({\n'
        '      label: panel.title,\n'
        '      description: panel.description ?? "",\n'
        '      icon: typeof panel.icon === "function" ? panel.icon : Network,\n'
        '      shortcut: panel.shortcut ?? "",\n'
        '      available: true,\n'
        '      disabledReason: "",\n'
        '      onClick: () => {\n'
        '        if (props.threadRef) {\n'
        '          useRightPanelStore.getState().openPluginPanel(props.threadRef, {\n'
        '            pluginId: panel.pluginId,\n'
        '            panelId: panel.id,\n'
        '            title: panel.title,\n'
        '          });\n'
        '        }\n'
        '      },\n'
        '    })),',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '    case "subagents":\n      return resolve(msg("Subagents"));',
        '    case "subagents":\n      return resolve(msg("Subagents"));\n'
        '    case "plugin":\n'
        '      return findRegisteredPluginPanel(surface.pluginId, surface.panelId)?.title ?? surface.title ?? surface.panelId;',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '    case "issue":\n      return <IssueSurfaceIcon surface={surface} environmentId={environmentId} />;',
        '    case "plugin": {\n'
        '      const reg = findRegisteredPluginPanel(surface.pluginId, surface.panelId);\n'
        '      const CustomIcon = typeof reg?.icon === "function" ? reg.icon : null;\n'
        '      return CustomIcon ? <CustomIcon className="size-3 shrink-0" /> : <Network className="size-3 shrink-0" />;\n'
        '    }\n'
        '    case "issue":\n      return <IssueSurfaceIcon surface={surface} environmentId={environmentId} />;',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '  const addSurfaceActions = [',
        '  const pluginPanels = useRegisteredPluginPanels(props.threadRef ?? null);\n'
        '  const addSurfaceActions = [',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '    ...(props.onAddSideChat\n'
        '      ? [\n'
        '          {\n'
        '            label: msg("Side chat"),\n'
        '            icon: MessagesSquare,\n'
        '            shortcut: "S",\n'
        '            available: props.sideChatAvailable === true && !props.sideChatDisabledReason,\n'
        '            disabledReason:\n'
        '              props.sideChatDisabledReason ?? messages(SURFACE_DISABLED_REASONS.sideChat),\n'
        '            onClick: props.onAddSideChat,\n'
        '          },\n'
        '        ]\n'
        '      : []),',
        '    ...(props.onAddSideChat\n'
        '      ? [\n'
        '          {\n'
        '            label: msg("Side chat"),\n'
        '            icon: MessagesSquare,\n'
        '            shortcut: "S",\n'
        '            available: props.sideChatAvailable === true && !props.sideChatDisabledReason,\n'
        '            disabledReason:\n'
        '              props.sideChatDisabledReason ?? messages(SURFACE_DISABLED_REASONS.sideChat),\n'
        '            onClick: props.onAddSideChat,\n'
        '          },\n'
        '        ]\n'
        '      : []),\n'
        '    ...pluginPanels.map((panel) => ({\n'
        '      label: panel.title,\n'
        '      icon: typeof panel.icon === "function" ? panel.icon : Network,\n'
        '      shortcut: panel.shortcut ?? "",\n'
        '      available: true,\n'
        '      disabledReason: "",\n'
        '      onClick: () => {\n'
        '        if (props.threadRef) {\n'
        '          useRightPanelStore.getState().openPluginPanel(props.threadRef, {\n'
        '            pluginId: panel.pluginId,\n'
        '            panelId: panel.id,\n'
        '            title: panel.title,\n'
        '          });\n'
        '        }\n'
        '      },\n'
        '    })),',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '          <RightPanelEmptyState\n            open={props.open ?? true}',
        '          <RightPanelEmptyState\n            open={props.open ?? true}\n            threadRef={props.threadRef}',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    return out, "render plugin tab titles, icons, empty-state and add-surface entries"


def _patch_right_panel_surface_content(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        'import { ThreadSubagentsPanel } from "./ThreadSubagentsPanel";',
        'import { ThreadSubagentsPanel } from "./ThreadSubagentsPanel";\n'
        'import { findRegisteredPluginPanel, usePluginRuntimeVersion } from "~/plugins/pluginRuntime"; // @t3-plugin-loader-patched',
        rule_id="right-panel-surface-plugin",
        rel_path="apps/web/src/components/chat/RightPanelSurfaceContent.tsx",
    )
    out = _replace_once(
        out,
        '    case "subagents":\n      return <ThreadSubagentsPanel key={scopedThreadKey(threadRef)} threadRef={threadRef} />;',
        '    case "subagents":\n      return <ThreadSubagentsPanel key={scopedThreadKey(threadRef)} threadRef={threadRef} />;\n'
        '    case "plugin":\n'
        '      return (\n'
        '        <PluginSurfaceRenderer\n'
        '          key={`${scopedThreadKey(threadRef)}:${surface.id}`}\n'
        '          threadRef={threadRef}\n'
        '          pluginId={surface.pluginId}\n'
        '          panelId={surface.panelId}\n'
        '          workspaceRoot={props.files.workspaceRoot}\n'
        '        />\n'
        '      );',
        rule_id="right-panel-surface-plugin",
        rel_path="apps/web/src/components/chat/RightPanelSurfaceContent.tsx",
    )
    helper = (
        '\nfunction PluginSurfaceRenderer(props: {\n'
        '  readonly threadRef: Parameters<typeof scopedThreadKey>[0];\n'
        '  readonly pluginId: string;\n'
        '  readonly panelId: string;\n'
        '  readonly workspaceRoot?: string | undefined;\n'
        '}) {\n'
        '  usePluginRuntimeVersion();\n'
        '  const reg = findRegisteredPluginPanel(props.pluginId, props.panelId);\n'
        '  if (!reg) {\n'
        '    return (\n'
        '      <div className="flex h-full items-center justify-center p-6 text-center text-xs text-muted-foreground">\n'
        '        插件面板 {props.pluginId}:{props.panelId} 当前未加载或已禁用。\n'
        '      </div>\n'
        '    );\n'
        '  }\n'
        '  const Component = reg.component;\n'
        '  return <Component threadRef={props.threadRef} workspaceRoot={props.workspaceRoot} />;\n'
        '}\n'
    )
    out = out + helper
    return out, "render plugin right-panel surfaces"


def _patch_thread_subagents_panel(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        'import { selectThreadRightPanelState, useRightPanelStore } from "~/rightPanelStore";',
        'import { selectThreadRightPanelState, useRightPanelStore } from "~/rightPanelStore";\n'
        'import { useRegisteredPluginPanels } from "~/plugins/pluginRuntime"; // @t3-plugin-loader-patched',
        rule_id="subagents-quick-action",
        rel_path="apps/web/src/components/chat/ThreadSubagentsPanel.tsx",
    )
    out = _replace_once(
        out,
        '        <div data-testid="thread-subagents-panel" className="flex h-full min-h-0 flex-col">',
        '        <div data-testid="thread-subagents-panel" className="flex h-full min-h-0 flex-col">\n'
        '          <PluginSubagentQuickActions threadRef={threadRef} />',
        rule_id="subagents-quick-action",
        rel_path="apps/web/src/components/chat/ThreadSubagentsPanel.tsx",
    )
    helper = (
        '\nfunction PluginSubagentQuickActions(props: { readonly threadRef: ScopedThreadRef }) {\n'
        '  const panels = useRegisteredPluginPanels(props.threadRef).filter(\n'
        '    (panel) => panel.quickActionInSubagents === true,\n'
        '  );\n'
        '  if (panels.length === 0) return null;\n'
        '  return (\n'
        '    <div className="flex flex-wrap gap-1.5 border-b px-2.5 py-2">\n'
        '      {panels.map((panel) => (\n'
        '        <Button\n'
        '          key={panel.fullId}\n'
        '          size="xs"\n'
        '          variant="outline"\n'
        '          onClick={() =>\n'
        '            useRightPanelStore.getState().openPluginPanel(props.threadRef, {\n'
        '              pluginId: panel.pluginId,\n'
        '              panelId: panel.id,\n'
        '              title: panel.title,\n'
        '            })\n'
        '          }\n'
        '        >\n'
        '          {panel.title}\n'
        '        </Button>\n'
        '      ))}\n'
        '    </div>\n'
        '  );\n'
        '}\n'
    )
    out = out + helper
    return out, "add plugin quick-open buttons to ThreadSubagentsPanel"


def _patch_copy_thread_reference(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '      case "subagents":\n      case "device":',
        '      case "subagents":\n      case "plugin": // @t3-plugin-loader-patched\n      case "device":',
        rule_id="copy-thread-ref-plugin",
        rel_path="apps/web/src/lib/copyThreadReference.ts",
    )
    return out, "handle plugin surface in copyThreadReference"


def _patch_markdown_url_transform(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        'import { parseThreadLinkHref } from "@t3tools/shared/threadLinks";',
        'import { parseThreadLinkHref } from "@t3tools/shared/threadLinks";\n'
        'import { isPluginAllowedMarkdownHref } from "../../plugins/pluginRuntime"; // @t3-plugin-loader-patched',
        rule_id="markdown-url-transform-plugin",
        rel_path="apps/web/src/components/chat/markdownUrlTransform.ts",
    )
    out = _replace_once(
        out,
        '  if (parseThreadLinkHref(href)) return href;',
        '  if (parseThreadLinkHref(href)) return href;\n'
        '  if (isPluginAllowedMarkdownHref(href)) return href;',
        rule_id="markdown-url-transform-plugin",
        rel_path="apps/web/src/components/chat/markdownUrlTransform.ts",
    )
    return out, "allow plugin markdown protocols in markdownUrlTransform"


def _patch_chat_markdown(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '  PresentationIcon,',
        '  NetworkIcon, // @t3-plugin-loader-patched\n  PresentationIcon,',
        rule_id="chat-markdown-plugin",
        rel_path="apps/web/src/components/ChatMarkdown.tsx",
    )
    has_inline_url_transform = '  if (parseThreadLinkHref(href)) return href;' in out
    if has_inline_url_transform:
        out = _replace_once(
            out,
            'import { useOpenIssueLink } from "../lib/openIssueLink";',
            'import { useOpenIssueLink } from "../lib/openIssueLink";\n'
            'import { isPluginAllowedMarkdownHref, resolvePluginMarkdownLink } from "../plugins/pluginRuntime";',
            rule_id="chat-markdown-plugin",
            rel_path="apps/web/src/components/ChatMarkdown.tsx",
        )
        out = _replace_once(
            out,
            '  if (parseThreadLinkHref(href)) return href;',
            '  if (parseThreadLinkHref(href)) return href;\n'
            '  if (isPluginAllowedMarkdownHref(href)) return href;',
            rule_id="chat-markdown-plugin",
            rel_path="apps/web/src/components/ChatMarkdown.tsx",
        )
    else:
        out = _replace_once(
            out,
            'import { useOpenIssueLink } from "../lib/openIssueLink";',
            'import { useOpenIssueLink } from "../lib/openIssueLink";\n'
            'import { resolvePluginMarkdownLink } from "../plugins/pluginRuntime";',
            rule_id="chat-markdown-plugin",
            rel_path="apps/web/src/components/ChatMarkdown.tsx",
        )
    out = _replace_once(
        out,
        '    const threadLink = href ? parseChatThreadLinkHref(href, environmentId) : null;',
        '    const pluginLink = href\n'
        '      ? resolvePluginMarkdownLink({ href, text: hastPlainTextDeep(node), threadRef: threadRef ?? null })\n'
        '      : null;\n'
        '    if (pluginLink !== null) {\n'
        '      if (\n'
        '        typeof pluginLink === "object" &&\n'
        '        "onClick" in pluginLink &&\n'
        '        typeof (pluginLink as { onClick?: unknown }).onClick === "function"\n'
        '      ) {\n'
        '        const match = pluginLink as { label?: string; onClick: () => void };\n'
        '        return (\n'
        '          <button\n'
        '            type="button"\n'
        '            data-plugin-markdown-link=""\n'
        '            onClick={match.onClick}\n'
        '            className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-border/70 bg-muted/60 px-2 py-0.5 align-baseline text-xs font-medium text-foreground transition-colors hover:bg-accent"\n'
        '          >\n'
        '            <NetworkIcon aria-hidden className="size-3 shrink-0" />\n'
        '            <span>{match.label ?? hastPlainTextDeep(node)}</span>\n'
        '          </button>\n'
        '        );\n'
        '      }\n'
        '      return pluginLink as ReactNode;\n'
        '    }\n'
        '    const threadLink = href ? parseChatThreadLinkHref(href, environmentId) : null;',
        rule_id="chat-markdown-plugin",
        rel_path="apps/web/src/components/ChatMarkdown.tsx",
    )
    return out, "allow plugin markdown protocols and custom link handlers"


def _patch_reopen_closed_view(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '    case "workflow-run":\n      return false;',
        '    case "plugin": // @t3-plugin-loader-patched\n'
        '      panels.openPluginPanel(ref, {\n'
        '        pluginId: surface.pluginId,\n'
        '        panelId: surface.panelId,\n'
        '        ...(surface.title !== undefined ? { title: surface.title } : {}),\n'
        '      });\n'
        '      break;\n'
        '    case "workflow-run":\n      return false;',
        rule_id="reopen-closed-view-plugin",
        rel_path="apps/web/src/reopenClosedView.ts",
    )
    return out, "reopen closed plugin panels cleanly"


EXISTING_FILE_PATCHES: tuple[tuple[str, str, Callable[[str], tuple[str, str]]], ...] = (
    ("client-runtime-exports", "packages/client-runtime/package.json", _patch_client_runtime_package_json),
    ("thread-inbox-hook", "packages/client-runtime/src/state/threadInbox.ts", _patch_thread_inbox),
    ("thread-status-hook", "packages/client-runtime/src/state/threadStatus.ts", _patch_thread_status),
    ("server-route-hook", "apps/server/src/server.ts", _patch_server_ts),
    ("electron-csp-loopback", "apps/desktop/src/electron/ElectronProtocol.ts", _patch_electron_protocol_csp),
    ("web-main-init", "apps/web/src/main.tsx", _patch_web_main),
    ("settings-search-plugins", "apps/web/src/components/settings/settingsSearch.ts", _patch_settings_search),
    ("settings-nav-icon", "apps/web/src/components/settings/SettingsSidebarNav.tsx", _patch_settings_sidebar_nav),
    ("settings-scope-key", "apps/web/src/routes/_chat.settings.tsx", _patch_chat_settings_route),
    ("route-tree-plugins", "apps/web/src/routeTree.gen.ts", _patch_route_tree),
    ("sidebar-hooks-sub", "apps/web/src/components/Sidebar.tsx", _patch_sidebar_tsx),
    ("sidebar-row-hook", "apps/web/src/components/sidebar/SidebarThreadRow.tsx", _patch_sidebar_thread_row),
    ("right-panel-plugin-kind", "apps/web/src/rightPanelStore.ts", _patch_right_panel_store),
    ("closed-view-plugin", "apps/web/src/closedViewStore.ts", _patch_closed_view_store),
    ("reopen-closed-view-plugin", "apps/web/src/reopenClosedView.ts", _patch_reopen_closed_view),
    ("chat-right-panel-ref", "apps/web/src/components/chat/ChatRightPanel.tsx", _patch_chat_right_panel),
    ("right-panel-tabs-plugin", "apps/web/src/components/RightPanelTabs.tsx", _patch_right_panel_tabs),
    ("right-panel-surface-plugin", "apps/web/src/components/chat/RightPanelSurfaceContent.tsx", _patch_right_panel_surface_content),
    ("subagents-quick-action", "apps/web/src/components/chat/ThreadSubagentsPanel.tsx", _patch_thread_subagents_panel),
    ("copy-thread-ref-plugin", "apps/web/src/lib/copyThreadReference.ts", _patch_copy_thread_reference),
    ("markdown-url-transform-plugin", "apps/web/src/components/chat/markdownUrlTransform.ts", _patch_markdown_url_transform),
    ("chat-markdown-plugin", "apps/web/src/components/ChatMarkdown.tsx", _patch_chat_markdown),
)


def _format_new_file_diff(rel_path: str, content: str) -> str:
    lines = content.splitlines(keepends=True)
    header = (
        f"diff --git a/{rel_path} b/{rel_path}\n"
        f"new file mode 100644\n"
        f"--- /dev/null\n"
        f"+++ b/{rel_path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
    )
    body = "".join(f"+{line}" if line.endswith("\n") else f"+{line}\n\\ No newline at end of file\n" for line in lines)
    return header + body


def _format_unified_diff(rel_path: str, original: str, patched: str) -> str:
    orig_lines = original.splitlines(keepends=True)
    new_lines = patched.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            orig_lines,
            new_lines,
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            lineterm="\n",
        )
    )
    if not diff_lines:
        return ""
    rendered = [f"diff --git a/{rel_path} b/{rel_path}\n"]
    for line in diff_lines:
        if line.endswith("\n"):
            rendered.append(line)
        else:
            rendered.append(line + "\n\\ No newline at end of file\n")
    return "".join(rendered)


def _is_already_patched(rel_path: str, content: str) -> bool:
    if rel_path.endswith(".json"):
        return '"./state/plugin-hooks"' in content
    return PLUGIN_PATCH_MARKER in content


def generate_plugin_patch(source_dir: Path) -> str:
    """Generate unified ``0003-plugin-loader.patch`` without mutating ``source_dir``."""
    root = Path(source_dir)
    chunks: list[str] = []

    for _, rel_path, content in NEW_PLUGIN_FILES:
        chunks.append(_format_new_file_diff(rel_path, content))

    for rule_id, rel_path, transform in EXISTING_FILE_PATCHES:
        file_path = root / rel_path
        if not file_path.is_file():
            raise PatchAnchorNotFoundError(
                f"[{rule_id}] {rel_path}: target file not found in {root}"
            )
        original = file_path.read_text(encoding="utf-8")
        if _is_already_patched(rel_path, original):
            raise ValueError(
                f"Source tree appears already plugin-patched ({rel_path}); pass a clean tree."
            )
        patched, _ = transform(original)
        chunk = _format_unified_diff(rel_path, original, patched)
        if chunk:
            chunks.append(chunk)

    return "".join(chunks)


def patch_plugin_loader(
    source_dir: Path,
    *,
    dry_run: bool = False,
) -> list[FilePatchResult]:
    """Create host files and apply thin plugin-loader anchors idempotently."""
    root = Path(source_dir)
    results: list[FilePatchResult] = []
    staged_writes: list[tuple[Path, str]] = []

    for rule_id, rel_path, content in NEW_PLUGIN_FILES:
        file_path = root / rel_path
        if file_path.is_file() and PLUGIN_PATCH_MARKER in file_path.read_text(encoding="utf-8", errors="replace"):
            results.append(FilePatchResult(rel_path, rule_id, False, True, "already present"))
            continue
        if not dry_run:
            staged_writes.append((file_path, content))
        results.append(
            FilePatchResult(rel_path, rule_id, True, False, "dry-run: create file" if dry_run else "create file")
        )

    for rule_id, rel_path, transform in EXISTING_FILE_PATCHES:
        file_path = root / rel_path
        if not file_path.is_file():
            raise PatchAnchorNotFoundError(
                f"[{rule_id}] {rel_path}: target file not found in {root}"
            )
        original = file_path.read_text(encoding="utf-8")
        if _is_already_patched(rel_path, original):
            results.append(FilePatchResult(rel_path, rule_id, False, True, "already patched"))
            continue
        patched, summary = transform(original)
        if not dry_run:
            staged_writes.append((file_path, patched))
        results.append(
            FilePatchResult(
                rel_path,
                rule_id,
                True,
                False,
                f"dry-run: {summary}" if dry_run else summary,
            )
        )

    for file_path, content in staged_writes:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")

    return results


__all__ = [
    "PLUGIN_PATCH_FILENAME",
    "PatchAnchorNotFoundError",
    "FilePatchResult",
    "NEW_PLUGIN_FILES",
    "EXISTING_FILE_PATCHES",
    "generate_plugin_patch",
    "patch_plugin_loader",
]
