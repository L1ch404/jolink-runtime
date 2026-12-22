# 编译感知的 Restart

`java_application(action="restart")` 是当前代码生效的统一入口，合并了原来的
公开 `reload` 操作。默认 `hotswap=true`，需要真实重启时设置 `hotswap=false`。

```json
{"action":"restart","timeout":30}
```

```json
{"action":"restart","hotswap":false,"timeout":30}
```

## 现有 JDT 会话下的流程

1. 复用当前 Build World 和持久 JDT workspace。
2. `workspace_source_changes()` 检查目标及所需上游模块的源码。
3. 对实际新增、修改、删除的源码调用一次 `compile()`，由 JavaBuilder 处理依赖传播。
   无源码变化时不发出 JDT build；上轮未应用的输出差异仍参与本轮处理。
4. 正常编译结果和构建状态沿用现有持久化，无产物副本。
5. 已加载类按需HotSwap，未加载类保留新磁盘产物；需要重新建立JVM状态时才真实重启。

公开 `restart` 不接收 `source_files`，自动发现所有变化，不套用旧 reload 的 16 文件限制。Maven/Gradle、
单模块/多模块共用这条应用更新流程。纯 Java 由 JDT 编译；混合语言的 Gradle 目标
使用[原生联合编译](gradle-modules.zh-CN.md)，然后对应用自己的输出执行同一套更新判断。

| 情况 | 处理 |
|---|---|
| 有 class 差异且 JVM 接受 | HotSwap，PID 不变 |
| 同轮包含未加载的类 | 已加载类HotSwap；其余留在当前JDT输出中，等待正常首次加载，不强制加载或初始化 |
| 全部变更类都未加载 | `class_output`：产物已保存，PID不变，不发送空HotSwap请求 |
| `hotswap=false` 或明确传入 JVM/程序/端口参数 | 编译后真实重启 |
| `java_home` 选择了不同的应用 JDK | 编译实际源码变化后，以新 JDK 真正重启；无源码变化不额外编译 |
| 没有待应用 class 差异 | 不编译，真实重启 |
| 删除 class、生成资源变化或加载器不唯一 | 使用刚编好的产物重启 |
| 命名模块出现该JVM启动时没有的包 | `MODULE_PACKAGES_CHANGED`，使用当前产物重启；已有包内新增类仍可延后加载 |
| JVM 明确拒绝 RedefineClasses | 使用刚编好的产物重启，不再编译一次 |
| 编译错误 | 返回诊断，不主动停止原 JVM；不能带错误继续启动 |
| RedefineClasses 的回复超时或通信中断 | 返回 `HOT_SWAP_OUTCOME_UNKNOWN`，不假设成功或拒绝 |

未知结果可以通过 `restart(hotswap=false)` 建立新的进程状态。HotSwap 成功后，
本地记录/断点刷新出错仍保留已成功应用这一事实。

## 返回与等待

沿用 `timeout`：默认 30 秒，大于 30 按 30 等待，0 立即返回。
后台仍用已有操作 ID `reload_id`、`active_operation` 和 `last_reload`，不再增加
一套状态存储。`active_operation.operation` 为 `restart`，阶段包括 compiling、
applying_hotswap、restarting。终态明确返回：

- `apply_method=hotswap`，`status=reloaded`：字节码已更新，应用未重新初始化。
- `apply_method=class_output`，`status=updated`：本轮只有尚未加载的类，磁盘产物已就位，
  不代表它们已在JVM执行；不会增加仅用于已确认HotSwap的`code_revision`。
- `apply_method=restart`，`status=restarted`：新进程已达到配置的启动就绪条件。
- 失败：实际 error/diagnostics，不把已提交的启动任务当成已应用。

超时仅结束本次回复等待，不取消后台操作。`java_status` 可观察进展，`stop` 可停止。
保留原操作对象，不会把后续另一轮 restart 的结果误当成本轮结果。

`redefined_classes`只包含本轮真正发送并确认热替换的类；`deferred_classes`列出检查时
尚未加载、保留新产物等待首次加载的类。它们是本轮观察，不是持续监听的加载清单。
status摘要只返回`deferred_class_count`，详情保留类名，不把完整名单塞回摘要。
新增类不会自动触发Spring扫描、注册Bean或重新执行应用初始化，仍返回
`framework_state_refreshed=false`；需要这些行为时使用`hotswap=false`。

命名模块的包集合由JDK ModuleFinder读取，在每次启动新应用JVM前捕获一次，包含上游
模块；不存成跨JVM的配置缓存，也不在每轮reload扫描。普通classpath工程不执行这一步。

## 与完整启动的关系

- restart继承原launch的`build_java_home`、`maven_home`和`maven_settings`；构建配置
  改变需要重新Probe时也保留这些选择，不退回环境默认值。应用`java_home`仍独立。
  要换构建工具选择，使用stop后新的launch；不是给restart重新填写构建参数。
- `java_home`可直接用于restart。不传时继承原选择；传入不同JDK时更新应用Java路径，
  返回`apply_method=restart`，活跃项目路径的原因是`APPLICATION_JDK_CHANGED`。
  同一Java可执行文件（含解析后相同的符号链接路径）不因此禁用HotSwap，仍按原策略
  处理代码变化。选择会保留到后续restart，包括stop后再restart及需要刷新项目模型时。
  只切换应用JDK不改项目source/target，不清空编译缓存，也不更换编译Worker。
- 没有可用的旧 JDT 会话（例如已 stop）时，复用现有项目 launch 流程，读取持久缓存。
- POM/Gradle 配置已改变时，也走现有重新 launch 路径，刷新 Probe 模型和对应 JDT
  workspace；不拿旧编译配置去编译新项目。**这条模型重建路径沿用先停止旧 JVM 的
  启动流程，不提供旧进程保留、Candidate 或 rollback。**
- JPMS项目的module-info.java也属于构建模型输入；模块图变化刷新模型并真实重启，
  不尝试HotSwap模块描述符。命名模块启动使用模块路径，沿用当前编译产物及资源。
  已修复命名模块重开后首次方法修改无故FULL；FULL重写的module-info.class也不再被
  当作普通类送入HotSwap检查。单/双模块重开增量及PID不变已验证，详见兼容性跟进。
- restart 默认复用当前项目，可省略 `project_path` 或重复传入相同目录（按规范化路径判断）。
  路径不匹配时请求不会执行，原进程不受影响。切换项目请使用 stop 后再 launch。
- HotSwap 被 JVM 明确拒绝时，保留 `jdwp_error_code`，已知错误同时提供标准名称和解释。
  例如 63 表示本次不能添加方法，64 表示不接受类结构变化，并不表示所有热替换都不受支持。
  若替换 JVM 也启动失败，仍以启动异常为主诊断。
- 直接 JAR/classpath 启动没有源码 Build World，只重启该产物，不承诺源码编译。
  两种方式的launch同样支持`java_home`，直接restart也继承/覆盖该选择与已有启动参数。
  一个新的launch若省略`java_home`，仍走原有PATH默认行为，不继承前一次显式JDK。

显式JDK路径无效或不能运行已有字节码时，返回实际启动错误，不自动改用其他JDK。
真正重启仍采用已有的先停后启流程；本轮没有新增Candidate、自动降级或失败回滚。

HotSwap 不重新执行构造器、静态初始化或 Spring 启动流程。修改初始化逻辑、框架
配置、资源且需要重新加载时，明确使用 `hotswap=false`。不能因为 JVM 接受字节码，
就认为框架已重新初始化。资源使用原生处理后的输出，配置/资源变化更新准备缓存；
仅Java变化仍使用已准备的资源，详见[环境与资源](fast-test-environment-resources.zh-CN.md)。

## 回归位置

- `tests/unit/test_project_restart_service.py`：编译一次、自动扫描、错误/unknown、选择应用方式。
- `tests/e2e/test_compile_restart.py`：真实 MCP/JDT/JVM/HTTP，修改/错误/恢复、结构变化、
  新增删除、强制/无变动重启、跨 MCP 缓存、Fast Test 不影响应用。
- `tests/e2e/test_maven_modules.py`、`test_gradle_modules.py`：上游修改与真实依赖传播。
- `tests/e2e/test_reload_reply_timeout.py`：真实 JVM 延迟回应，超时不等于未应用。
- `tests/e2e/test_build_configuration_mcp.py`：活动模型不被另一份新缓存误认，restart 刷新。

实现复用现有 JDT/reload/launch 等待机制。项目重启的旧 adapter 编排已移至
`launch/project_restart.py`。2026-09-17的首次restart改动没有改变Worker、Probe或持久缓存
格式；2026-11-13的JPMS接入已更新这些产物及模型版本，详见兼容性跟进。

## 本机验收（2026-09-17，未提交工作区）

- 普通测试：898 passed / 13 skipped / 93 deselected（真实MCP另行开启运行）。
- 29项不同的真实stdio MCP用例通过，包含上述新restart闭环、32秒延迟启动的
  30秒回复预算、stop中止、应用退出恢复、Maven/Gradle多模块、配置刷新、包路径、
  完整调试链、3组真实HotSwap回复延迟，以及独立Fast Test。
- Java8目标/Java21 Worker的产品验证脚本通过，结构变化自动重启已验证。
- 真实Spring Petclinic：普通Controller修改HotSwap，HTTP由200变302且PID不变；
  新增字段后自动重启且新行为保持；恢复源码并强制重启回到200；3项所选Fast Test
  通过，期间应用PID不变。测试源码及临时启动项已恢复。
- compileall、定向静态检查、diff检查、wheel/sdist构建通过。
- 当时旧 Gradle 单模块脚本末尾的 doLast 拒绝预期不通过，干净 e5bad1d 也已复现。
  2026-11-20 已改为交给 Gradle 执行并验证服务真实返回值，两组复验均通过，见[U13](java-compatibility-followup-2026-09.md)。

运行环境为本机macOS，不能替代Windows公司项目验收。真实MCP测试启动的是当前
工作区的新stdio进程，不依赖客户端里可能仍存活的旧MCP实例。
