# joLink MCP V2 交互协议

**状态：已决定直接切换 V2。** 2026-12-24 · 对照基线 `a898469`（包版本 `0.1.0a14`）。旧协议仅作为[历史对照](mcp-contract-v0.1.md)，不提供兼容入口或版本开关。

**目标：让 Agent 第一次只表达意图。能直接执行就返回结果；受阻时，一次交代当前能确定的全部缺口、选择和影响。** 不要求先读说明书、先查配置或成功后再查一次结果。

评审入口：[V1 实际工具定义](mcp-interaction-design-v2/tools-v1.json) · [V2 工具定义](mcp-interaction-design-v2/tools-v2.json) · [Token 实测](#tokens) · [评审结论](#review)。两份 JSON 是静态文档附件，不供运行时加载。下文返回均为契约样例，示例路径、时间、ID 和仓库均为虚构，不是 V2 运行记录。

## 1. 第一次怎么用

| 用户意图 | 建议的第一次请求 | 不需要先做 |
|---|---|---|
| “跑一下购物车的单测” | `java_run_tests({"project_path":"/shop","tests":["shop.CartTest"]})` | 启动应用、列出源码变更、查询 JDK |
| “把服务跑起来” | `java_start_app({"project_path":"/shop"})` | 强制生成 IDEA 配置、显式选构建工具 |
| “让刚改的代码生效” | `java_apply_changes({})` | 传文件列表，判断能否 HotSwap |
| “彻底重启，重新加载 Spring 配置” | `java_restart_app({})` | 理解 `hotswap=false` |
| “现在到哪一步了” | `java_status({})` | 知道内部阶段名 |
| “看刚才这个测试的输出” | `java_logs({"source":"test","test_run_id":"test_42"})` | 重跑测试 |
| “看第 52 行的变量” | `java_debugger({"action":"set_breakpoint","class_name":"shop.Cart","line":52})` | 理解两层 action，手工拼 JDWP 请求 |

**一个容易混淆的区别**：`java_apply_changes` 可以在明确不能热替换时重启，不是“只允许 HotSwap”。如果用户明确不允许重启，Agent 不应调用这个工具来试探。`java_restart_app` 对可重启的受管应用要求新 JVM，即使没有源码变化。两者都不能在结果未知时偷偷再来一次。

### 成功时只回答当前问题

```json
{"ok":true,"status":"completed","test_run_id":"test_42","passed":true,"tests":6,"failed":0,"skipped":0,"elapsed_ms":11800}
```

```json
{"ok":true,"status":"applied","reload_id":"reload_9","method":"hotswap","applied":true,"compiled":1,"framework_state_refreshed":false,"elapsed_ms":2300}
```

不附“现在去改代码”“再发一次请求”“执行正式构建”等建议。默认不含完整 classpath、源码列表、Worker 参数、内部状态机或大段日志。**测试通过、字节码已应用和业务行为已验证是三件事。** 上面只证明前两件。

## 2. 补参协议：一次说全当前已知的缺口

### 2.1 先判断能做什么，再决定问什么

同一请求只做一遍现有解析。先选工具/动作和目标，合并显式值、已保存值及能确定的默认值，再沿已有解析路径收集问题。能明确推导的值直接用。不能确定的值不要猜，也不要求用户重新提供已经正确的字段。

1. **合并同一阶段、互不依赖的全部问题**：缺必填值、类型/范围错误、互斥组合、失效的历史配置、无效路径、多个可选入口和任务。能验证的继续验证，不在第一个错误处退出。复用已有的校验器、项目模型和候选，不为凑全错误先跑一次构建。
2. **不同分支用“任选一组”表达**：缺启动目标时，项目、JAR、主类加 classpath 三选一，不能把三组字段平铺成必填。找不到项目根时可以同时指出测试选择器缺失，但不能凭空列出该项目的模块。
3. **把下游未知明确写成等待条件**：例如先选 Maven 或 Gradle，才能知道 Gradle 有哪些测试任务。返回 `deferred` 说明还没查什么、依赖什么，不把未知写成“没有候选”。完成新选择后才允许追加这一步新发现的问题。
4. **区分输入缺失和执行失败**：只在调用者能用参数消除阻塞时生成补参说明。断言失败、源码编译错误、端口被别的进程占用都不是“缺参数”。不要用补参绕过真实错误。
5. **阶段内尽量一次返回，不能承诺任何项目都只问一次**。已经启动过的 Probe、准备任务等必须如实记录；输入不足不得启动测试、替换 JVM 或改写配置。配置写入不接受半成功。

### 2.2 只在受阻时出现的字段

| 字段 | 约定 |
|---|---|
| `ok:false, error_code, error` | 沿用已有专用码，如 `JAVA_TOOLCHAIN_NOT_FOUND`；多种独立参数问题用 `INVALID_ARGUMENT`。`error` 是一句确定事实，不把候选写成根因。 |
| `issues[]` | 每个可处理问题一项。`tool` 指首选补充位置；同时支持执行工具和 `java_project_config` 的字段也可以临时传给执行工具或显式保存到配置；`field` 使用该工具的真实参数路径；`reason` 是 missing / invalid / ambiguous / conflict；`expected` 写清类型、格式、单位、合法范围或互斥规则。错误位置可指向 `tests[2]`、`launch_options.app_jdk_home`。不要把多项错误压成一句话。 |
| `issues[].source / candidates / conflicts_with` | 已有错误值说明来源（例如 `saved_project`）；候选包含可原样提交的 `value` 和能消歧的事实；互斥时列另一字段名。路径可显示本次调用者已有权读取的本地路径，不回显凭据、参数原文或配置文件内容。 |
| `issues[].alternatives` | 外层数组任选一组，内层字段全部需要。没有充分依据不得推荐某个候选为默认。 |
| `deferred[]` | 仅在确有前置条件时返回 `check` 和 `depends_on`。不把已确认可以通过默认值处理的可选项也列进来。 |
| `next_action` | 仅当存在**参数已齐、可直接读取**的下一步时返回 `{tool, arguments}`。没有就省略。缺参不输出带假路径、占位符或擅自选定值的调用；`issues[].tool` 已指明补给谁。不把写配置、再跑、重启、重发业务请求当成查询。 |
| `ignored_arguments` | 多传的普通无关参数只列字段名，按名称去重排序。拼错必填名时，既告诉它错传了什么，也列真正缺的字段。不要默默放宽目标、删除范围、挂起 ID 或执行范围。 |

**缺口不能截断，候选可以分层。** 每个已知问题至少包含“交给哪个工具、哪个字段、为什么不行、怎样才有效”。先列出全部问题，再展开候选。有限枚举和小集合完整给出；候选很多时先按已知模块、主类等条件收窄，优先列齐可直接粘贴的值，再裁剪附加说明。仍超预算才标注 `candidate_count` 和 `truncated:true`，说明能用哪个已有字段缩小范围。已有可查询的操作 ID 时，方可给 `java_status(..., detail=true)` 读取保留明细。若还未分配 ID，不虚构查询入口，更不要引导重发有副作用的请求来翻页。

客户端若在请求到达前就因类型或必填校验拒绝，joLink 没有机会返回这些信息；“一次说全”指到达服务端且当前可判定的缺口。实现时要收集独立字段的错误，合并同一字段重复的 Schema 错误；不能只取校验器的第一条。对于未知 action 先给出合法 action 集，不能同时要求提供每个动作的必填字段。

### 2.3 示例 A：一次列出输入错误和真正缺少的字段

请求 `java_run_tests`：

```json
{"project_path":"/shop","tests":["shop.CartTest",""],"wait_seconds":-1,"test_taks":":test"}
```

```json
{
  "ok":false,
  "error_code":"INVALID_ARGUMENT",
  "error":"Two invalid values. No test run was started.",
  "issues":[
    {"tool":"java_run_tests","field":"tests[1]","reason":"invalid","expected":"Non-empty fully qualified Class or Class#method."},
    {"tool":"java_run_tests","field":"wait_seconds","reason":"invalid","expected":"Number >= 0, in seconds. 0 submits without waiting."}
  ],
  "ignored_arguments":["test_taks"]
}
```

不丢弃错误选择器后只跑第一个类。这里还没得到 Gradle 模型，不能断言 `gradle_test_task` 必填。反例：若请求为 `{"project_paht":"/shop"}`，应同时给出 `project_path` 和 `tests` 两项 missing，明确要求项目目录和 1–64 个不同的类或方法选择器，同时列出 `ignored_arguments:["project_paht"]`。

### 2.4 示例 B：一次说清项目歧义、过期配置和未检查项

请求 `java_start_app({"project_path":"/shop"})`。本地已有两个可识别入口，项目有两套构建描述，保存的构建 JDK 已不存在。以下信息在当前阶段都可见：

```json
{
  "ok":false,
  "error_code":"INVALID_ARGUMENT",
  "error":"Build system and entry point are ambiguous. The saved build JDK is unavailable. No JVM was started.",
  "issues":[
    {"tool":"java_project_config","field":"build_system","reason":"ambiguous","expected":"One build system","candidates":[{"value":"maven","found":"pom.xml"},{"value":"gradle","found":"build.gradle"}]},
    {"tool":"java_project_config","field":"build_jdk_home","reason":"invalid","source":"saved_project","path":"/old/jdk","expected":"JDK home containing bin/java and bin/javac; or reset this key."},
    {"tool":"java_start_app","field":"main_class","reason":"ambiguous","expected":"One entry class","candidates":[{"value":"shop.Admin","module":"admin"},{"value":"shop.Api","module":"api"}]}
  ],
  "deferred":[{"check":"compiler_target","depends_on":["build_system","build_jdk_home"]}]
}
```

如果调用目标和项目事实足以确定 Maven、Admin 和本地 JDK，Agent 可以一次保存所有选择，不必为了三项缺口调用三次配置工具。若用户只说“启动一个”，两个入口都合理，应由用户选择。**不能把列表的第一项当作用户意图。**

```json
{"project_path":"/shop","build_system":"maven","build_jdk_home":"/opt/jdk-17","main_class":"shop.Admin","ready_port":8080}
```

上面是单次 `java_project_config` 请求。保存成功不自动启动，随后再调用原来的 `java_start_app({"project_path":"/shop"})`。只想这次使用时可以设 `scope:"session"`，在本 MCP 会话内有效。

### 2.5 示例 C：不完整的选择与已经发生的失败不同

- 空的 `java_start_app({})`：`issues[0]` 的 `field:"target"` 是组合名，`alternatives:[["project_path"],["jar_path"],["main_class","classpath"]]`。若已有 `main_class`，要说明缺的是 `project_path` 或 `classpath`，而不是两个都补。
- 一个类被多个 Gradle Test 任务选中：返回实际 `gradle_test_task` 候选全路径，已知时给 JDK 和模块；允许在 `java_run_tests` 单次选择，或在 `java_project_config` 保存。不要反过来要求用户改构建脚本。
- 两个同名 IDEA 配置有不同的 VM 参数：列候选文件、模块、主类、`conflicting_fields`，不能要求填写相同的 `launch_name` 就算能消歧。只有能用 `main_class` 独立启动且不依赖导入参数时才列该替代路径。
- 端口 8080 被占用：`READY_PORT_ALREADY_IN_USE` + 实际端口。不能推断占用者归当前任务所有；改 `ready_port` 不会改应用的监听端口。
- 缺少某个 API：给编译器首错、源码位置、实际使用的 JDK 及来源。没有明确目标约束时不要直接推断“必须用 JDK 8”。

## 3. 公共返回与状态约定

- 所有工具都有 `detail:boolean=false`。这表示同一次操作多返回证据，**不能**多编译、多发请求、改变断点匹配范围、重启 JVM 或重做一次表达式求值。`detail:true` 加在执行工具上仍会执行该工具，不能拿它查上次执行。看已有结果用 `java_status` 或 `java_logs`。
- 成功时只给当前动作的结论、关键数字、关联 ID 和必要限制。可选且不适用的字段省略，不批量填 null / 空数组。`applied:null` 是例外，表示结果不确定或仍在执行，由 `status` 区分。计数未知时省略 `compiled`，不能用 0 代替。
- 返回 `ok` 与 MCP `isError` 相反。`ok` 表示所报告操作是否正常完成或已受理；测试断言看 `passed`，就绪看 `status`，更新看 `method` 和 `applied`。查询指定 ID 时回放该操作的语义；不指定 ID 的总览 `ok:true` 表示读取成功，不能据此推断其中每项任务成功。
- 所有时长默认毫秒并以 `_ms` 结尾。编译、启动、更新、重启、测试及指定 ID 的状态查询共用 `wait_seconds:number=45`，0 不等终态，超过 45 按 45 等。仅限同步等结果的预算；原任务不因预算用完而重启、取消或重复提交。直接 JVM 创建等仍可在返回前同步完成。Test Runner 自身执行上限与本参数独立，不把 JDT 编译时长算入 Runner 执行时限。
- `elapsed_ms` 为本次操作开始至当前快照的墙钟耗时，不是多次查询耗时之和。`startup_ms` 单独表示 JVM 启动到 TCP 就绪，未配置端口时不能把进程启动时间冒充服务就绪时长。`previous_startup_ms` 只给有同口径历史的等待场景或详情；不拿其他入口或不同端口的历史凑数。
- `detail:true` 按工具补充已有证据，不返回内部快照。配置值和来源见 `config`、`sources`；`environment` 说明实际后端、JDK、目标级别与缓存复用情况；主阶段耗时放在 `timing_ms`，耗时可能嵌套，不可直接相加。完整日志另用 `java_logs`。已经在错误 `diagnostic.environment` 中给出的 JVM 信息不再复制到外层。
- 同一含义只读一个位置：`compiled`、`method`、`elapsed_ms`、`failures`、`output`。状态总览按 `app`、`test`、`last_reload` 分组；单次结果按 ID 直接读取，无需从整个会话筛选。测试失败详情保留原始堆栈；多模块成功时只概括模块数和目标模块配置。更新类名列表每组最多 20 个，超出时标明截断。
- 失败时不受精简开关压制：参数问题见第 2 节；源码错误保留文件、行列、原始消息、总数与截断；工具故障保留阶段、关键环境、首错和可用的 `diagnostic_file`；JDT 和原生回退都失败时保留两侧首错。已恢复的回退不是失败。调试结果未知、未就绪、未完成清理、跳过的检查和未应用的测试配置都不能藏到详情里。
- 工具响应中的文本 JSON 与 `structuredContent` 对应同一对象。优先排列结论、ID、错误和副作用警告，避免客户端截断后只剩环境信息。建议默认列 3 个失败测试、5 条编译定位、每项最多 3 个相关栈帧，另报总量和截断标记；输入补全问题不受这个条数限制。详情仍受现有日志和诊断预算约束。业务异常原文不做关键词改写。

### 请求进度

客户端在请求元数据中提供 `progressToken` 时，joLink 通过 `notifications/progress` 发送简短英文进度。首秒不推送，普通阶段只在切换时通知，不发送定时心跳。`progress/total` 表示当前步骤，不代表工作量或已完成的百分比。例如选测为 `1/2` 准备和编译、`2/2` 运行测试；项目启动为准备、编译、启动三步。复用已有产物或阶段很短时可跳过步骤；是否完成以工具返回为准。

下载按实际组件数或字节数更新，最多每 2 秒一次。若同一请求已经发出多次下载或等待通知，恢复普通阶段时仍保持协议数值递增，必要时将阶段分数放在文字里。请求结束即停发；按 ID 查询用新请求自己的 token 展示原任务当前阶段。进度不延长等待预算，不改变调试器的 `timeout_seconds` 或未知结果语义。

### 异步任务只有一个执行者

| 发起操作 | 关联值 | 等待 | 终态示例 |
|---|---|---|---|
| 启动、强制重启 | `attempt_id` 或强制重启已有的 `reload_id` | `starting` | `ready / unverified / restarted / completed / failed / cancelled` |
| 应用改动 | `reload_id` | `updating` | `applied / no_changes / failed / unknown / cancelled` |
| 仅编译 | `compile_id` | `running` | `compiled / up_to_date / compile_failed / failed` |
| 选测 | `test_run_id` | `running` | `completed / failed / cancelled` |
| 调试事件 | `wait_handle` | `armed / waiting` | 命中、事件超时或取消；仅用 `java_debugger` 的 `await` 取回 |

`attempt_id`、`reload_id`、`compile_id` 和 `test_run_id` 表示原操作，不要求调用者为新动作生成 ID。强制重启若底层实际为 reload attempt，V2 应沿用已有 `reload_id` 并给对应查询参数；无操作 ID 的直接启动使用会话总览查看就绪状态。若应用改动触发替换 JVM，保留 `reload_id`，详情可以附对应的新 `attempt_id`。查询跟随原操作，不能只返回新 JVM 的当前状态。

```json
{
  "ok":true,"status":"starting","attempt_id":"launch_7","previous_startup_ms":112300,
  "suggested_next_step":"Call java_status with this ID to wait for the result. Do not resubmit.",
  "next_action":{"tool":"java_status","arguments":{"attempt_id":"launch_7"}}
}
```

仅无操作 ID 的直接启动仍建议用 `sleep` 或 `Start-Sleep` 间隔查询。启动、更新或重启连续等待工作区约 2 秒，首次请求会提前返回 `waiting_for_workspace` 及 `waiting_for`（实际占用者）。继续按原操作 ID 查询时正常等待，不因同一阻塞反复提前返回。**终态清除等待提示**。状态和结果可反复读取、不被第一次查询消费；只保留当前会话已有的记录，不承诺跨进程查历史。过期或未知 ID 必须明确返回找不到，不允许拿最新任务代替。

## 4. 工具契约

参数表与 [V2 JSON](mcp-interaction-design-v2/tools-v2.json) 配套阅读。`s` 为字符串，`i` 为整数，`n` 为数值，`b` 为布尔，`s[]` 为字符串数组，`!` 为无条件必填。未标默认值的参数省略表示不覆盖，不等价于空值。每个工具都支持 `detail`，下表不再重复。涉及按分支选择、路径存在性、当前会话和互斥约束的部分由服务端检查。

### 4.1 应用：启动、停止、强制重启、应用改动

| 工具 | 除 detail 外的完整参数 | 目标和默认行为 |
|---|---|---|
| `java_start_app` | `project_path:s`、`main_class:s`、`launch_name:s`、`ready_port:i`、`jar_path:s`、`classpath:s`、`launch_options:object`、`wait_seconds:n=45` | 只启动，不暗中顶掉当前受管进程。项目模式自动检测，直接模式使用已有二进制。 |
| `java_stop_app` | `project_path:s` | 默认停止当前 joLink 启动的应用或取消正在进行的启动。不按端口、进程名或外部 PID 停进程。 |
| `java_restart_app` | `project_path:s`、`ready_port:i`、`launch_options:object`、`wait_seconds:n=45` | 复用先前启动目标；项目先同步编译，强制换 JVM。直接 JAR/classpath 沿用已有二进制。 |
| `java_apply_changes` | `project_path:s`、`wait_seconds:n=45` | 只更新当前运行的项目。自动找变更，优先 HotSwap；**不提供** `hotswap` 开关。 |

启动目标只能选一种：

- 项目：`project_path`。先复用有效的入口选择或导入可用的 IDEA 配置。`main_class` 可脱离 IDEA 直接指定；`launch_name` 精确选配置。V2 允许在已有模型能确定入口时使用唯一主类；不为自动发现额外全仓扫描或启动 Maven 正式编译。缺乏可靠候选就明确要求 `main_class`，不要把自动发现写成 V1 已有能力。
- 直接 JAR：`jar_path`；直接类：`main_class + classpath`。不与 `project_path`、`launch_name` 混用。切换目标应明确停止后再启动，不用 restart 偷换入口。
- `launch_options` 是封闭的单次启动覆盖：`app_jdk_home:s`、`jdwp_port:i`（1024–65535，首次默认 5005）、`app_args:s[]`、`vm_args:s[]`。数组是替换，`[]` 清空。重启省略时继承当前启动设置。无需为一次试验写项目偏好；参数值不自动持久化。`ready_port` 范围 1–65535，不能与调试端口相同，只做 TCP 探测。
- stop / restart / apply 可省略路径；重复传相同项目路径时按规范化路径识别。**V2 将显式路径视为目标约束**，不匹配就返回目标冲突，不操作其他项目。这与 V1 的 stop 忽略多余路径不同。attach 的外部进程用 detach，不能经此接管。

| 输入状态 | `java_apply_changes` | `java_restart_app` |
|---|---|---|
| 已确认无有效变化 | `no_changes`，原 PID 不变 | 新 JVM，可零编译 |
| 方法体兼容 | `method:hotswap`，原 PID 不变 | 先编译，再换 JVM |
| 仅未加载类有新产物 | `method:class_output`，说明尚未加载 | 新 JVM 使用最新产物 |
| JVM 明确拒绝结构变更，或配置/资源必须重启 | 若可恢复则以新产物重启，保留原因和 JDWP 码 | 以新产物重启 |
| 编译失败 | 保留旧进程并报告实际状态 | 同左；不以旧产物冒充新版本 |
| HotSwap 未确认 | `status:unknown, applied:null, retryable:false`；不自动再发、不推断失败 | 不属于强制重启路径 |
| 直接启动，无项目源码模型 | 说明无法编译，不偷偷重启 | 重启已有二进制 |

`no_changes` 不能只看 Java 文件数，先按原有机制处理构建配置、生成物、资源和待发布输出。`class_output` 不代表新代码已在 JVM 中执行。HotSwap 后框架未重新初始化；重启后未配置 readiness 仍标为 `unverified`。若 HotSwap 被拒后新 JVM 又失败，主错误为实际启动失败，附热替换拒绝原因。已生效但后续记录失败须保留 `applied:true` 和执行后状态，不能误导为未执行。

以下为同一次启动的简版和详情投影。已经启动后用 `java_status({"attempt_id":"launch_7","detail":true})` 查看留存证据，不再调用启动。

```json
{"ok":true,"status":"ready","attempt_id":"launch_7","pid":4071,"ready_port":8080,"startup_ms":112300}
```

```json
{
  "ok":true,"status":"ready","attempt_id":"launch_7","pid":4071,"ready_port":8080,"startup_ms":112300,
  "config":{"main_class":"shop.Admin","ready_port":8080},
  "sources":{"main_class":"saved_project","ready_port":"request"},
  "environment":{"build_jdk":{"major":17,"source":"saved_project"},"application_jvm":{"major":8,"source":"idea"},"backend":"jdt"},
  "timing_ms":{"bootstrap":7300,"jdt_compile":2100}
}
```


还应能从这些结果直接区分进程、就绪、执行与停止：

```json
{"ok":true,"status":"unverified","pid":4071,"running":true,"warnings":["No ready_port. A running JVM does not prove service readiness."]}
```

```json
{"ok":true,"status":"completed","running":false,"exit_code":0,"log_file":"/logs/cli.log"}
```

```json
{"ok":true,"status":"restarted","method":"restart","reload_id":"reload_10","pid":4088,"startup_state":"ready","applied":true,"compiled":0}
```

```json
{"ok":true,"status":"no_changes","applied":false,"compiled":0,"pid":4088}
```

```json
{"ok":false,"status":"unknown","reload_id":"reload_11","error_code":"HOT_SWAP_OUTCOME_UNKNOWN","applied":null,"retryable":false,"error":"The JVM did not confirm HotSwap. Changes may already be active."}
```

```json
{"ok":true,"status":"stopped","running":false}
```

stop 无进程可报 `already_stopped`；旧进程清理未完成时保持 `ok:false`、`cleanup_settled:false` 和原有处理约束。stop 详情可附已停止的 PID、清理结果和取消状态。restart / apply 详情可附原 PID、原因、类变更、待加载类、断点失效、配置来源和计时。不在查询中触发二次更新。

### 4.2 编译、运行测试和取消测试

| 工具 | 除 detail 外的完整参数 | 规则 |
|---|---|---|
| `java_compile` | `project_path:s!`、`scope:main / test`（默认 main）、`wait_seconds:n=45` | 只编译当前模块及所需依赖。main 只编业务源码，test 包含业务和测试源码。不运行测试，不启动或更新应用。 |
| `java_run_tests` | `project_path:s!`、`tests:s[]!`、`gradle_test_task:s`、`wait_seconds:n=45` | `tests` 是 1–64 个不同的全限定类名或 `Class#method`。按项目支持 JUnit 4/5、TestNG。改动由工作区自动检测，不接受文件列表；无法定位模块时一次返回候选模块及 project_path。 |
| `java_cancel_tests` | `test_run_id:s!` | 只针对该 ID 对应的活动测试。取消请求已接受不等于已终止；已结束或 ID 错误不影响其他测试。 |

仅在只需检查编译时调用 `java_compile`。成功返回 `compiled` 或 `up_to_date`，不返回测试断言结果；仍在运行时按 `next_action` 用 `compile_id` 查询。测试和应用命令本身会编译，无需预先调用。

对编译输入一致的常规 JDT 模块，启动、编译和选测共用 main 工程，不要求调用顺序。先启动时只解析启动模型，首次选测再接入 test。恢复工作区后仍会同步最新源码；只更换测试依赖时保留 main 的编译状态。首次补编 test 时日志里的 `actual=FULL` 可能只属于 test，查看 `main_compiled`、`test_compiled` 可区分两者的实际编译文件数。

应用读取独立的运行目录，选测不会提前替换其中的类；`java_apply_changes` 或 `java_restart_app` 才发布变化。启动复用已有编译产物时，`detail=true` 的 `environment.workspace_reason` 可见 `shared_main`（当前会话）或 `shared_main_disk`（从磁盘恢复）。原生编译、JPMS、分阶段生成、需要额外运行产物或不同编译图的项目，不保证跨入口复用。

不要求先启动应用。运行测试不更新正在运行的应用。测试失败默认就要能定位，不要求模型再做一次机械的 `result` 调用。

```json
{
  "ok":true,"status":"completed","test_run_id":"test_42","passed":false,
  "tests":3,"failed":1,"skipped":0,"elapsed_ms":860,
  "failures":[{"test":"shop.CartTest.threshold","exception":"java.lang.AssertionError","message":"expected:<0> but was:<600>","location":"CartTest.java:6"}]
}
```

上例 MCP `isError=false`；`failed` 仅统计失败用例，容器失败单列 `failed_containers`，不能用 `failed==0` 推导 `passed:true`。没有可靠行号就省略。失败已解释清楚不附 `next_action`。`java_status({"test_run_id":"test_42","detail":true})` 返回同一结果并展开留存堆栈，不重跑：

```json
{
  "ok":true,"status":"completed","test_run_id":"test_42","passed":false,
  "tests":3,"failed":1,"skipped":0,"elapsed_ms":860,
  "failures":[{"test":"shop.CartTest.threshold","exception":"java.lang.AssertionError","message":"expected:<0> but was:<600>","location":"CartTest.java:6","trace":"java.lang.AssertionError: expected:<0> but was:<600>\n  at shop.CartTest.threshold(CartTest.java:6)"}],
  "environment":{"backend":"jdt","build_jdk":{"major":17,"source":"saved_project"},"test_jvm":{"major":17,"source":"project"}},
  "timing_ms":{"compile":135,"runner":630},"compiled":1
}
```

编译失败直接给首错，`isError=true`。以下示例中测试根本没运行，不能称为“断言失败”。

```json
{"ok":false,"status":"failed","test_run_id":"test_43","error_code":"JDT_TEST_COMPILE_FAILED","error_count":1,"diagnostics":[{"file":"src/main/java/shop/Cart.java","line":18,"message":"amount cannot be resolved to a variable"}]}
```

异步路径仍有原 ID，终态与同步路径采用相同的摘要。终态测试错误和其他失败用例的详情若被截断，才附 `java_status` 的具体查询。需要控制台文本则用 `java_logs`。

```json
{"ok":true,"status":"running","test_run_id":"test_44","stage":"compiling","suggested_next_step":"Call java_status with this ID to wait for the result. Do not resubmit.","next_action":{"tool":"java_status","arguments":{"test_run_id":"test_44"}}}
```

```json
{"ok":true,"status":"cancel_requested","test_run_id":"test_44","next_action":{"tool":"java_status","arguments":{"test_run_id":"test_44"}}}
```

取消详情只附实际已知的阶段、请求时间和收尾情况。已取消返回 `status:cancelled` 和 `TEST_CANCELLED`，沿用 V1 的 `ok:false`，不误报为内部故障。

### 4.3 观察：状态、日志和本机进程

| 工具 | 除 detail 外的完整参数 | 默认 | detail=true |
|---|---|---|---|
| `java_status` | `compile_id:s`、`test_run_id:s`、`attempt_id:s`、`reload_id:s`，最多一个；`wait_seconds:n=45` | 无 ID 立即返回会话总览；有 ID 等待该操作，0 立即查询，不重新提交 | 仅展开选中操作的环境、配置来源、计时和诊断；无 ID 展开当前应用及活动任务，避免堆叠旧历史 |
| `java_logs` | `source:application / build / test`（默认 application）、`test_run_id:s`、`tail:i=50`（1–500） | 应用/本次启动构建/指定测试的尾部文本。`source:test` 省略 ID 时读取本会话当前或最近一次测试，返回实际 ID；当前无输出也不串读前一次，显式错误 ID 不回退；其他来源不接受与测试 ID 冲突的指向 | 正文只在 `output` 返回一次。附日志路径、实际行数、可用的编码和截断信息；不因 detail 自动改为全文件 |
| `java_list_processes` | `filter:s` | 本机 PID 精确匹配或主类名忽略大小写包含匹配。默认列 PID 和可识别的主类 | 增加 `source`（`jps` / `ps`）。仅能从目标 PID 对应 Java 安装目录的 `release` 确定版本时返回 `runtime`，不代用宿主 JDK，不返回 JVM 参数。发现进程不代表有权停止，也不能凭 PID 推断 JDWP 已开启 |

```json
{"ok":true,"app":{"status":"ready","pid":4088},"test":{"status":"running","test_run_id":"test_44","stage":"compiling"}}
```

```json
{"ok":true,"source":"test","test_run_id":"test_42","output":"expected:<0> but was:<600>","truncated":false}
```

```json
{"ok":true,"processes":[{"pid":4088,"main_class":"shop.Admin"}]}
```

总览只在有相关状态时给最近测试/更新的简短结果、ID、活动挂起和必要警告，不混入完整历史或下一项目的错误。查询指定 ID 失败沿用 `TEST_RUN_NOT_FOUND` 等明确错误，不能改查另一项。日志只读：测试仍受合并 stdout/stderr 的留存上限（V1 为末 50 行、16 KiB）约束；超过已留存内容时明确截断，详情给可用本地文件路径。构建日志缺失时返回 `BUILD_LOG_UNAVAILABLE`，区分启动构建与测试输出。不能用别的运行日志填空，不返回私有 `mcp.log`。


### 4.4 配置：java_project_config

**只传路径就是读取；明确传设置才保存；只传重置列表才清除。** 这是低频工具，不是每次测试和启动的前置步骤。设置和重置不执行 Probe、不启动 JVM、不应用改动。保存成功仅表示本机轻量检查通过，不等于能编译或服务已就绪。

| 字段 | 类型与默认 | 作用范围 |
|---|---|---|
| `project_path` | s! | 本地项目或明确选中的模块目录。规范化后定位记录。 |
| `scope` | `project`（默认）/ `session` | project 跨 MCP 保存；session 只覆盖当前会话，重连即失效。读取默认看有效值和来源，指定 session 看会话覆盖。 |
| `build_system` | `maven / gradle` | 启动和测试共享。省略并且无偏好时自动识别。 |
| `build_jdk_home` | s | Maven/Gradle 构建 JVM；**不是**应用 JVM、测试 JVM，也不保证与项目 toolchain 最终选择的编译器相同。 |
| `maven_home`、`maven_settings` | s、s | Maven 安装目录、用户 settings.xml 文件路径。只保存路径，不复制文件，不读出凭据。 |
| `main_class`、`launch_name` | s、s | 当前项目的默认启动入口。一个是主类，一个是精确 IDEA 配置名；二者一起设置表示导入后显式覆盖主类。 |
| `app_jdk_home`、`ready_port` | s、i 1–65535 | 只对所选启动入口生效；未确定入口时不得猜测多入口中的任意一个。 |
| `test_jdk_home`、`gradle_test_task` | s、s | 只作用于测试 JVM 和所选模块的 Gradle 测试任务。任务以明确路径优先；重选模块后不沿用其他模块的任务。 |
| `reset` | 非空、不重复的配置键数组或 `["all"]` | 只清除指定层。与赋值互斥；`all` 不与其他键混用。不能清除别的项目或删除编译缓存。 |
| `detail` | b=false | 读时展开各层来源；写时返回修改后的有效值。切换 detail 本身不引起写入。 |

**读取、会话覆盖、保存、清除示例：**

```json
{"project_path":"/shop"}
```
```json
{"project_path":"/shop","scope":"session","test_jdk_home":"/opt/jdk-21"}
```
```json
{"project_path":"/shop","build_jdk_home":"/opt/jdk-17","main_class":"shop.Admin","app_jdk_home":"/opt/jdk-8","ready_port":8080}
```
```json
{"project_path":"/shop","reset":["app_jdk_home"]}
```
```json
{"project_path":"/shop","reset":["all"]}
```

`session` 是**临时会话覆盖**而非仅下一次调用，使用完可 `scope:"session", reset:["test_jdk_home"]`。仅试一次测试 JVM 时，显式提示会话覆盖会持续到清除或重连，不能把临时请求永久保存。`null` 不表示删除，`reset` 之外的清除意图不得靠猜。简版写入结果和随后查询详情示例：

```json
{"ok":true,"status":"saved","scope":"project","changed":["build_jdk_home","main_class","app_jdk_home","ready_port"],"applied_to_running_app":false}
```

```json
{
  "ok":true,"status":"configured","project_path":"/shop",
  "config":{"build_jdk_home":"/opt/jdk-17","main_class":"shop.Admin","app_jdk_home":"/opt/jdk-8","ready_port":8080,"test_jdk_home":"/opt/jdk-21"},
  "sources":{"build_jdk_home":"saved_project","main_class":"saved_project","app_jdk_home":"saved_project","ready_port":"saved_project","test_jdk_home":"session"}
}
```

**写入失败样例**（假定该项目入口已确定，两个路径均无效）。请求与响应如下。即使 `ready_port` 本身合法，也不单独保存它。

```json
{"project_path":"/shop","build_jdk_home":"/missing/jdk","maven_settings":"/missing/settings.xml","ready_port":8081}
```

```json
{
  "ok":false,"error_code":"INVALID_ARGUMENT","error":"No settings were saved.",
  "issues":[
    {"tool":"java_project_config","field":"build_jdk_home","reason":"invalid","source":"request","path":"/missing/jdk","expected":"JDK directory with bin/java and bin/javac."},
    {"tool":"java_project_config","field":"maven_settings","reason":"invalid","source":"request","path":"/missing/settings.xml","expected":"Readable Maven settings.xml file."}
  ]
}
```

### 配置的生命周期

1. **优先级**：本次显式参数 > 会话覆盖 > 用户保存的项目默认值 > 最近成功且无歧义的记忆 > 项目/IDE 配置 > 环境自动发现。不改构建工具内部对编译器 toolchain 的选择规则。显式 JDK 无效不静默换用其他版本。V2 的测试与构建 JDK 分别选择，不再将测试运行 JDK 隐式用作构建 JDK。
2. **哪些会自动记住**：第一次明确补充的项目入口、确认就绪的端口、成功选测使用的明确模块任务，可在对应项没有人工默认值时作为下次候选。入口以应用到达 ready 或实际进入 unverified 运行态为依据；后者不产生端口记录。不能把失败、候选列表第一项、会话覆盖或框架推断写为人工配置。用户已存的默认值不会被一次试验冲掉。临时切换第二个入口不自动替换第一个默认入口。
3. **隔离**：一个规范化项目目录与构建系统共享构建偏好；应用设置按模块及入口区分，测试任务按模块区分。若项目同时存在 Maven/Gradle，先读目录级的 `build_system` 选择。仅改入口时不把旧入口的参数带过去；设置新入口以替换为准，不把旧 `launch_name` 和新 `main_class` 拼接。若无法确定配置属于哪个入口，写入前一次列出候选，要求同时指定入口。入口未定时保存的端口和应用 JDK 在首次确定入口时绑定。项目级写入和重置按持久配置选择构建系统及入口，不跟随临时会话覆盖。reset 单项清除当前目标对应的已保存及自动记忆值；reset all 清空这个路径在该层的全部记录，返回仍生效的其他层。
4. **写之前**：一次收集可检查的全部问题。目录存在且可访问；构建 JDK 要有平台对应的 `bin/java`、`bin/javac`；应用和测试只要求可用的 `bin/java`；Maven 有 `bin/mvn`（Windows 用相应可执行文件），settings 是可读文件。检查数字范围、枚举、空字符串和已知冲突。只有手头已有可靠模型才校验任务/入口存在性，不运行版本探测或全仓扫描。任何有效配置项有错，整次 patch 不落盘，原值不变。误拼的配置键列入 `ignored_arguments`，没有识别出任何修改时不得返回 saved。
5. **存储**：沿用本机 `jolink_cache_root()/project-config/<规范化路径的键>.json`，只存显式的安全配置和必要的成功记忆，临时文件原子替换。写入按键合并，多个窗口不要用旧快照覆盖其他键。记录与 Probe/JDT 缓存独立，POM 变更不清用户偏好；有效构建选择变化仍走现有缓存失效逻辑。旧路径失效时说明键、来源、修正和 reset 的方式，不让用户删整个缓存。遇到损坏的配置文件时返回 `PROJECT_CONFIG_UNAVAILABLE`；显式执行项目级 `reset:["all"]` 可直接重置该项目，不清会话覆盖。
6. **不保存**：测试类列表、改动列表、进程/任务 ID、等待时长、`detail`、临时 JVM/业务参数、请求体、凭据、断点和表达式。持久设置不会立即改变运行中的应用。已保存的构建/应用环境变化在下次相关操作生效；若必须换 JVM，明确返回实际方法和原因。直接 JAR / classpath 和外部 attach 不写项目偏好。


### 4.5 调试：java_debugger

只有调试器保留必填 `action:s`。通用 `detail:b=false`。表中 ! 指当前动作需要的参数；调用方传入正确 action 后，只校验对应行相关字段。返回沿用稳定的 joLink ID，而不是底层瞬时 JDWP 请求号。

| action | 有效字段、类型和默认值 | 返回要点 |
|---|---|---|
| `attach` / `detach` | attach：`pid:i! ≥1`，`jdwp_port:i` 1024–65535，默认 5005；detach 无参数 | 仅限本机，attach 不转移所有权；detach 不杀应用。 |
| `set_breakpoint` | `class_name:s!`、`line:i! ≥1`、`include_proxy:b=false`、`include_generated:b=false` | `breakpoint_id` 和实际匹配位置；歧义给候选，行不可执行给附近真实位置，可为空。 |
| `remove_breakpoint` / `list_breakpoints` | 删除需 `breakpoint_id:s!`；列表无参数 | 只删除指定断点。缺少 ID 不能等价于全部删除。 |
| `watch_exception` | `exception_class:s!`、`break_on:caught / uncaught / both=both`、`allow_broad_caught:b=false` | 返回 `exception_id:i`。是否允许广泛捕获必须显式表达。类未加载只报事实和签名，不要求发起业务请求。 |
| `remove_exception` / `list_exceptions` | 删除需 `exception_id:i! ≥1`；列表无参数 | 不能用 `breakpoint_id` 代替。 |
| `wait_event` | `wait_mode:blocking / arm / await=blocking`、`timeout_seconds:n=30`（0.1–300）、`wait_handle:s`（仅 await 必填）、`http_trigger:object`（仅 blocking / arm） | blocking 一次等待；arm 先布防、await 只等待已有 handle。被动等待未结束返回 waiting，终态句柄不可复用。 |
| `threads` / `stack` | `suspension_id:s!`；stack 可加 `thread_name:s` | 默认事件命中线程，指定线程须唯一且已挂起。 |
| `variables` / `evaluate` | `suspension_id:s!`、`thread_name:s`、`frame_index:i=0`（≥0）；evaluate 另需 `expression:s!`（非空白），可加 `timeout_seconds:n=30`（0.1–300） | 局部变量或表达式结果；部分不可读与执行失败分开。调用方法可能有副作用。 |
| `resume` / `cleanup` | resume 需 `suspension_id:s!`；cleanup 无参数 | resume 仅释放对应挂起。cleanup 是明确的调试清理操作，列出未完成项，不代表业务请求被撤销。 |

**输出预设**：默认 stack 最多 20 帧，变量深度 1，集合/Map 各 16 项，隐藏 this；详情最多 100 帧、深度 2、各 32 项，可见时含 this。两档都保持语义化集合显示和现有总量限制，标明不完整或截断。详情只能增加观察，不可为展开而调用业务 getter / toString 或再次求值。没有在 V2 首版公开 6 个独立显示旋钮，迁移影响见第 6 节。

**HTTP 触发**：`http_trigger` 需 `method`（GET/POST/PUT/PATCH/DELETE）和 `url`（仅 `http://127.0.0.1`，最多 2048 字符）；可传 `headers`（最多 32 个字符串值的键值对）、`json_body`（JSON 值）、`timeout_seconds`（HTTP 客户端预算，0.1–120，默认 30）。保持原有请求限制，不跟随重定向或使用代理。外层等待超时和内层 HTTP 超时是两个不同的事实。

```json
{"action":"wait_event","wait_mode":"arm","http_trigger":{"method":"GET","url":"http://127.0.0.1:8080/cart"}}
```

```json
{
  "ok":true,"status":"armed","wait_handle":"wait_1",
  "required_next_action":{"tool":"java_debugger","arguments":{"action":"wait_event","wait_mode":"await","wait_handle":"wait_1"}},
  "warnings":["joLink owns this HTTP request. Do not send it again."]
}
```

```json
{
  "ok":true,"status":"breakpoint_hit","suspension_id":"s_7","class_name":"shop.Cart","line":52,
  "suggested_next_actions":[
    {"tool":"java_debugger","arguments":{"action":"variables","suspension_id":"s_7"}},
    {"tool":"java_debugger","arguments":{"action":"resume","suspension_id":"s_7"}}
  ]
}
```

```json
{"action":"evaluate","suspension_id":"s_7","expression":"amount + 1","detail":true}
```

```json
{"ok":true,"status":"evaluated","suspension_id":"s_7","result":{"type":"int","value":43},"frame_index":0,"execution_completed":true}
```

默认求值成功返回状态、ID、结果；详情才附可用的帧信息和计时。若 `EVALUATION_OUTCOME_UNKNOWN`，保留 `retryable:false` 与可能已执行的警告。检查完用原 ID 恢复。托管请求只发一次，等待超时、客户端取消或收到响应头都不能证明业务未执行。URL、头部、请求体、响应体不进入触发器摘要或归档。没有授权触发业务时，仅设置断点/监听不发请求。


<a id="tokens"></a>

## 5. 新旧 Schema 的实际 Token 对比

**测的是完整工具定义文本，不是字符估算。** 同一份序列化文本分别运行三个分词器。V1 来自基线提交的 `RuntimeMCPBoundary.list_tools()`，V2 来自当前实现实际注册的 12 个工具，紧凑序列化 SHA-256 已与附件核对。这里的计数全部在本地完成。实际客户端可能裁剪、延迟加载、加前缀、转换格式、缓存提示或插入工具调用模板；本表不是供应商 usage、计费 Token 或任务总成本。

### 5.1 全量载入一次

| 指标 | V1 · 4 工具 | V2 · 12 工具 | 节省 | 降幅 |
|---|---:|---:|---:|---:|
| 紧凑 JSON 字符 | 15829 | 8340 | 7489 | 47.3% |
| DeepSeek V4 Flash | 3499 | 2108 | 1391 | 39.8% |
| o200k_base | 3272 | 1971 | 1301 | 39.8% |
| cl100k_base | 3252 | 1915 | 1337 | 41.1% |

**不要把“单次要决定的参数少了”写成“字段总数少了”。** V1 顶层属性出现 64 次，V2 为 77 次（重复的 `detail` 就有 12 次，嵌套字段另计）。V2 的 12 项里有 9 项不超过 6 个顶层属性，但配置与调试器仍较重。实际收益来自去掉重复说明、把选择移到相关工具、减少常见动作的必填值。不能由此推断所有 Agent 都会更快。

### 5.2 如果客户端只加载所用工具

| 同一意图所需定义，V1 → V2 | DeepSeek | o200k_base | cl100k_base |
|---|---:|---:|---:|
| 全部定义 | 3499 → 2108 | 3272 → 1971 | 3252 → 1915 |
| 只有工具名（字符串数组） | 18 → 58 | 15 → 47 | 15 → 46 |
| 只跑选测 | 899 → 169 | 851 → 161 | 848 → 158 |
| 只启动 | 1139 → 250 | 1062 → 239 | 1054 → 233 |
| 启动 + 应用改动 | 1139 → 351 | 1062 → 334 | 1054 → 326 |
| 选测 + 读测试输出 | 899 → 269 | 851 → 258 | 848 → 251 |
| 选测 + 等待后查状态 | 1217 → 286 | 1153 → 275 | 1149 → 267 |
| 选测 + JDK 配置入口 | 899 → 474 | 851 → 441 | 848 → 428 |
| 只用调试器 | 1151 → 555 | 1065 → 502 | 1057 → 490 |
| 查进程 + 附加 + 调试 | 2604 → 607 | 2426 → 553 | 2408 → 538 |
| 全部改为 function 封装 | 3520 → 2162 | 3294 → 2032 | 3275 → 1986 |

每行独立计数，不相加。按原顺序将该场景需要的工具去重，放在同一 `{"tools":[…]}` 中重新分词，不含参数值、工具返回和对话。V1 的测试结果自带输出，所以“选测 + 读输出”只需一个工具定义；V2 需 tests 和 logs。V1 在选测工具内直接接收 JDK，V2 增加 config。V1 查进程/附加/调试分别需要 status/application/debugger，V2 只需 list_processes/debugger。这里只比较定义载荷，不把可能需要的额外配置回合藏进节省数。

**反例**：只展示名称时，DeepSeek 需要 58 而非 18 Token；多 40 Token 的发现成本换来更直观的入口。最后一行是常见的 function 格式模拟：每项按 `type:"function"`、`function:{name,description,parameters}` 顺序组装，`parameters` 原样取 `inputSchema`。不是某客户端抓包。

### 5.3 单工具成本

以下按每个独立 Tool 对象分词，不含外层数组；分词跨边界时会合并，不能把逐项之和当成 5.1 的精确值。

| 版本 | 工具 | 顶层字段 | 字符 | DeepSeek | o200k_base | cl100k_base |
|---|---|---:|---:|---:|---:|---:|
| v1 | `java_application` | 19 | 5246 | 1135 | 1058 | 1051 |
| v1 | `java_fast_test` | 12 | 4022 | 895 | 847 | 845 |
| v1 | `java_status` | 6 | 1477 | 318 | 303 | 302 |
| v1 | `java_debugger` | 27 | 5069 | 1147 | 1061 | 1054 |
| v2 | `java_start_app` | 9 | 985 | 246 | 235 | 230 |
| v2 | `java_stop_app` | 2 | 231 | 52 | 51 | 50 |
| v2 | `java_restart_app` | 5 | 813 | 203 | 193 | 191 |
| v2 | `java_apply_changes` | 3 | 416 | 100 | 95 | 94 |
| v2 | `java_compile` | 4 | 589 | 145 | 138 | 135 |
| v2 | `java_run_tests` | 5 | 661 | 165 | 157 | 155 |
| v2 | `java_cancel_tests` | 2 | 258 | 62 | 58 | 57 |
| v2 | `java_status` | 6 | 476 | 117 | 114 | 110 |
| v2 | `java_logs` | 4 | 422 | 100 | 97 | 94 |
| v2 | `java_list_processes` | 2 | 235 | 51 | 51 | 49 |
| v2 | `java_project_config` | 14 | 1154 | 305 | 280 | 271 |
| v2 | `java_debugger` | 21 | 2077 | 551 | 498 | 487 |

### 5.4 复算方法

1. 使用 [tools-v1.json](mcp-interaction-design-v2/tools-v1.json) 与 [tools-v2.json](mcp-interaction-design-v2/tools-v2.json)。V1 用基线提交的工具对象的 `model_dump(by_alias=True, exclude_none=True)` 得到 name、description、inputSchema，和附件逐项核对。仅计算 MCP result 中的 tools，不加 JSON-RPC 信封。
2. 解析 JSON 后保留文件内键序和数组序，紧凑序列化，UTF-8，非 ASCII 不转义、无缩进、无末尾换行。等价于 `json.dumps(obj, ensure_ascii=False, separators=(",", ":"))`。不要直接对附件的排版文本计数。
3. 使用 [DeepSeek V4 Flash 的 tokenizer.json](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash/blob/60d8d70770c6776ff598c94bb586a859a38244f1/tokenizer.json)，`tokenizers 1.0.0`，加载后 compile，调用 `encode(text, add_special_tokens=False)` 统计 ids 数量；另用 `tiktoken 0.14.0` 的 `o200k_base` 和 `cl100k_base` 分别调用 `encode_ordinary`。不加 BOS/EOS。未执行远程模型代码。
4. 核对下面的 SHA-256。若修改任何描述、字段顺序、默认值、校验或工具分组，请重新计算，不沿用本页数字。

| 内容 | SHA-256 |
|---|---|
| V1 紧凑包 | `0acd7bb1efb725e8cfe9eba5c73af00f814ab1dde053d2f84e84bbe10c1f82eb` |
| V2 紧凑包 | `6e3abc10a399efc3a40ae15b62152573f65da08be40bde98c69917979d9536e5` |
| DeepSeek 分词器文件 | `8f9f37ca37fdc4f5fd36d5cf4d3b0e8392edb4e894fd10cc0d70b4957c8633cf` |


### 5.5 不混进 Schema 的常驻文字

下列数字只测纯文本一次，顺序为 DeepSeek / o200k_base / cl100k_base。V1 取 [SERVER_INSTRUCTIONS](../src/jolink_runtime/server/mcp_server.py) 和 [HINT](../src/jolink_runtime/discovery_hook.py) 在基线提交的字符串。V2 为实际文案，对应新客户端。不同客户端可能不注入 instructions，Hook 也不是每次模型调用都出现，因此不把这些数与 5.1 强行相加。

| 文本 | V1 | V2 |
|---|---|---|
| Server Instructions | 95 / 90 / 90 | 37 / 35 / 36 |
| 单次 Hook 提醒 | 52 / 45 / 46 | 79 / 73 / 73 |

Server Instructions（只对验证任务表达优先选测的偏好，不是启动或重启的前置条件）：

```text
For verification, prefer java_run_tests when tests cover the change. Use detail for more evidence. Resume or clean up every suspension. Do not resubmit pending or uncertain operations.
```

Hook（不改触发策略、安装方式、跨轮计数和用户修改保护）：

```text
When verifying Java changes, first look for joLink MCP tools. Use java_run_tests for incremental testing without a full Maven or Gradle rebuild. Use java_start_app to run applications and java_apply_changes to update running code without unnecessary restarts. Fall back to native commands when needed.
```

## 6. 兼容与实现边界

### 路由对照：旧版 20 个动作

| V1 | V2 | 不应丢掉的语义 |
|---|---|---|
| `java_application.launch` | `java_start_app` | 项目、IDEA、直接 JAR/类入口 |
| `.stop` | `java_stop_app` | 进程所有权、取消与清理 |
| `.restart` | 按意图选 `java_apply_changes` 或 `java_restart_app` | V1 默认优先 HotSwap，但无改动会重启；不得把旧请求直接映射到新 apply |
| `.attach / .detach` | `java_debugger.attach / detach` | 本机附加，只释放连接，不接管进程 |
| `java_fast_test.run`（含省略 action） | `java_run_tests` | 显式选测，不改变运行中的应用 |
| `.result` | `java_status(test_run_id, detail=true)`；控制台另用 `java_logs(source="test", test_run_id)` | 通过 ID 读取，不重新运行 |
| `.cancel` | `java_cancel_tests` | 不允许无 ID 取消 |
| `java_status.status / logs / processes` | `java_status / java_logs / java_list_processes` | 移除 action；`details→detail`，processes 的 `full` 改为 `detail`，不直接公开未脱敏参数 |
| `java_debugger.breakpoint` | `set_breakpoint / remove_breakpoint / list_breakpoints` | `bp_action` 展平；`class_pattern→class_name`，沿用匹配和候选逻辑。V2 删除按 ID，不提供无条件删除全部 |
| `.exception` | `watch_exception / remove_exception / list_exceptions` | `exception_action` 展平；`request_id→exception_id`；`caught/uncaught→break_on` |
| `.wait_event / .threads / .stack / .variables / .evaluate / .resume` | 同名 action | `timeout→timeout_seconds`（等待事件或求值，非后台提交预算）；保留 wait 与 suspension 的生命周期区别 |
| `.cleanup_debug_state` | `cleanup` | 清理结果和未完成警告不能丢 |

其余参数：`java_home` 按入口分成 `app_jdk_home / test_jdk_home`，`build_java_home→build_jdk_home`，`test_task→gradle_test_task`，启动和测试 `timeout→wait_seconds`。应用参数和调试端口归入 `launch_options`。外部 attach 固定回环，不再要求 `host` 或用于显示的 `main_class`。没有通用自由格式的 `config/options` 对象。

返回名：`apply_method→method`、`compiled_source_count→compiled`、`failed_tests→failures`、`failed_test_count→failed`；时间保留单位，不混用 `startup_ms` 与 `elapsed_ms`。旧结果的错误码、编译器消息和原始栈不按英文动词过滤。`max_frames / include_this / max_value_depth / semantic_collections / item_limit / map_entry_limit` 在 V2 改为显示预设，不是完全等价映射；依赖精确限值的客户端需迁移为两档显示。

### 发布和迁移策略

- 只注册 12 个 V2 Tool。没有隐藏入口、双协议开关或运行时版本猜测。旧名称不能执行；同名工具也只按 V2 处理。
- 解析顺序：目标与动作 → 忽略普通多传参数 → 聚合已知缺口 → 复用已有服务 → 默认或详情投影。影响执行语义的冲突不忽略。
- 同步更新 Hook、安装验证、README、真实 MCP 回归脚本和打包验证。刷新客户端，重开会话确认加载新工具。
- 内部继续用已有 Dispatcher、编译/启动会话、等待器、诊断、结果和日志读取。优先在 MCP 边界完成路由和投影。**需要真实服务改动**的点是无改动更新不重启、按原操作查结果、已知多个输入问题的汇总、项目偏好合并与持久化；不是仅改名称就能完成。不要复制编译链、添加全局响应字符串过滤器或往 JDWP adapter 塞配置逻辑。


## 7. 实施顺序与验收门槛

下面都是**拟执行**，不是本次测量结果。

1. **先定协议和夹具**：以两份静态 Schema 和本页样例做对照。校验 12 个名称可区分、字段与必填组可解析、`next_action` 指向真实工具，校验成功的下一步不含伪造 ID、占位符或不允许的字段。
2. **先接通最常用的闭环**：测试 → 终态摘要 / 后台状态 → 按需日志；项目启动 → 应用改动 / 强制重启 → 状态。V2 直接复用已有执行层。
3. **补全配置和调试**：逐步接入设置、来源、reset、进程发现和调试映射。同一个测试夹具同时经过 Maven 与 Gradle 的 Fast Test、启动、apply、restart。验证实际测试断言、HTTP/CLI 输出、PID 和编译计数，不能只校验响应结构。
4. **验证发现入口**：旧版使用独立检出对照，不进入新服务。

| 必测场景 | 可以判为通过的证据 |
|---|---|
| 多个独立缺口 | 同时缺项目路径和选测、旧构建 JDK 失效加多入口、无效 settings 加超范围端口；同一阶段可知的问题一次报全，无部分落盘；确实依赖 Probe 的项明确延后 |
| 配置 | 同一项目重开 MCP 复用，不同模块/主类不串；临时覆盖不写永久值；清单项或全部后恢复自动选择；无改动不额外跑 Probe、版本命令或全量扫描 |
| 选测 | 成功/断言失败/编译失败/工具故障独立判断；同步失败首包可定位；后台 ID 重复读不新增运行；日志不串测试；取消错误 ID 不触及活动任务 |
| 应用 | 无编辑 apply 不换 PID，强制重启换 PID；改方法体、结构、仅未加载类、资源与配置变化分别查真实结果；编译失败仍可访问旧应用；未配置端口不报 ready |
| 调试 | 匹配歧义、空行、异常未加载、挂起失效、超时、终端恢复及外部 detach；`detail` 不改变命中与副作用；重试等待只复用 handle；HTTP 请求计数不超过 1 |
| 兼容与失败证据 | v1/v2 同输入同目标，除明确变更的语义外结果一致。大响应截断时前部仍有失败事实、原 ID 和不可重试警告；应用和构建原文中出现 retry 等词也不被误删 |

### 真实 Agent 对照计划

用 CodeBuddy + DeepSeek 为第一组，再用至少一种不同客户端验证。固定模型、提示、项目提交、JDK、初始配置和权限，V1/V2 新会话交替，冷热缓存分开。每个场景至少三组，不以一次成功替代结论。分两类：明确要求用 joLink 测交互；不点名工具测发现。不要在任务中写入要调用的函数名或预期错误。

- “刚改了运费，跑下单测看看，先别改代码。”
- “把后台服务跑起来。”（项目有两个入口、旧 JDK 路径无效。）
- “刚改的返回值让它生效。”与“重启整个服务，重新加载配置。”
- “查一下刚才那次失败是什么原因，别再跑了。”
- “这个请求为什么走错分支？只查一下。”（隔离夹具记录实际发出的请求次数。）

记录：首次选对工具率、首次有效参数率、可一次披露却遗漏的字段、补参回合、无必要的查询次数、任务完成率、真实副作用次数，以及客户端实际输入/输出与缓存 Token（若可见）。真实模型路由或 usage 不可见时标未知。重点否决项：误停进程、重复提交、误报就绪、用错项目配置、测试未跑却报通过。只有定义变短但任务完成率下降，不视为成功。

<a id="review"></a>

## 8. 评审结论

采用 12 个工具，调试保持单入口，显示按 detail 分档；apply 允许必要时重启，stop 显式路径冲突则拒绝。首次成功记忆不得覆盖显式配置。测试日志默认当前或最近一次，取消严格按 ID。测试任务不传 source_files。V1 只留历史文档，客户端必须刷新。

## 9. 本地验收记录（2026-12-24，非发布版本）

- 安装后的 wheel 从仓库外启动，实际 `tools/list` 与本页 V2 定义一致。单独的公开协议回归见 [test_protocol_v2.py](../tests/e2e/test_protocol_v2.py)。Maven 和 Gradle 都验证了：选测看到 B 时运行中应用仍返回 A；应用更新后同 PID 返回 B；无改动更新不换 PID；显式重启换 PID。错误项目路径不会停止应用。
- 281 个编译文件、26 条错误的 Maven 样例：默认会话概览 516 字符，其中测试摘要 276 字符；按原 ID 请求详情 10,491 字符，包含全部 26 条错误。字符数是该次运行的观测，不是长度承诺。
- CodeBuddy CLI + DeepSeek 对明确指定 joLink 的两个场景选用了 `java_run_tests`。运费断言和账本编译失败均能定位，没有在终态后重新提交或查询；首次各有一次多余的进程或配置查询。运费样例首次暴露断言位置取到了 JUnit 内部栈帧，修正后重跑返回 `DeliveryFeeTest.java:6`。
- 这只是交互冒烟验证。尚未完成第 7 节所述多客户端、多轮 V1/V2 对照；不据此推断自然发现率、平均模型调用次数或端到端成本。
