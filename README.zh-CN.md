# joLink Runtime

[English](README.md) | 简体中文

**专为 AI 编程 Agent 打造的轻量级 Java IDE。**

为自主 Java 开发补齐运行验证闭环。

> 第一原则：通过真实运行减少不确定性。

joLink 不提供编辑器界面，而是通过 MCP，将增量编译、测试、应用运行和断点调试能力
交给你现有的 Agent，让它不只修改代码，还能运行程序、检查真实状态，并验证自己的修改。

修改后复用编译状态，通过增量编译和 HotSwap 减少重复全量编译与重启的等待。
当测试、日志和接口响应不足以解释问题时，还可以使用断点、异常事件、调用栈和变量。

免费、本地运行。不需要 joLink 账号、额外模型 API Key 或另外启动一个编程 Agent。
使用你现有的 Agent，通过 MCP 接入。

## 安装

1. 在你使用的编程 Agent 中**新开一个对话窗口**。
2. 点击下方代码块右上角的复制按钮，将整段提示词粘贴到对话框中并发送。

```text
按照这份文档：
https://github.com/L1ch404/jolink-runtime/blob/main/INSTALL.zh-CN.md
只读公共流程和当前客户端对应的那一份分册，为我安装 joLink MCP。
为该 Agent 启用可选的本地 Java 项目发现 Hook：优先在第 1、6、11… 轮提醒，不支持时仅在会话启动时提醒。
默认用户级安装，只安装当前客户端支持的组件，不写全局规则，保留已有配置。
检查已保存的配置和已选组件。如需我审核或重新加载，请停止并告诉我怎么做，
把连接和加载验证留到新会话。
```

> [!NOTE]
> 完整提示词会在支持的客户端注册用户级命令 Hook。它在消息提交或会话启动时检查本地项目目录，
> 发现 Maven、Gradle 或 Java 源码目录时，按上述频率给模型一条简短提示。脚本不保存或上传对话，也不运行测试。
> joLink 启动时只从包内更新已安装且未修改的 Hook 脚本，不改客户端配置。

3. 如有提示，先审核 Hook，再按需重连 MCP 或重启客户端。在 Java 项目中新建对话后，可以发送：

```text
验证当前客户端已经配置的 joLink MCP，不要重新安装。
调用当前客户端暴露的 joLink 状态查询工具一次。
如果安装了发现 Hook，通过客户端的 Hook 列表或日志检查审核和触发状态。
无法确认加载的部分请说明后停止，不要另写验证脚本。不启动应用、不运行测试。
```

安装指南覆盖 Codex、Claude Code、Cursor、VS Code/Copilot、CodeBuddy、Gemini CLI、OpenCode、Cline、Roo Code、Windsurf 和 Kiro。
MCP 通过 `uvx jolink-runtime@latest` 提供执行能力。
[发现 Hook](src/jolink_runtime/discovery_hook.py) 只做提醒，不能替代 MCP 或证明它已连接。
没有合适 Hook 的客户端仍可使用 MCP。旧版已安装的全局规则不会自动删除。

## 为什么需要 joLink

### 什么时候不需要使用 joLink

如果你的项目体量较小，原生 `mvn test` 只需 3～5 秒就能跑完，**请不要使用 joLink**。直接让 Coding Agent 在终端里执行标准的 Maven/Gradle 命令更简单，也没有任何后台常驻开销。

**joLink 专为重型 Java 工程与性能受限的运行环境打造：**
- 全量 `mvn test` 或多模块构建动辄耗时**数分钟**，而非几秒；
- 每次修改验证循环中，冷启动 Spring Boot 应用需要 **30 秒以上**；
- Coding Agent 运行在没有桌面 IDE 的**无头 Linux 环境或容器沙箱**中。

在这类工程中，持久化的 JDT 增量编译与 HotSwap 可将单次隔离测试从 **2～3 分钟压缩至十几秒**，并将纯方法体修改的生效时间缩短到 **1 秒左右**。

读懂源码不等于知道它实际如何运行。joLink 希望把开发循环变成：

```text
修改代码 → 增量编译 → 测试/启动 → 观察实际行为 → 继续修改
```

适合的场景包括：反复修改 Java 后验证测试、应用启动缓慢而希望保留编译状态、接口行为
和源码推断不一致，以及需要运行时证据来定位问题。

不要求每个问题都使用调试器。先选择最便宜且有用的证据：所选测试、应用状态、日志或
实际响应；需要时再检查断点、异常、调用栈和变量。

## MCP 工具

V2 直接按意图选择工具。升级后请重新连接 MCP，刷新客户端缓存的工具列表。旧的四工具调用方式不再提供。

| 目的 | 工具 |
|---|---|
| 只检查编译，不跑测试、不更新应用 | `java_compile`（默认 main，`scope: "test"` 同时编译测试） |
| 跑选测、取消指定测试 | `java_run_tests`、`java_cancel_tests` |
| 启动、应用改动、强制换 JVM、停止 | `java_start_app`、`java_apply_changes`、`java_restart_app`、`java_stop_app` |
| 查状态和结果、看日志、查本机进程 | `java_status`、`java_logs`、`java_list_processes` |
| 查看、修改或清除项目默认值 | `java_project_config` |
| 连接本机 JVM、断点、异常监听、变量与表达式求值 | `java_debugger` |

### Fast Test

只需检查编译时，调用 `java_compile({"project_path":"/project"})`。选测和应用启动、更新都会自动编译，不用先调编译工具。

调用 `java_run_tests`，不需要先启动应用，也不需要列出改过的文件：

```json
{"project_path":"/path/to/project","tests":["example.ServiceTest#works"]}
```

检查 `passed`。测试已执行但断言失败时，`ok` 可以为 true，失败用例和关键信息随结果返回。
用 `java_logs({"source":"test"})` 读本会话当前或最近一次输出。取消必须给 `java_cancel_tests` 指定 `test_run_id`。

### 启动与更新应用

调用 `java_start_app`。入口明确时可以只给项目路径；没有 IDEA 配置也可以指定主类：

```json
{"project_path":"/path/to/project","main_class":"example.App","ready_port":8080}
```

改完调用 `java_apply_changes({})`，无改动不重启，优先 HotSwap，必要时重启。
必须重新初始化框架时用 `java_restart_app({})`。直接运行的 JAR 或 classpath 重启时复用原产物。

按 `issues` 补齐缺少的信息；不必先调配置工具。需要固定选项时用 `java_project_config`，
例如保存 `build_jdk_home`，或单独设置 `app_jdk_home`、`test_jdk_home`。
`scope:"session"` 仅覆盖当前会话；`reset:["test_jdk_home"]` 清除单项。
共享缓存不保存临时 JVM 和应用参数。

### 等待与 readiness

编译、选测、启动、更新和重启的 `wait_seconds` 默认和上限都是 45 秒，0 表示提交后立即返回。
任务未结束时按 `next_action` 调用 `java_status`：带一个操作 ID 默认继续等最多 45 秒，
传 `wait_seconds: 0` 立即查看。无 ID 时始终立即返回概览。不要重复提交任务。

启动、更新或重启若持续等待另一次编译或测试约 2 秒，会提前返回 `waiting_for`，
按原应用操作 ID 查询即可继续等待。支持 MCP 进度通知的客户端可以在等待时显示进展；
通知不会延长 joLink 的等待上限，也不能保证客户端自动续期。

Fast Test 的 Runner 另有内部 300 秒执行上限，不包含前面的完整编译准备时间。

HTTP 应用启动时提供真实业务 `ready_port`。`starting` 表示仍在启动，`unverified`
表示未配置就绪验证；`ready` 只证明本机 TCP 端口接受连接，不等于所有业务依赖健康。
直接 JAR/classpath 的初始进程创建/JDWP 握手仍有同步部分，`wait_seconds=0` 不是取消它。
若未返回操作 ID，请在查询之间适当等待（例如用 sleep 或 PowerShell Start-Sleep）。

### 深入调试

典型流程：

```text
启动或 attach → 设置断点/异常监听 → 等待并触发 → 命中 → 检查变量 → resume
```

`wait_event(wait_mode="blocking", http_trigger=...)` 内部先 armed，再发起受管 HTTP
请求，随后等待事件。需要用户点击页面等外部动作时，使用 `arm → 外部操作 → await`。

使用返回的 `suspension_id` 检查调用栈或变量。完成观察后始终 `resume` 或
`cleanup`。HotSwap 后相关旧断点会标记 stale，应按当前源码重新设置。
终态会消费 wait handle，它不是查询 HTTP 响应完成状态的接口。

## 示例

**从一次不符合预期的接口响应，到运行时调查。**

阅读源码可以推测程序可能怎样执行；运行应用并检查实际状态，才能进一步验证它究竟怎样执行。

下面的截图展示了一个调试过程：Agent 启动 Java 应用、验证接口，发现结果不符合预期后，
使用 joLink 继续调查实际执行分支。

> 这是为演示构造的模拟场景，不是真实业务故障记录。
> 截图中的部分敏感信息已做脱敏处理。

### 1. 启动应用，检查实际响应

Agent 使用 `java_start_app` 启动应用，通过 `java_status` 确认就绪，然后向示例风险评分
接口发送 HTTP 请求。

当 `score=80` 时，预期分类是“高风险”，实际返回却是“中风险”。Agent 又检查了其他边界值，
再继续排查。

![Agent 启动 Java 应用、确认就绪并检查不符合预期的接口响应](docs/images/demo-launch-and-check-zh-CN.png)

### 2. 设置断点，检查运行时变量

Agent 使用 `java_debugger` 在“中风险”分支设置断点，再次触发请求，并在断点命中后检查变量。

对话中记录的观察是：`score=80` 时，执行进入了“中风险”分支。这为继续检查边界条件提供了
运行时证据，而不只是依据源码推测。截图中还展示了观察后恢复暂停线程的操作。

![Agent 通过断点和运行时变量调查边界条件问题，并恢复暂停线程](docs/images/demo-breakpoint-and-variables-zh-CN.png)

这个示例展示的是应用启动和运行时调查，不是 Fast Test 的性能基准；截图覆盖定位阶段，
不包含后续修复及修复后的重新验证。

## 环境与缓存

- 目标应用、Maven/Gradle、测试 JVM 继续使用项目的 JDK。
- 编译 Worker 使用单独的运行环境，当前为 Eclipse 4.40 / JDT 3.46，默认私有
  Temurin 21 JRE；可用 `JOLINK_WORKER_JAVA_HOME` 指向兼容的 64 位运行环境。
  处理器需要 JDK 专属能力时，可通过同一设置使用完整 JDK；项目构建仍需要项目 JDK。
- MCP 启动后后台预下载 Lombok 1.18.48 Agent，只有需要 Lombok 的 JDT 编译才加载它。
  项目依赖、处理器路径和原生构建不变。
  生成的注解和 Jackson 属性可能与项目版本不同，涉及接口契约时请用原生构建复核。
- 当前编译引擎覆盖 Java 8 至 26 的 source/target 级别，产品回归已实测
  Java 8、11、17、21，不将其他组合一概算作已验证。
- 已有 Probe 模型、JDT workspace 和构建状态可持久复用。被跟踪的 POM、父 POM、
  多模块配置或 Gradle 配置变化会刷新模型；外部脚本/隐藏输入等已知缺口仍见跟进文档。
- 完整打包、发布及正式 CI 验证继续使用项目原生 Maven/Gradle 工作流。

Worker JRE、Eclipse 和 Lombok Agent 下载后缓存复用。默认使用官方源。
设置 `JOLINK_DOWNLOAD_MIRROR=cn` 后，JRE 优先走 joLink 自建镜像，Eclipse 优先走清华；
失败后尝试另一镜像，最后回到官方源。Lombok 依次尝试阿里云、华为云和 Maven Central。
自建镜像记录下载请求和来源 IP，用于排障和统计。
也可指定自定义镜像。校验机制不变，不影响 uv/Python/PyPI 或安装文档的下载。

详见 [Worker/JDK 说明](docs/jdt-346-upgrade.zh-CN.md)、[下载镜像](docs/runtime-download-mirror.zh-CN.md)、
[多模块编译](docs/gradle-modules.zh-CN.md)、[兼容性跟进](docs/java-compatibility-followup-2026-09.md)。

## 日志与使用范围

stdout 只用于 MCP 协议。私有诊断日志通常位于：

```text
Windows: %LOCALAPPDATA%\jolink-runtime\logs\mcp.log
macOS/Linux: $XDG_CACHE_HOME/jolink-runtime/logs/mcp.log
             或 ~/.cache/jolink-runtime/logs/mcp.log
```

`status`（包括 `detail=true`）不再返回 `mcp.log` 路径或日志配置；排查 joLink 自身问题时按上面的
本地路径读取，文件仍照常写入。`JOLINK_LOG_LEVEL`
默认 `WARNING`；`INFO` 增加编译/缓存/生命周期摘要，`DEBUG` 更详细，`OFF` 关闭。
日志分享前检查并脱敏，尤其是公司项目路径、配置和应用输出。

失败时先看返回的 `diagnostic`。后台任务可在 `java_status({})` 查看对应操作的摘要；
如果 `outcome=unknown`，操作可能已经执行，先核对实际行为，不要自动重复求值或热替换。
出现 `diagnostic_file` 时，它指向独立保存的本地 `summary.json`。不要直接公开原始归档。

可用随包提供的 `jolink-diagnostics` 生成 GitHub Issue 草稿。以下命令在仓库根目录使用当前源码：

```sh
uvx --from . jolink-diagnostics "/path/to/summary.json" --output issue.md
```

命令只读取指定的摘要，按选定字段生成 Markdown，不附带原始日志、源码、求值表达式或本机路径，
也不会上传。省略 `--output` 可直接预览。分享前请检查内容，补充复现步骤和预期结果。

`java_status({})` 返回会话概览。后台操作按 `next_action` 里的 ID 查询；`detail:true` 展开配置、环境和计时，不重新执行。用 `java_logs({"source":"build"})` 看构建日志；省略 `source` 看应用输出。

等待中或详情里的 `previous_startup_ms` 表示本次操作开始前，同一启动配置上一次成功的
JVM 启动耗时（毫秒），不包含 Probe/JDT 编译。有 `ready_port` 时计到 TCP 就绪；
未配置时仅表示 JVM/JDWP 启动，不代表业务就绪。HotSwap 或启动失败不覆盖此记录。
启动成功时立即写入 joLink 本地缓存下的 `startup-timings/` 小型 JSON 文件，
stop、换对话或重启 MCP 后都可复用。下一次 launch 直接读取，不设过期时间，
不检查构建输入，也不在每次 status 时重复写入。没有历史记录时才返回 `null`。
它只供等待时间参考，不是本次启动预测，也不是 readiness 判定。

joLink 面向本机可信开发环境，不用于生产或远程 JDWP 暴露。一个 MCP 实例管理一个
Java 目标；自己启动的进程可以停止，外部 attach 的进程不主动终止。
取消 HTTP 客户端等待不代表服务端业务已回滚。

## 开发与验证

开发者在源码仓库中：

```sh
uv sync --extra dev --locked
uv run pytest -m "not mcp_java_e2e"
```

改动代码后使用当前工作区的新 MCP 进程验证，不假设客户端里的旧连接自动加载新代码：

```sh
uv run python scripts/jolink_mcp_dev_client.py
```

真实 MCP/JVM 回归需要按具体测试设置 JDK 等环境变量，例如：

```sh
JOLINK_RUN_MCP_JAVA_E2E=1 uv run pytest -q -m mcp_java_e2e tests/e2e/test_stdio_mcp_java.py
```

安装模板与示例参数检查不等于真实 Agent 的发现率验证；后者需要在
各客户端的新会话中实际使用。当前分支包含的历史实验/验证记录，也不代表所有组合均
可用于正式构建。

## 更多文档

- [中文安装说明](https://github.com/L1ch404/jolink-runtime/blob/main/INSTALL.zh-CN.md)
- [MCP V2 接口](docs/mcp-interaction-design-v2.zh-CN.md)
- [Fast Test](docs/fast-test-v0.1.zh-CN.md)
- [Restart](docs/project-restart.zh-CN.md)
- [兼容性与待处理项](docs/java-compatibility-followup-2026-09.md)
- [英文 README](README.md)

## 许可证

joLink 自有代码采用 [MIT](LICENSE)。下载的 Eclipse/Temurin 运行时和独立安装的
Python 依赖保留各自许可证，详见[第三方声明与对应源码](THIRD_PARTY_NOTICES.md)。
对外提供离线运行时资源包时，应同时提供匹配的源码包与许可材料。
