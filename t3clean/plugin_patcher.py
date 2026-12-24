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
  readonly working?: boolean;
  readonly onlyWorking?: boolean;
  readonly label?: string;
  readonly startedAt?: string | null;
  readonly runningCount?: number;
  readonly unseenCount?: number;
  readonly badgeLabel?: string;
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
      merged = {
        ...merged,
        ...next,
        working: Boolean(merged.working || next.working),
        onlyWorking: Boolean(merged.onlyWorking ?? next.onlyWorking),
        runningCount: (merged.runningCount ?? 0) + (next.runningCount ?? 0),
        unseenCount: (merged.unseenCount ?? 0) + (next.unseenCount ?? 0),
        startedAt: merged.startedAt ?? next.startedAt ?? null,
        label: next.label ?? merged.label,
        badgeLabel: next.badgeLabel ?? merged.badgeLabel,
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

import {
  AuthOrchestrationReadScope,
  AuthSettingsWriteScope,
  isProviderNativeSubagentThread,
  ThreadId,
} from "@t3tools/contracts";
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
const ALLOWED_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"] as const;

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
  return {
    manifest: gen.manifest,
    enabled: gen.enabled,
    status: gen.status,
    revision: gen.revision,
    ...(gen.error ? { error: gen.error } : {}),
    installKind: gen.installKind,
    symlinkTarget: gen.symlinkTarget,
    config: gen.config,
    hasWebEntry: Boolean(gen.manifest.entries?.web),
    hasServerEntry: Boolean(gen.manifest.entries?.server),
    webEntryUrl: gen.manifest.entries?.web
      ? `${PLUGINS_ROUTE_PREFIX}/_host/entry/${encodeURIComponent(gen.pluginId)}`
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
    const revision = ++revisionCounter;

    const gen: ActiveGeneration = {
      pluginId: id,
      dirName: record.dirName,
      pluginDir: record.pluginDir,
      realDir: record.realDir,
      manifest: record.manifest,
      installKind: record.installKind,
      symlinkTarget: record.symlinkTarget,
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
          const webFile = yield* Effect.promise(() =>
            resolveContainedFile(gen.realDir, gen.manifest.entries!.web!),
          );
          if (!webFile) {
            return HttpServerResponse.text("Plugin web entry missing", {
              status: 404,
              headers: NO_STORE_HEADERS,
            });
          }
          const bytes = yield* Effect.promise(() => NodeFSP.readFile(webFile));
          return HttpServerResponse.uint8Array(new Uint8Array(bytes), {
            status: 200,
            contentType: "text/javascript; charset=utf-8",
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

        // All mutating host endpoints require settings-write scope.
        yield* authenticateMediaRequest(AuthSettingsWriteScope);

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
            return manifest.id;
          }).pipe(
            Effect.map((id) => ({ ok: true as const, id })),
            Effect.catch((err) => Effect.succeed({ ok: false as const, error: errorMessage(err) })),
          );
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
    ...ALLOWED_METHODS.map((method) =>
      HttpRouter.add(method, `${PLUGINS_ROUTE_PREFIX}/*`, handleRequest()),
    ),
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
import { ThreadId, type EnvironmentId, type ProjectId, type ScopedThreadRef } from "@t3tools/contracts";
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

export interface PluginStatusEntry {
  readonly manifest: PluginManifest;
  readonly enabled: boolean;
  readonly status: "active" | "disabled" | "error";
  readonly revision: number;
  readonly error?: string;
  readonly installKind: "symlink" | "directory";
  readonly symlinkTarget: string | null;
  readonly config: Record<string, unknown>;
  readonly hasWebEntry: boolean;
  readonly hasServerEntry: boolean;
  readonly webEntryUrl: string | null;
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
const runtimeListeners = new Set<() => void>();
let runtimeVersion = 0;

const registeredPanels = new Map<string, RegisteredPluginPanel>();
const allowedMarkdownProtocols = new Map<string, Set<string>>();
const markdownLinkHandlers = new Map<string, PluginMarkdownLinkHandler>();
const loadedWebPlugins = new Map<string, LoadedWebPlugin>();
const clientWebErrors = new Map<string, string>();
let runtimeStarted = false;
let syncChain: Promise<void> = Promise.resolve();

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
        const entryBase = `${access.httpBase.replace(/\/+$/, "")}/_host/entry/${encodeURIComponent(id)}?rev=${entry.revision}&t=${Date.now()}`;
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
  };

  syncChain = syncChain.then(run, run);
  return syncChain;
}

export function startPluginRuntime(): void {
  if (runtimeStarted) return;
  runtimeStarted = true;
  (window as unknown as { __T3_PLUGIN_RUNTIME__?: unknown }).__T3_PLUGIN_RUNTIME__ = {
    sync: syncLocalWebPlugins,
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
import { useCallback, useEffect, useState } from "react";
import { RefreshCwIcon, PlusIcon, Trash2Icon, BlocksIcon } from "lucide-react";

import { usePrimaryEnvironmentId } from "../../state/environments";
import {
  fetchPluginBootstrap,
  getClientWebError,
  postPluginHostAction,
  syncLocalWebPlugins,
  usePluginRuntimeVersion,
  type PluginBootstrapPayload,
  type PluginStatusEntry,
} from "../../plugins/pluginRuntime";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Switch } from "../ui/switch";
import { toastManager } from "../ui/toast";
import { useSettingsScope } from "./SettingsScopeContext";
import { SettingsPageContainer, SettingsSection } from "./settingsLayout";

function PluginCard(props: {
  readonly entry: PluginStatusEntry;
  readonly isPrimary: boolean;
  readonly busy: boolean;
  readonly onToggle: (enabled: boolean) => void;
  readonly onReload: () => void;
  readonly onUninstall: () => void;
  readonly onSaveConfig: (config: Record<string, unknown>) => void;
}) {
  const { entry } = props;
  const webError = props.isPrimary ? getClientWebError(entry.manifest.id) : null;
  const combinedError = entry.error ?? webError;
  const [draftConfig, setDraftConfig] = useState<Record<string, unknown>>(entry.config);

  useEffect(() => {
    setDraftConfig(entry.config);
  }, [entry.config, entry.revision]);

  const statusVariant = combinedError
    ? "destructive"
    : entry.enabled
      ? "default"
      : "secondary";
  const statusLabel = combinedError ? "报错" : entry.enabled ? "运行中" : "已禁用";

  return (
    <div className="flex flex-col gap-3 rounded-lg border bg-card p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-sm">{entry.manifest.name}</span>
            <Badge variant="outline" className="font-mono text-[11px]">
              {entry.manifest.id}
            </Badge>
            <span className="text-xs text-muted-foreground">v{entry.manifest.version}</span>
            <Badge variant={statusVariant} className="text-[11px]">
              {statusLabel}
            </Badge>
            {entry.hasWebEntry ? (
              <Badge variant="outline" className="text-[10px]">
                Web
              </Badge>
            ) : null}
            {entry.hasServerEntry ? (
              <Badge variant="outline" className="text-[10px]">
                Server
              </Badge>
            ) : null}
            {entry.installKind === "symlink" ? (
              <Badge variant="secondary" className="text-[10px]">
                软链开发
              </Badge>
            ) : null}
          </div>
          {entry.manifest.description ? (
            <p className="text-xs text-muted-foreground">{entry.manifest.description}</p>
          ) : null}
          {entry.symlinkTarget ? (
            <p className="truncate font-mono text-[11px] text-muted-foreground">
              → {entry.symlinkTarget}
            </p>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Switch
            checked={entry.enabled}
            disabled={props.busy}
            onCheckedChange={(checked) => props.onToggle(Boolean(checked))}
          />
          <Button
            size="xs"
            variant="outline"
            disabled={props.busy}
            onClick={props.onReload}
          >
            <RefreshCwIcon className="size-3.5" />
            重载
          </Button>
          <Button
            size="xs"
            variant="ghost"
            disabled={props.busy}
            onClick={props.onUninstall}
          >
            <Trash2Icon className="size-3.5" />
          </Button>
        </div>
      </div>

      {combinedError ? (
        <details className="rounded-md border border-destructive/40 bg-destructive/5 p-2 text-xs">
          <summary className="cursor-pointer font-medium text-destructive">
            查看错误详情
          </summary>
          <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap font-mono text-[11px]">
            {combinedError}
          </pre>
        </details>
      ) : null}

      {entry.manifest.configSchema && entry.manifest.configSchema.length > 0 ? (
        <div className="space-y-2 border-t pt-3">
          {entry.manifest.configSchema.map((field) => {
            const value = draftConfig[field.key] ?? field.default;
            return (
              <div key={field.key} className="flex items-center justify-between gap-4 text-xs">
                <div className="min-w-0">
                  <div className="font-medium">{field.label ?? field.key}</div>
                  {field.description ? (
                    <div className="text-muted-foreground">{field.description}</div>
                  ) : null}
                </div>
                {field.type === "boolean" ? (
                  <Switch
                    checked={Boolean(value)}
                    onCheckedChange={(checked) =>
                      setDraftConfig((prev) => ({ ...prev, [field.key]: Boolean(checked) }))
                    }
                  />
                ) : (
                  <Input
                    className="h-7 w-44 text-xs"
                    type={field.type === "number" ? "number" : "text"}
                    value={value === undefined ? "" : String(value)}
                    onChange={(event) => {
                      const raw = event.target.value;
                      setDraftConfig((prev) => ({
                        ...prev,
                        [field.key]: field.type === "number" ? Number(raw) : raw,
                      }));
                    }}
                  />
                )}
              </div>
            );
          })}
          <div className="flex justify-end">
            <Button
              size="xs"
              variant="secondary"
              disabled={props.busy}
              onClick={() => props.onSaveConfig(draftConfig)}
            >
              保存配置
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

export function PluginsSettingsPanel() {
  usePluginRuntimeVersion();
  const primaryEnvironmentId = usePrimaryEnvironmentId();
  const { environment } = useSettingsScope();
  const targetEnvironmentId = environment?.environmentId ?? primaryEnvironmentId;
  const isPrimary = targetEnvironmentId !== null && targetEnvironmentId === primaryEnvironmentId;

  const [data, setData] = useState<PluginBootstrapPayload | null>(null);
  const [unsupported, setUnsupported] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [sourcePath, setSourcePath] = useState("");
  const [installMode, setInstallMode] = useState<"symlink" | "copy">("symlink");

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

  const runAction = async (
    action: "toggle" | "reload" | "config" | "install" | "uninstall",
    payload: Record<string, unknown>,
    successTitle: string,
    forceReloadWeb = false,
  ) => {
    if (!targetEnvironmentId) return;
    setBusy(true);
    try {
      const next = await postPluginHostAction(targetEnvironmentId, action, payload);
      setData(next);
      if (isPrimary) {
        await syncLocalWebPlugins({ forceReload: forceReloadWeb });
      }
      toastManager.add({ type: "success", title: successTitle });
      if (action === "install") setSourcePath("");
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

  return (
    <SettingsPageContainer>
      <SettingsSection
        title="插件"
        description="管理本地与远程环境上的 T3 Code 插件（兼容 plugin.json apiVersion: 1）。"
      >
        {!targetEnvironmentId ? (
          <p className="text-sm text-muted-foreground">当前没有已连接的环境。</p>
        ) : unsupported ? (
          <div className="rounded-lg border bg-card p-4 text-sm text-muted-foreground">
            <div className="flex items-center gap-2 font-medium text-foreground">
              <BlocksIcon className="size-4" />
              该环境未安装插件宿主
            </div>
            <p className="mt-1 text-xs">
              远程环境 <span className="font-mono">{environment?.label ?? targetEnvironmentId}</span>{" "}
              尚未运行 t3-code-plugin 服务端。本机启用的纯前端插件（如侧聊状态）仍会对其会话生效。
            </p>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
              <div className="min-w-0">
                <span className="text-muted-foreground">插件目录：</span>
                <span className="font-mono">{data?.stateDirPluginsPath ?? "读取中..."}</span>
              </div>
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

            {error ? (
              <div className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">
                {error}
              </div>
            ) : null}

            <div className="space-y-2 rounded-lg border bg-card p-4">
              <div className="text-sm font-medium">添加本地插件</div>
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  className="min-w-64 flex-1 font-mono text-xs"
                  placeholder="/home/ke/Desktop/code-chat/t3-code-plugins/plugins/sidechat-status"
                  value={sourcePath}
                  onChange={(event) => setSourcePath(event.target.value)}
                />
                <select
                  className="h-9 rounded-md border bg-background px-2 text-xs"
                  value={installMode}
                  onChange={(event) =>
                    setInstallMode(event.target.value === "copy" ? "copy" : "symlink")
                  }
                >
                  <option value="symlink">软链（开发推荐）</option>
                  <option value="copy">复制</option>
                </select>
                <Button
                  size="sm"
                  disabled={busy || !sourcePath.trim()}
                  onClick={() =>
                    void runAction(
                      "install",
                      { sourcePath: sourcePath.trim(), mode: installMode },
                      "已添加插件",
                      true,
                    )
                  }
                >
                  <PlusIcon className="size-3.5" />
                  添加
                </Button>
              </div>
            </div>

            {data && data.plugins.length === 0 && (data.errors?.length ?? 0) === 0 ? (
              <div className="rounded-lg border border-dashed p-6 text-center text-xs text-muted-foreground">
                暂无已安装插件。填入本地插件目录点击“添加”，或将插件软链至{" "}
                <span className="font-mono">{data.stateDirPluginsPath}</span>。
              </div>
            ) : null}

            <div className="space-y-3">
              {data?.plugins.map((entry) => (
                <PluginCard
                  key={entry.manifest.id}
                  entry={entry}
                  isPrimary={isPrimary}
                  busy={busy}
                  onToggle={(enabled) =>
                    void runAction(
                      "toggle",
                      { id: entry.manifest.id, enabled },
                      enabled ? `已启用 ${entry.manifest.name}` : `已禁用 ${entry.manifest.name}`,
                      true,
                    )
                  }
                  onReload={() =>
                    void runAction(
                      "reload",
                      { id: entry.manifest.id },
                      `已重载 ${entry.manifest.name}`,
                      true,
                    )
                  }
                  onUninstall={() =>
                    void runAction(
                      "uninstall",
                      { id: entry.manifest.id },
                      `已移除 ${entry.manifest.name}`,
                      true,
                    )
                  }
                  onSaveConfig={(config) =>
                    void runAction(
                      "config",
                      { id: entry.manifest.id, config },
                      `已保存 ${entry.manifest.name} 配置`,
                      true,
                    )
                  }
                />
              ))}
            </div>

            {data?.errors && data.errors.length > 0 ? (
              <div className="space-y-2">
                <div className="text-xs font-medium text-destructive">无法加载的插件目录</div>
                {data.errors.map((errEntry) => (
                  <div
                    key={errEntry.dirName}
                    className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-xs"
                  >
                    <div className="font-mono font-medium">{errEntry.dirName}</div>
                    <pre className="mt-1 whitespace-pre-wrap font-mono text-[11px]">
                      {errEntry.error}
                    </pre>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        )}
      </SettingsSection>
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
        '  surfaces: readonly RightPanelSurface[];\n  environmentId: EnvironmentId | null;\n  threadRef?: import("@t3tools/contracts").ScopedThreadRef | null | undefined;',
        rule_id="right-panel-tabs-plugin",
        rel_path="apps/web/src/components/RightPanelTabs.tsx",
    )
    out = _replace_once(
        out,
        '  sideChatDisabledReason: string | null;\n}) {',
        '  sideChatDisabledReason: string | null;\n  threadRef?: import("@t3tools/contracts").ScopedThreadRef | null | undefined;\n}) {',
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
        '      label: panel.title as unknown as ReturnType<typeof msg>,\n'
        '      description: (panel.description ?? "") as unknown as ReturnType<typeof msg>,\n'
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
        '      label: panel.title as unknown as ReturnType<typeof msg>,\n'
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


def _patch_chat_markdown(source: str) -> tuple[str, str]:
    out = _replace_once(
        source,
        '  PresentationIcon,',
        '  NetworkIcon, // @t3-plugin-loader-patched\n  PresentationIcon,',
        rule_id="chat-markdown-plugin",
        rel_path="apps/web/src/components/ChatMarkdown.tsx",
    )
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
    out = _replace_once(
        out,
        '    const threadLink = href ? parseChatThreadLinkHref(href, environmentId) : null;',
        '    const pluginLink = href\n'
        '      ? resolvePluginMarkdownLink({ href, text: hastPlainTextDeep(node), threadRef })\n'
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
        '      return pluginLink;\n'
        '    }\n'
        '    const threadLink = href ? parseChatThreadLinkHref(href, environmentId) : null;',
        rule_id="chat-markdown-plugin",
        rel_path="apps/web/src/components/ChatMarkdown.tsx",
    )
    return out, "allow plugin markdown protocols and custom link handlers"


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
    ("chat-right-panel-ref", "apps/web/src/components/chat/ChatRightPanel.tsx", _patch_chat_right_panel),
    ("right-panel-tabs-plugin", "apps/web/src/components/RightPanelTabs.tsx", _patch_right_panel_tabs),
    ("right-panel-surface-plugin", "apps/web/src/components/chat/RightPanelSurfaceContent.tsx", _patch_right_panel_surface_content),
    ("subagents-quick-action", "apps/web/src/components/chat/ThreadSubagentsPanel.tsx", _patch_thread_subagents_panel),
    ("copy-thread-ref-plugin", "apps/web/src/lib/copyThreadReference.ts", _patch_copy_thread_reference),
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
