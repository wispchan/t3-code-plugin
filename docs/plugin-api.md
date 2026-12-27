# T3 Code Plugin 开发与接口文档（`apiVersion: 1`）

本文档说明 `t3-code-plugin` 宿主提供的插件协议、前后端接口（`WebPluginHost` / `ServerPluginHost`）、安装与调试方式，以及它与官方插件方案的关系。

> **配套类型定义与完整示例插件**：参见 [`wispchan/t3-code-plugins`](https://github.com/wispchan/t3-code-plugins)（包含零运行时类型声明 `sdk/index.d.ts`，以及纯前端插件 `local.sidechat-status` 与前后端双端插件 `local.antigravity-swarm`）。

---

## 1. 与官方插件标准的关系

本宿主的插件协议**基于 T3 Code 上游实验分支 [PR #40222 (`t3code/plugin-system`)](https://github.com/pingdotgg/t3code/pull/40222) 中的文档规范（`docs/user/plugins.md`、`docs/operations/plugins.md`）和 `@t3tools/plugin-sdk` 设计**。

由于官方 PR #40222 仍处于 `Experimental / DO NOT MERGE` 状态（体量超过 1,300 个文件，将全部 37 个内置功能重写为微内核 `pluginKernel` 并内嵌 `esbuild` 编译器），短期内尚不会合入稳定版。为了在稳定版 T3 Code 上以**极薄源码补丁（`0003-plugin-loader.patch`）**持续跟进上游发版，本宿主选择了**对齐官方顶层协议的核心子集 + 少量实用扩展**：

| 维度 | 与官方 PR #40222 对齐的部分 | 本宿主的简化 / 扩展差异 |
| --- | --- | --- |
| **目录与清单** | 同样读取 `<stateDir>/plugins/<目录>/plugin.json`，字段一致（`id`、`apiVersion: 1`、`name`、`version`、`entries`、`permissions`） | 扩展支持 `configSchema`（设置页自动生成可视化配置表单） |
| **入口与生命周期** | 统一 `export function activate(host)`，`host.React`、`host.onDispose(...)`、支持不可变世代（generation）热重载 | 前端直接加载原生 ESM（`.mjs` / `.js`），不内置 `esbuild` 编译 TS/TSX；支持多文件相对 `import` |
| **前端面板与通信** | `host.panels.register` / `open` / `close`、`host.modules.load`、`host.invoke` | 不提供全组件级 `slot` 替换 / `host.builtin()`；针对常用场景提供轻量钩子：`host.markdown`、`host.threads`、`host.rightPanel`、`host.http`、`host.toast`、`host.style` |
| **后端能力** | `host.http.register`、`host.commands.register`、`host.services`、`host.http.Response`（Effect `HttpServerResponse`） | `host.http.register` 额外兼容纯 JS 对象 `{ status, contentType, headers, body }`、标准 `Response` 和直接返回 JSON；不提供 `host.events` / `host.providers` |
| **安装与多端** | 支持在 `设置 → 插件` 管理启停、热重载与多环境视图 | 额外支持目录**软链接安装**、GitHub URL / zip 一键安装，以及**双端插件自动同步到远端环境** |

简言之：**按本文档编写的插件，核心业务逻辑与目录结构天然对齐官方设计**；待官方插件系统正式合入主线后，只需薄改一层适配壳即可平滑迁移。

---

## 2. 能力范围：能做什么 vs. 不能做什么

本宿主定位为**轻量化、低侵入的薄补丁宿主**，刻意只开放高频、稳定、不易随上游改版断裂的扩展点。动手写插件前，可以先对照下面这份能力边界表判断需求是否合适：

### ✅ 可以做到什么（附示例）

| 能力方向 | 对应接口 | 典型示例 |
| --- | --- | --- |
| **注册右侧自定义面板与工作区联动** | `host.panels`、`host.rightPanel`、`host.style` | 在对话右侧增加自定义 Tab（例如 `local.antigravity-swarm` 嵌入实时 Swarm 看板，支持点击成员跳转到子会话、点击文件路径在右侧文件查看器打开并定位到指定行）；也可用于做会话笔记、日志/指标查看器、本地服务调试台 |
| **自定义协议与 Markdown 链接拦截** | `host.markdown.allowProtocols`、`registerLinkHandler` | 放行并拦截对话消息中的 `sidecar://`、`obsidian://`、`ticket://` 等自定义链接，点击后直接在右侧面板打开对应视图或触发自定义动作，而不是被 Markdown 消毒器过滤 |
| **扩展侧边栏会话状态与活跃分组** | `host.threads`（`registerActivityResolver`、`subscribeShells`、`unsettle`） | 例如 `local.sidechat-status`：当侧聊仍在运行时把父会话顶入侧边栏「工作中」分组、展示「侧聊中」标签与运行/未读角标，并在有新回复时自动把已收尾的父会话捞回活跃区；也可用来联动外部 CI/构建状态标记会话 |
| **服务端本地反代、子进程管理与自定义 RPC** | `host.http.register`、`host.commands.register`、`host.services` | 按需拉起本机/远端辅助进程（如 `swarm_board`、本地脚本或工具服务），通过 `/api/plugins/<id>/*` 做带票据鉴权的 HTTP 代理与空闲自动回收；或通过 `host.invoke` 让前端直接调用后端读写文件、查询线程上下文与运行受控命令 |
| **可视化配置表单与多端同步** | `plugin.json` 的 `configSchema`、自动同步机制 | 在 `plugin.json` 中声明布尔/文本/数字字段即可在「设置 → 插件」自动生成配置表单，改完自动保存并热重载；同时含 `web` + `server` 的双端插件在桌面端更新后可自动同步代码到已连接的远端 Linux Server |
| **读取宿主受控前端状态** | `host.modules.load` | 按需读取宿主开放的 `state/threads`、`state/entities`、`state/environments`、`rightPanelStore` 等受控模块，共享同一份 React 与 Atom 状态 |

### ❌ 目前不能做到什么（及原因）

| 限制项 | 典型反例 | 说明与替代思路 |
| --- | --- | --- |
| **不能替换或包装任意原生 React 组件（无全量 Slot）** | 不能像官方 PR #40222 那样直接替换主输入框（`chat.composer`）、消息列表、顶部标题栏，也不支持新增独立全屏页面路由（`host.routes`）或注册输入框 `/slash` 斜杠命令（`host.actions`） | 维持薄补丁可控性的有意取舍。若只是在聊天区追加极少量触发按钮，可结合 `MutationObserver` 做轻量 DOM 挂载（但可能随上游 DOM 调整需适配，不建议重度依赖） |
| **不能订阅服务端实时事件流或注册新 AI Provider** | 不能用 `host.events.on(...)` 实时拦截每条模型流式输出 / 工具调用事件，也不能用 `host.providers.register(...)` 接入新的 Agent/模型驱动 | 当前未接入官方微内核事件总线与 Provider 注册表；前端侧若仅需感知会话切换/完成状态，可改用 `host.threads.subscribeShells` |
| **前端不内置编译器，不支持裸 JSX / TS / npm bare import** | 直接在 `web.mjs` 里写 `<div>Hello</div>` 或 `import dayjs from "dayjs"` 会直接报错 | 宿主直接走浏览器原生 ESM（支持多文件相对路径 `import "./foo.mjs"`）。轻量插件直接用 `host.React.createElement`；复杂插件请在自己仓库预先打包为标准 `.mjs` 后再放入插件目录 |
| **不支持随插件分发 `node_modules` 或超大资源包** | 不能把几十 MB 的依赖树或原生二进制打进插件目录后走 URL 安装/远端同步 | 跨端同步与压缩包安装限制单插件最多 **100 个文件、解压后 ≤ 5 MiB**（远程下载包 ≤ 15 MiB），且自动跳过 `node_modules/`。服务端重度依赖请调用环境已有命令或拆分为独立本地服务 |
| **不支持移动端插件，且无 OS 级沙箱** | `entries.mobile` 不会生效；无法限制服务端插件访问本机文件或网络 | 仅面向桌面端 / Web 端及 Linux/WSL 服务端；服务端插件拥有与 T3 Server 相同的进程权限，前端插件可访问当前页面上下文，请仅安装信任来源的插件 |

---

## 3. 目录结构与 `plugin.json`

所有插件位于 T3 Code 的状态目录下（默认 `~/.t3/userdata/plugins/<目录名>/`，支持普通目录或指向本地开发目录的软链接）：

```text
~/.t3/userdata/plugins/my-plugin/
├── plugin.json      # 必填：插件清单
├── web.mjs          # 可选：前端入口（原生 ESM）
├── helpers.mjs      # 可选：前端相对 import 的子模块
└── server.mjs       # 可选：服务端入口（Node ESM）
```

### `plugin.json` 字段说明

```json
{
  "id": "local.my-plugin",
  "apiVersion": 1,
  "name": "我的插件",
  "version": "0.1.0",
  "description": "一句话说明插件用途",
  "iconUrl": "https://example.com/icon.png",
  "sourceUrl": "https://github.com/you/my-plugin",
  "entries": {
    "web": "web.mjs",
    "server": "server.mjs"
  },
  "permissions": ["ui", "client:services", "server:http", "server:commands"],
  "configSchema": [
    {
      "key": "enabledFeature",
      "type": "boolean",
      "label": "启用增强提示",
      "description": "在设置页显示的说明文字",
      "default": true
    },
    {
      "key": "refreshSeconds",
      "type": "number",
      "label": "刷新间隔（秒）",
      "default": 30
    }
  ]
}
```

- **`id`**（必填）：唯一标识，必须匹配 `^[a-z0-9][a-z0-9._-]{0,127}$`（推荐本地/自研插件使用 `local.<name>` 前缀）。
- **`apiVersion`**（必填）：固定为 `1`。
- **`name` / `version`**（必填）：显示名称与版本号字符串。
- **`entries`**（至少提供 `web` 或 `server` 之一）：相对插件根目录的入口路径，禁止绝对路径或 `..` 越界。
  - 仅含 `web` → **仅前端（UI）插件**（只在桌面端/浏览器侧运行，不需要装到远端服务器）。
  - 同时含 `web` 和 `server` → **双端插件**（前端负责渲染，服务端跑在对话所在的环境上；桌面端可自动同步到远端环境）。
  - 仅含 `server` → **仅服务端插件**。
- **`permissions`**（可选）：声明插件所需能力标签（如 `"ui"`、`"client:services"`、`"server:http"`、`"server:commands"`）。
- **`configSchema`**（可选）：声明可配置项，支持 `"boolean" | "string" | "number"` 三种类型；宿主会在「设置 → 插件」右侧自动渲染控件，并将生效值注入 `host.config`（改动后自动保存并热重载插件）。

---

## 4. 生命周期与模块规则

### 入口导出形式

`web.mjs` 和 `server.mjs` 均支持以下任意一种导出方式：

```js
// 方式 1（推荐）：具名导出
export function activate(host) {
  // 初始化逻辑...
  return () => {
    // 可选：返回清理函数（等同于调用 host.onDispose）
  };
}

// 方式 2：默认导出函数或 { activate } 对象
export default function activate(host) { /* ... */ }
// 或 export default { activate(host) { /* ... */ } };
```

- `activate(host)` 可以是同步或 `async` 函数。
- 插件被停用、修改配置、或点击重载时，宿主会按**后进先出**顺序执行所有通过 `host.onDispose(fn)`（以及 `activate` 返回值）注册的清理函数，并自动卸载该插件注入的 `<style>`、右侧面板、Markdown 链接处理器与线程状态 resolver。
- **服务端命令与 HTTP 路由必须在 `activate(host)` 执行期间同步/异步完成注册**，`activate` 返回后再调用 `register` 会抛错。

### 多文件模块规范

- **前端（`web.mjs`）**：
  - 直接运行在浏览器/Electron 原生 ESM 环境，**无打包编译步骤**（请写标准 JS/ESM，使用 `host.React.createElement` 构建 UI，不要直接写未编译的 JSX 或 bare package import 如 `import React from "react"`）。
  - **支持多文件相对导入**（`import ... from "./foo.mjs"`、`export ... from "./bar.mjs"`、`import("./baz.mjs")`）。宿主会自动将鉴权 `wsTicket` 与热重载版本参数 `rev` 透传到所有相对子模块请求上。
- **服务端（`server.mjs`）**：
  - 运行在 T3 Server 的 Node.js ESM 环境，可使用 Node 内置模块（如 `node:fs`、`node:child_process`、`node:path`）及相对路径子模块。
  - 宿主通过带版本号的缓存副本实现**世代热重载**：新世代激活失败时会保留报错状态，已有的进行中请求执行完成后才会销毁旧世代。
- **跨端同步 / 压缩包安装限制**：单个插件包最多 `100` 个文件、解压后总大小不超过 `5 MiB`（远程下载压缩包不超过 `15 MiB`），自动跳过 `.git`、`node_modules` 等目录。

---

## 5. 前端接口参考（`WebPluginHost`）

`web.mjs` 的 `activate(host)` 收到的 `host` 对象包含以下成员：

### 基础属性与通用工具

| 成员 | 类型 / 签名 | 说明 |
| --- | --- | --- |
| `host.React` | `typeof React` | 宿主共享的 React 实例（使用 `host.React.createElement`、`useState`、`useEffect` 等） |
| `host.environmentId` | `string` | 当前主环境 ID |
| `host.manifest` | `PluginManifest` | 当前插件的 `plugin.json` 内容 |
| `host.config` | `Record<string, unknown>` | 合并了 `configSchema` 默认值与用户保存值的当前配置 |
| `host.style(css)` | `(css: string) => void` | 注入 `<style>` 样式标签，插件卸载/重载时自动移除 |
| `host.onDispose(fn)` | `(fn: () => void) => void` | 注册卸载清理回调 |
| `host.toast` | `{ success, error, info }` | 弹出宿主 Toast 提示：`host.toast.info(title, description?)` |

### `host.panels` — 右侧自定义面板

在对话右侧面板（与终端、文件、子代理并列）注册自定义 Tab：

```js
host.panels.register([
  {
    id: "notes",                         // 面板 ID（完整 ID 自动带 pluginId 前缀）
    title: "会话笔记",                     // Tab 标题
    description: "查看当前会话的扩展信息",   // 可选：添加面板菜单里的描述
    shortcut: "N",                       // 可选：快捷键提示文案
    icon: "📝",                          // 可选：Emoji 字符串或 React 图标组件
    quickActionInSubagents: false,       // 可选：是否在「子代理」面板顶部展示快捷按钮
    available: ({ threadRef }) => true,  // 可选：按当前会话控制是否可用
    component({ threadRef, workspaceRoot }) {
      const h = host.React.createElement;
      return h("div", { style: { padding: 12 } }, `Thread: ${threadRef.threadId}`);
    },
  },
]);

// 编程式打开 / 关闭面板
host.panels.open(threadRef, "notes", {
  proactiveKey: "auto-open-key", // 可选：同一 key 仅自动打开一次（用户手动关闭后不反复弹出）
  activateExisting: true,        // 可选：面板已存在时是否切换到该 Tab
});
host.panels.close(threadRef, "notes");
```

### `host.rightPanel` — 操作原生右侧面板与输入框

- `host.rightPanel.openThread(parentThreadRef, childThreadId)`：在右侧打开指定子会话。
- `host.rightPanel.openFile(threadRef, relativePath, revealLine?)`：在右侧文件查看器打开工作区文件并可选定位到行号。
- `host.rightPanel.focusMainComposer()`：将焦点切回主对话输入框。

### `host.markdown` — 自定义协议与 Markdown 链接拦截

```js
// 放行自定义协议（默认 Markdown sanitizer 会过滤非 http/https 协议）
host.markdown.allowProtocols(["myproto:"]);

// 拦截链接渲染与点击（返回 null/undefined 表示交给默认渲染）
const unregister = host.markdown.registerLinkHandler(({ href, text, threadRef }) => {
  if (!href.startsWith("myproto://")) return null;
  return {
    label: text || "打开自定义视图",
    onClick: () => {
      if (threadRef) host.panels.open(threadRef, "notes");
    },
  };
});
```

### `host.threads` — 会话列表状态钩子

适用于根据外部/侧聊状态影响侧边栏会话分组、标签与角标（`local.sidechat-status` 即基于此组接口实现）：

- `host.threads.registerActivityResolver(resolver)`：为每个会话计算附加活跃状态，返回 `PluginThreadActivity | null | undefined`：
  ```ts
  interface PluginThreadActivity {
    working?: boolean;        // 为 true 时将父会话置入「工作中」状态
    onlyWorking?: boolean;    // 仅当会话本身未工作时生效
    label?: string;           // 覆盖状态文案（如 "侧聊中"）
    startedAt?: string | null;// 计时起点 ISO 时间戳
    runningCount?: number;    // 运行中子任务角标数
    unseenCount?: number;     // 未读完成角标数
    badgeLabel?: string;      // 角标提示文本
  }
  ```
- `host.threads.notifyActivityChanged()`：主动通知侧边栏重新计算所有会话状态。
- `host.threads.getAllShells()` / `host.threads.subscribeShells(listener)`：读取或订阅所有已连接环境的会话摘要列表（`subscribeShells` 会立即回调一次当前快照，并在插件销毁时自动取消订阅）。
- `host.threads.getLastVisitedAt(threadRef)`：获取会话上次访问时间（ISO 字符串或 `null`）。
- `host.threads.unsettle(threadRef)`：将已归档/已收尾的会话重新捞回活跃列表，返回 `Promise<boolean>`。

### `host.modules` — 按需加载宿主受控模块

- `host.modules.ids()`：列出当前开放的宿主内部模块 ID：
  - `"state/environments"`
  - `"state/entities"`
  - `"state/threads"`
  - `"state/session"`
  - `"rpc/atomRegistry"`
  - `"rightPanelStore"`
  - `"@t3tools/client-runtime/state/deviceHubAccess"`
- `await host.modules.load(id)`：异步加载上述模块，共享宿主同一份状态与 Atom 注册表。

### `host.invoke` 与 `host.http` — 调用服务端插件

- `await host.invoke(method, input?, { environmentId? })`：调用当前插件在目标环境（默认主环境）通过 `serverHost.commands.register(method, ...)` 注册的服务端命令，直接返回结果 JSON。
- `await host.http.fetch(environmentId, subPath, init?)`：向指定环境的 `/api/plugins/<pluginId><subPath>` 发起已鉴权 HTTP 请求（自动附带 `wsTicket` / cookie 凭据）。
- `await host.http.resolveAccess(environmentId, refresh?)` 与 `host.http.buildUrl(access, subPath)`：获取底层访问凭据并拼出可直接用于 `<iframe src>`、`<img src>` 或 WebSocket 的带票据 URL。

---

## 6. 服务端接口参考（`ServerPluginHost`）

`server.mjs` 的 `activate(host)` 收到的 `host` 对象包含以下成员：

### 基础属性与清理

| 成员 | 类型 / 签名 | 说明 |
| --- | --- | --- |
| `host.id` | `string` | 插件 ID |
| `host.manifest` | `PluginManifest` | 当前插件清单 |
| `host.stateDir` | `string` | 当前环境的 T3 状态目录（如 `~/.t3/userdata`） |
| `host.pluginDir` | `string` | 当前插件的真实目录路径（已解析软链接） |
| `host.config` | `Record<string, unknown>` | 当前生效配置 |
| `host.onDispose(fn)` | `(fn: () => void \| Promise<void>) => void` | 注册卸载/热重载清理函数（可异步） |

### `host.commands.register(name, handler)` — 注册 RPC 命令

供前端通过 `host.invoke(name, input, { environmentId })` 调用：

```js
// 写法 A：直接传函数
host.commands.register("ping", async (input) => {
  return { ok: true, echo: input, now: Date.now() };
});

// 写法 B：兼容官方 { run } 对象写法
host.commands.register("ping", {
  run: async (input) => ({ ok: true, echo: input }),
});
```

### `host.http.register(method, routePath, handler)` — 注册 HTTP 路由

路由自动挂载在 `/api/plugins/<pluginId>` 之下，支持精确路径与通配前缀 `/*`，`method` 支持 `GET`、`POST`、`PUT`、`PATCH`、`DELETE`、`OPTIONS` 以及 `"ALL"`：

```js
host.http.register("GET", "/health", () => ({ ok: true }));

host.http.register("ALL", "/proxy/*", async (ctx) => {
  // ctx 字段：
  // - ctx.method      : 大写 HTTP 方法
  // - ctx.url         : 完整 URL 对象
  // - ctx.pathname    : 原始请求路径
  // - ctx.subPath     : 去掉 /api/plugins/<pluginId> 后的子路径（如 "/proxy/foo"）
  // - ctx.query       : Record<string, string>
  // - ctx.headers     : Record<string, string | undefined>
  // - ctx.wsTicket    : string | null（当前请求的鉴权票据）
  // - ctx.readBody()  : Promise<Uint8Array>
  // - ctx.readJson()  : Promise<unknown>
  // - ctx.request     : 底层 Effect HttpServerRequest（高级用法）

  return {
    status: 200,
    contentType: "text/plain; charset=utf-8",
    headers: { "cache-control": "no-store" },
    body: `Hello from ${ctx.subPath}`,
  };
});
```

`handler` 返回值支持以下 **4 种格式**（宿主自动转换）：
1. **Effect `HttpServerResponse`**（可通过 `host.http.Response` 构造，兼容官方写法）。
2. **Web 标准 `Response`**（`new Response(...)`）。
3. **纯对象响应**：`{ status?: number, contentType?: string, headers?: Record<string, string>, body?: string | Uint8Array | unknown | null }`。
4. **任意 JSON 值**：自动以 `200 OK` + `application/json` + `Cache-Control: no-store` 返回。

### `host.services` — 查询宿主线程上下文

- `await host.services.resolveThreadContext(threadId)`：查询会话元信息、所属 coordinator 会话、子代理列表以及关联的 Antigravity 会话目录信息（若适用），找不到时返回 `null`。
- `await host.services.getThread(threadId)`：返回 `{ id, title, providerInstanceId, lineage } | null`。
- `host.services.getStateDir()`：返回当前环境的 `stateDir`。

---

## 7. 5 分钟最小可运行示例

创建目录 `~/my-hello-plugin/`，放入以下三个文件：

**1. `plugin.json`**
```json
{
  "id": "local.hello-demo",
  "apiVersion": 1,
  "name": "Hello Demo",
  "version": "0.1.0",
  "description": "最小双端插件示例",
  "entries": {
    "web": "web.mjs",
    "server": "server.mjs"
  },
  "permissions": ["ui", "server:commands"],
  "configSchema": [
    {
      "key": "greeting",
      "type": "string",
      "label": "问候语前缀",
      "default": "Hello"
    }
  ]
}
```

**2. `server.mjs`**
```js
export function activate(host) {
  host.commands.register("greet", async (input) => {
    const prefix = String(host.config.greeting || "Hello");
    const thread = input?.threadId
      ? await host.services.getThread(input.threadId)
      : null;
    return {
      message: `${prefix}, ${thread?.title || input?.threadId || "T3 Code"}!`,
      stateDir: host.stateDir,
    };
  });
}
```

**3. `web.mjs`**
```js
export function activate(host) {
  const h = host.React.createElement;

  function HelloPanel({ threadRef }) {
    const [text, setText] = host.React.useState("点击按钮调用服务端命令");
    const onClick = async () => {
      try {
        const res = await host.invoke(
          "greet",
          { threadId: threadRef.threadId },
          { environmentId: threadRef.environmentId },
        );
        setText(`${res.message}\nstateDir: ${res.stateDir}`);
      } catch (err) {
        host.toast.error("调用失败", String(err));
      }
    };

    return h(
      "div",
      { style: { padding: 16, display: "flex", flexDirection: "column", gap: 12 } },
      h("button", { onClick, style: { width: "fit-content" } }, "测试 host.invoke"),
      h("pre", { style: { margin: 0, whiteSpace: "pre-wrap" } }, text),
    );
  }

  host.panels.register([
    {
      id: "hello",
      title: "Hello Demo",
      description: "最小前后端通信演示面板",
      component: HelloPanel,
    },
  ]);
}
```

### 本地加载与调试
1. 打开 T3 Code → **设置 → 插件** → 点击「从本地目录安装」，选中 `~/my-hello-plugin/`（推荐选**软链接安装**，便于边改边热重载）。
2. 在左侧列表开启该插件开关；进入任意会话后，在右侧面板的 `+` 菜单即可打开 **Hello Demo**。
3. 修改代码后点击插件详情页的「重载」即可立即生效；如果连着远端环境（如 Linux Server），开启「双端插件自动同步到远端」后，代码指纹变化会自动推送到远端并热重载。
