"""Unit tests for t3-code-plugin patcher, upstream bundle chaining, and AUR export."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from t3clean.aur import export_aur_package, _render_srcinfo  # noqa: E402
from t3clean.plugin_patcher import (  # noqa: E402
    EXISTING_FILE_PATCHES,
    NEW_PLUGIN_FILES,
    PatchAnchorNotFoundError,
    generate_plugin_patch,
    patch_plugin_loader,
)
from t3clean.upstream_patches import (  # noqa: E402
    UPSTREAM_PATCH_NAMES,
    resolve_upstream_patch_bundle,
)


class PluginPatcherFixtureTests(unittest.TestCase):
    def _create_minimal_upstream_tree(self, root: pathlib.Path) -> None:
        files = {
            "packages/client-runtime/package.json": (
                '{\n  "exports": {\n'
                '    "./state/thread-status": "./src/state/threadStatus.ts",\n'
                '    "./state/other": "./src/state/other.ts"\n  }\n}\n'
            ),
            "packages/client-runtime/src/state/threadInbox.ts": (
                'import { effectiveSnoozed } from "./threadSettled.ts";\n'
                'export function isThreadWorking(thread: any) {\n'
                '  if (thread.remoteWorking) return true;\n'
                '  return false;\n}\n'
            ),
            "packages/client-runtime/src/state/threadStatus.ts": (
                'import { hasUnseenRunFailure } from "./threadSettled.ts";\n'
                'export function resolveThreadListStatus(thread: any) {\n'
                '  if (thread.remoteWorking) return "working";\n'
                '  return "ready";\n}\n'
            ),
            "apps/server/src/server.ts": (
                'import * as GuestHttp from "./guest/http.ts";\n'
                'const routes = [\n    GuestHttp.layer,\n];\n'
            ),
            "apps/desktop/src/electron/ElectronProtocol.ts": (
                '  const scriptSources = [\n    "\'self\'",\n    "\'unsafe-inline\'",\n    "\'wasm-unsafe-eval\'",\n  ];\n'
            ),
            "apps/web/src/main.tsx": (
                'import { startAppServices } from "./appInit";\n'
                'const router = startAppServices();\n'
            ),
            "apps/web/src/components/settings/settingsSearch.ts": (
                'export type SettingsPath =\n  | "/settings/labs"\n  | "/settings/about";\n'
                'export const TITLES = {\n  "/settings/labs": msg("Labs"),\n};\n'
                'const G = [\n  {\n    paths: ["/settings/maintenance", "/settings/labs", "/settings/about", "/settings/archived"],\n  }\n];\n'
                'const S = {\n  "/settings/labs": null,\n};\n'
            ),
            "apps/web/src/components/settings/SettingsSidebarNav.tsx": (
                'import {\n  PlugIcon,\n} from "lucide-react";\n'
                'const ICONS = {\n  "/settings/labs": FlaskConicalIcon,\n};\n'
            ),
            "apps/web/src/routes/_chat.settings.tsx": (
                'const contentScopeKey =\n    pathname === "/settings/tools"\n      ? environment?.environmentId : "";\n'
                'const x = (\n      singleEnvironment={\n        pathname === "/settings/tools"\n      }\n);\n'
            ),
            "apps/web/src/routeTree.gen.ts": (
                "import { Route as ChatSettingsLabsRouteImport } from './routes/_chat.settings.labs'\n"
                "const ChatSettingsLabsRoute = ChatSettingsLabsRouteImport.update({\n"
                "  id: '/labs',\n  path: '/labs',\n  getParentRoute: () => ChatSettingsRoute,\n} as any)\n"
                "interface A {\n  '/settings/labs': typeof ChatSettingsLabsRoute\n}\n"
                "interface B {\n  '/_chat/settings/labs': typeof ChatSettingsLabsRoute\n}\n"
                "type C =\n    | '/settings/labs'\n"
                "type C2 =\n    | '/settings/labs'\n"
                "type D =\n    | '/_chat/settings/labs'\n"
                "declare module X {\n    '/_chat/settings/labs': {\n"
                "      id: '/_chat/settings/labs'\n      path: '/labs'\n"
                "      fullPath: '/settings/labs'\n"
                "      preLoaderRoute: typeof ChatSettingsLabsRouteImport\n"
                "      parentRoute: typeof ChatSettingsRoute\n    }\n}\n"
                "interface E {\n  ChatSettingsLabsRoute: typeof ChatSettingsLabsRoute\n}\n"
                "const F = {\n  ChatSettingsLabsRoute: ChatSettingsLabsRoute,\n}\n"
            ),
            "apps/web/src/components/Sidebar.tsx": (
                'import { useAtomValue } from "@effect/atom-react";\n'
                '  const partition = partitionSidebarThreads({\n'
                '    clockKey: `${snoozeWakeClock}:${inboxReturnsVersion}`,\n'
                '  });\n'
            ),
            "apps/web/src/components/sidebar/SidebarThreadRow.tsx": (
                '  GitBranchIcon,\n'
                'import {\n  hasUnseenCompletion,\n  resolveThreadListRowStatus,\n'
                '  shouldRecedeThreadListRow,\n  type ThreadListStatus,\n'
                '} from "@t3tools/client-runtime/state/thread-status";\n'
                '    /** The thread works on an active goal. */\n    readonly goal: boolean;\n    readonly woke: boolean;\n'
                '          input.status === "preparing"\n            ? gt`Setting up`\n'
                '            : input.goal\n              ? gt({ context: "thread status: working on a goal" })`Goal`\n'
                '              : gt({ context: "thread status" })`Working`,\n'
                '  const isUnread = hasUnseenCompletion({ ...thread, lastVisitedAt });\n'
                '  const status = resolveThreadListRowStatus({ ...thread, lastVisitedAt });\n'
                '      : resolveThreadStatusPresentation(gt, {\n'
                '          status,\n          goal: thread.goal?.status === "active",\n'
                '          woke: isWoke,\n          unread: isUnread,\n        });\n'
                '  const durationStart =\n    status === "preparing" || status === "working"\n'
                '      ? resolveWorkingStartedAt(thread)\n      : null;\n'
                '  const shouldRecede = shouldRecedeThreadListRow({\n'
                '    status,\n    isUnread,\n    isWoke,\n    isActive: props.isActive,\n    isSelected,\n  });\n'
                '      case "subagents":\n        return subagentsBadge;\n'
            ),
            "apps/web/src/rightPanelStore.ts": (
                '  "subagents",\n  "issue",\n'
                '  | { id: "subagents"; kind: "subagents" }\n'
                '  proactiveSubagentsKey?: string;\n'
                '  open: (\n    ref: ScopedThreadRef,\n    kind: Exclude<\n'
                '      RightPanelKind,\n'
                '      "file" | "terminal" | "pull-request" | "issue" | "thread" | "linked-thread" | "workflow-run"\n'
                '    >,\n  ) => void;\n'
                '    | "linked-thread"\n    | "workflow-run"\n  >,\n): RightPanelSurface => {\n'
                '      openThread: (ref, threadId) => null,\n'
            ),
            "apps/web/src/closedViewStore.ts": (
                '    case "subagents":\n      return surface.id === surface.kind;\n'
            ),
            "apps/web/src/reopenClosedView.ts": (
                '    case "workflow-run":\n      return false;\n'
            ),
            "apps/web/src/components/chat/ChatRightPanel.tsx": (
                '      <RightPanelTabs\n        {...tabs}\n        mode="inline" />\n'
                '      <RightPanelTabs\n        {...tabs}\n        mode="sheet" />\n'
            ),
            "apps/web/src/components/RightPanelTabs.tsx": (
                '  MessagesSquare,\n'
                'import { SharedTooltipTrigger } from "~/components/ui/shared-tooltip";\n'
                '  surfaces: readonly RightPanelSurface[];\n  environmentId: EnvironmentId | null;\n'
                '  sideChatDisabledReason: string | null;\n}) {\n'
                '  const [highlight, setHighlight] = useState(-1);\n\n  const actions = [\n'
                '    ...(props.onAddSideChat\n      ? [\n          {\n'
                '            label: msg("Side chat"),\n'
                '            description: msg("Ask a side question while this thread keeps working."),\n'
                '            icon: MessagesSquare,\n'
                '            shortcut: "S",\n'
                '            available: props.sideChatAvailable && !props.sideChatDisabledReason,\n'
                '            disabledReason:\n              props.sideChatDisabledReason ?? messages(SURFACE_UNAVAILABLE_HINTS.sideChat),\n'
                '            onClick: props.onAddSideChat,\n          },\n        ]\n      : []),\n'
                '    case "subagents":\n      return resolve(msg("Subagents"));\n'
                '    case "issue":\n      return <IssueSurfaceIcon surface={surface} environmentId={environmentId} />;\n'
                '  const addSurfaceActions = [\n'
                '    ...(props.onAddSideChat\n      ? [\n          {\n'
                '            label: msg("Side chat"),\n'
                '            icon: MessagesSquare,\n'
                '            shortcut: "S",\n'
                '            available: props.sideChatAvailable === true && !props.sideChatDisabledReason,\n'
                '            disabledReason:\n              props.sideChatDisabledReason ?? messages(SURFACE_DISABLED_REASONS.sideChat),\n'
                '            onClick: props.onAddSideChat,\n          },\n        ]\n      : []),\n'
                '          <RightPanelEmptyState\n            open={props.open ?? true}\n'
            ),
            "apps/web/src/components/chat/RightPanelSurfaceContent.tsx": (
                'import { ThreadSubagentsPanel } from "./ThreadSubagentsPanel";\n'
                '    case "subagents":\n      return <ThreadSubagentsPanel key={scopedThreadKey(threadRef)} threadRef={threadRef} />;\n'
            ),
            "apps/web/src/components/chat/ThreadSubagentsPanel.tsx": (
                'import { selectThreadRightPanelState, useRightPanelStore } from "~/rightPanelStore";\n'
                '        <div data-testid="thread-subagents-panel" className="flex h-full min-h-0 flex-col">\n'
            ),
            "apps/web/src/lib/copyThreadReference.ts": (
                '      case "subagents":\n      case "device":\n'
            ),
            "apps/web/src/components/chat/markdownUrlTransform.ts": (
                'import { parseThreadLinkHref } from "@t3tools/shared/threadLinks";\n'
                'export function markdownUrlTransform(href: string) {\n'
                '  if (parseThreadLinkHref(href)) return href;\n'
                '  return href;\n'
                '}\n'
            ),
            "apps/web/src/components/ChatMarkdown.tsx": (
                '  PresentationIcon,\n'
                'import { useOpenIssueLink } from "../lib/openIssueLink";\n'
                '    const threadLink = href ? parseChatThreadLinkHref(href, environmentId) : null;\n'
            ),
        }
        for rel, content in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

    def test_patch_generation_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._create_minimal_upstream_tree(root)

            diff_text = generate_plugin_patch(root)
            for _, rel, _ in NEW_PLUGIN_FILES:
                self.assertIn(f"diff --git a/{rel} b/{rel}", diff_text)
                self.assertIn("new file mode 100644", diff_text)
            for _, rel, _ in EXISTING_FILE_PATCHES:
                self.assertIn(f"diff --git a/{rel} b/{rel}", diff_text)
            self.assertIn("rewriteRelativeEsmSpecifiers", diff_text)
            self.assertIn('action === "bundle"', diff_text)
            self.assertIn('action === "upload"', diff_text)
            self.assertIn('action === "install-url"', diff_text)
            self.assertIn("extractZipBuffer", diff_text)
            self.assertIn("extractTarBuffer", diff_text)
            self.assertIn("syncPluginToEnvironment", diff_text)
            self.assertIn("autoSyncHybridPluginsToRemotes", diff_text)
            self.assertIn("installPluginFromUrl", diff_text)
            self.assertIn("pickFolder", diff_text)
            self.assertIn("插件同步情况", diff_text)
            self.assertIn("双端插件自动同步到远端", diff_text)

            first = patch_plugin_loader(root)
            self.assertTrue(all(item.changed for item in first))
            second = patch_plugin_loader(root)
            self.assertTrue(all(item.already_patched and not item.changed for item in second))

    def test_anchor_drift_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            self._create_minimal_upstream_tree(root)
            (root / "apps/server/src/server.ts").write_text("// broken\n", encoding="utf-8")
            with self.assertRaises(PatchAnchorNotFoundError):
                generate_plugin_patch(root)

    def test_srcinfo_coexists_without_provides_or_conflicts(self) -> None:
        rendered = _render_srcinfo(
            upstream_ref="v0.1.17",
            pkgver="0.1.17",
            pkgrel=2,
            sha_source="a" * 64,
            patch_checksums=[
                ("0001-strip-telemetry.patch", "b" * 64),
                ("0002-linux-build-compat.patch", "c" * 64),
                ("0003-plugin-loader.patch", "d" * 64),
            ],
        )
        self.assertIn("pkgbase = t3-code-plugin", rendered)
        self.assertNotIn("\tprovides =", rendered)
        self.assertNotIn("\tconflicts =", rendered)
        self.assertIn("\tsource = 0003-plugin-loader.patch", rendered)
        self.assertNotIn("SKIP", rendered)

    def test_local_sibling_upstream_bundle_resolution(self) -> None:
        sibling_aur = REPO_ROOT.parent / "t3-code-no-telemetry" / "aur"
        if not all((sibling_aur / name).is_file() for name in UPSTREAM_PATCH_NAMES):
            self.skipTest("Sibling t3-code-no-telemetry/aur not present")
        bundle = resolve_upstream_patch_bundle(repo_root=REPO_ROOT)
        self.assertEqual(bundle.source_kind, "local-dir")
        for name in UPSTREAM_PATCH_NAMES:
            self.assertTrue(bundle.patches[name])


if __name__ == "__main__":
    unittest.main()
