# joLink 兼容性跟进 · 2026 年 12 月

更新：2026-12-16。此处接续[旧文档](java-compatibility-followup-2026-09.md)，保留原 U 编号。旧文档包含多轮历史结论，这里只迁移仍存在的问题、已知限制和需要补证的场景。后续按根因更新，不按仓库重复开项。

长期处理方法与执行顺序见[Java 构建兼容性方案](java-build-compatibility-strategy.zh-CN.md)。本页保留具体项目、复现证据和未解决项。

## 12 月 16 日：APT 读取 CLASS_OUTPUT 资源

- 原始复现：Maven + Spring Boot 3.5.15，原生 3/3，旧版 Fast Test 2/3。
  工程可以启动，但生成的配置元数据没有合并附加 JSON。修复后原选测 3/3，
  真实 MCP 的启动和 restart 都读到了合并结果。单独改过滤资源也能增量更新。
- 机制：Worker 先保留 JDT 实际输出，再按本模块、当前作用域读取构建工具准备好的资源。
  Maven 读过滤后的资源副本；Gradle 只映射实际与 Java 编译输出重合的资源目录。
  不把运行时 classpath 当成编译输出，不暴露旧的外部 class，不改变处理器写入位置。
  文件读取和缺失记录沿用 SOURCE_PATH 的输入追踪，变动时刷新对应工程。
- [独立处理器与反例](../tests/e2e/test_processor_class_output.py)：main/test 读同名资源，
  修改、删除、恢复、重开 MCP，核对生成类、HTTP 与实际编译后端。Gradle 默认分离的资源
  不可见；JDT 中处理器自己写的同名文件优先。测试和应用分别验证。
- 边界：只覆盖通过 Filer 读取的普通 CLASS_OUTPUT 资源，不额外映射带模块前缀的名称，
  不推断任意文件系统读取。Gradle 编译动作与处理器资源读取是两个独立问题。

## 12 月 15 日：新增原生主编译通过的 25 项

[固定清单](../tests/regression/java/jre-25.json)与原 100 项无重叠。Dot 使用 `bc52398`，仅保留原生
`compile` / `classes` 成功的样本；其余 75 项缺少逐项证据，不计作 joLink 失败，也不能外推陌生项目成功率。
本地在 `bdb0f1f` 上针对异常项复测 Fast Test，未对全部 25 项做新一轮全量验收。

- **编译**：16 项 JDT 首编及编辑后字节码通过；1 项 JDT 主编译失败；3 项走原生；5 项准备失败。
- **选测**：14 项 JDT、2 项原生后端选测通过；3 项跑到测试但未通过，6 项未进入测试。
  WebMagic 的 5/6 是 5 过、1 个 `@Ignore`，原生与 MCP 一致。不能把编译成功等同于测试成功。

### 可复现的产品差异（按机制分组）

| 问题 | 实测与归因 | 通用方向 |
|---|---|---|
| 已修：Gradle 内部 API 版本差异 · c011 Brigadier | 4.10.2 + JDK 8 在 settings 阶段缺少任务事件类型。修复后原生与真实 MCP 均通过 `StringReaderTest` 65/65，无改动编 0，改动后增量编 1 个文件；隔离副本加 HTTP 入口验证启动和 restart。 | [通用性验证](java-build-compatibility-strategy.zh-CN.md#gradle-内部-api-首轮收敛2026-12-16)：普通子模块、复合构建、buildSrc、文件树与 ZIP 输入，未覆盖所有插件。 |
| Java 编译平台语义 · c014 Dilithium | JDK 17 的原生 `PerfTest` 1/1。POM 只设 source/target 8，未设 release；[平台选择](../src/jolink_runtime/launch/maven_module_world.py) 实测给 JDT 选了 JDK 8，缺少 `Provider(String,String,String)`。最小例 javac 17 的 source/target 8 能编，release 8 不能编；前者用 Java 8 运行抛 `NoSuchMethodError`。 | 区分字节码级别和可见 API，保留显式 release、平台类库和编译工具链约束。用 17→8 两种配置及 8/17 真实运行验证，不能一律放开高版本 API。 |
| 已修：先编译再生成 · c035 Spring AI | `42bdf6dd` 原来的 `UNMAPPED_SOURCE_PRODUCER` 已消除：JDT 编译上游，Gradle 生成，再由 JDT 编译下游。测试和应用分别持久化。 | [实测与独立样本](java-build-compatibility-strategy.zh-CN.md#gradle-读编译产物的生成器2026-12-17)。禁用 Ollama 开发服务和自动拉取，未验证 Docker。 |
| 已修：原生构建清除测试 JVM 的临时依赖 | [realworld-spring-boot-native](https://github.com/softwaremill/realworld-spring-boot-native/tree/bf9a2d961abde66f24602926ec90f98ea10b754b) 的 `clean` 清除了解出的测试 agent。保留构建目录内 JVM 参数引用的文件后，原生和 MCP 的 `TagTest` 均为 3/3；应用重启后 HTTP 更新，重复测试和无改动重启均编 0。 | 保留原生编译动作及 Hibernate 增强，不把它计作 JDT 命中。 |
| 部分：JSqlParser 的生成源码与泛型诊断 | [bfcfd546](https://github.com/JSQLParser/JSqlParser/tree/bfcfd5469942f43d7488af50eb5e5ec9d0a02f52) 的 JavaCompile 主、测任务共享 16 个生成 Java 文件和一个中间文件。修复后应用使用 JDT，改 .jjt 后实际增量编译 1 个文件，HTTP 读到新生成值。 | 测试工程中 `MySqlAlterAddGroupAstTest.java:88` 的 AssertJ 泛型调用报 JDT 诊断。Fast Test 回退 Gradle，`CCJSqlParserUtilTest` 53 通过，2 跳过，与原生一致。 |
| 已修：Gradle 维护任务与应用启动路径混用 | [Junrar 51ea7dc](https://github.com/junrar/junrar/tree/51ea7dc09262bd56cd191159acddea31bee65c5b) 的唯一 JavaExec 指向维护主类。按入口匹配后，离线 Fast Test 的 `ArchiveTest` 26/26，应用 classpath 只有 main 与 SLF4J，不再混入 regressionTest 和 JUnit。 | 隔离副本用 Gradle 9.7.1 bin，临时 HTTP 调用方验证增量 restart 更新分卷名，无修改再重启编译 0。见[入口选择](gradle-modules.zh-CN.md#java-sourceset-与额外输出)。 |
| 上游多次编译与自举处理器 · c033 light-4j | `mask` 两边 8/8，编辑标记也通过，但整个模块链由 Maven 编译。`config` 先以 `-proc:none` 单编处理器，再执行 `compile-project`；实测 `compilerNativeSourcePasses=true`，下游处理器路径包含该模块输出。 | 复用已有上游制品缓存，先让 Maven 完成有顺序要求的模块并发布处理器制品，下游再判断 JDT 可用性；验证处理器改动、删除、重开和无改动复用。 |
| javac 专属参数触发不必要回退 · c044 AntiVPN | 原项目 Gradle 9.5.0 通过 1/1，MCP 记录 `UNMAPPED_COMPILER_ARGUMENT`。主模块、上游和 testFixtures 都带 `-XDignore.symbol.file`。最小例只加这一个参数就改走原生；原项目固定仓库优先级、用临时 init 脚本只撤此参数，JDT 编译 90 个文件、1/1 通过。 | 区分平台符号可见性需求和历史兼容参数。优先复用已有的首次编译验证和后端缓存，并覆盖真依赖非公开 API 的反例；不把整类 `-XD` 当警告忽略。 |

AntiVPN 的原样和撤参对照均通过原生选测、MCP 冷跑、复用与一次编辑后的字节码检查。
撤参后首编 90、复跑 0、编辑 1 个文件，实际为 INCREMENTAL。单次编辑端到端分别为 7.32 秒和
1.65 秒；两轮联网条件不同且各一次，只作方向性参考。撤参是临时试验，清单保留原配置。

### 准备失败与测试运行条件

- c051 Cactoos 4/4、c070 Twitter Anomaly Detection 23/23、c079 ApplicationPower 1/1、c098 boot-plus 7/7：
  Dot 只留下 `FAST_TEST_BOOTSTRAP_FAILED`。同项目、同选测在 `bc52398` 和当前版本上均通过真实 MCP，
  当前版本无改动复跑和编辑字节码也通过。原始 Maven settings、依赖缓存与网络条件未还原；
  不能认定修复或归因网络。下次保留 Maven 失败 goal、最内层异常和仓库 ID。
  Cactoos 本机原生 `test` 另在 `hone:pull` 缺少 Docker，不能声称原生测试对照通过。
- c034 Eventuate：原生 Gradle 与 MCP 的 Spring 容器同样缺少 `eventuatelocal.kafka.bootstrap.servers`；
  c035 Spring AI：两边均在创建 Ollama 容器时找不到 Docker。本地将 Ollama 地址隔离，未拉取用户模型。
  这两项需独立服务环境再跑，不能从 Dot 的 0/1 反推当时的异常。
- c045 marshalsec：Dot 报告主编译与增量通过、选测 0/17，没有原生同测或异常。该选测涉及不安全反序列化，
  仅保留登记，不在发版脚本执行，不算通过。
- 回归脚本：c070 原生实际 23 项；Surefire 和 TestNG 的 `junitreports/` 同时写出同名 XML。
  同轮双份报告只计一次，保留参数化调用；修正后两边冷跑和编辑后均为 23 项。

## 12 月 15 日：百项回归剩余问题（P2）

以下是固定提交的定向复测和待办，不是重新跑完 100 项后的通过率。原报告和仓库回归集
有些项目选测不同，复现时以这里标出的测试类为准。

### joLink 待修与性能优化

| 状态 | 证据 | 下一步与验收 |
|---|---|---|
| 待修：Maven 同路径资源覆盖 | [ordered-overwrite](../tests/e2e/test_maven_resource_reuse.py) 仍为 XFAIL。多个 goal 先写 A 再覆盖为 B；另一入口从头准备时，最终字节仍为 B，但文件时间戳改变，可能触发额外准备。尚未发现最终内容错误。 | 记录每个 goal 的写入和下游读取顺序，保留中间消费者对 A 的可见性。分别从 Fast Test 和启动进入，确认最终字节不变时不会使另一入口的缓存失效；真正改成 C 时两边都要更新。 |
| 待优化：Google Truth `d14afb50` | `core/PathSubjectTest` 通过。无改动约 0.59 秒；两次修改 `Fact.java` 后总耗时 3.55–3.75 秒，其中 Maven 准备 2.76–2.84 秒。JDT 复用同一个 Worker，实际为增量，各编译 51 个文件。 | AntRun 的 `copy-gwt-files` 确实读取并转换了改动的 Java 源码，不能直接跳过。先分开测 Maven 启动、复制和转换成本，再评估按受影响输出更新；校验 GWT 副本、删除和重开。 |
| P2-1 暂缓：Javalin `87182751` | 原选测 `io.javalin.TestRequest_Java` 在 JDT 编译时无法解析 Kotlin 提供的类型，如 `JavalinConfig`。 | 核对 Maven 混编任务顺序、Kotlin 输出和 JDT 实际 classpath。先验证 Java 单独编辑、Kotlin API 变化及无改动复用，不预判是 ECJ 语法问题。 |
| P2-2 暂缓：Checkstyle `2e146b00` | 原选测 `ApiUtilTest` 遇到 `MAVEN_COMPILER_EXECUTION_AMBIGUOUS`；单独启动 CLI 时 `org.apache.commons.beanutils` 模块无法解析。与下文 U5 的注解位置差异是不同问题。 | 分别核对多次 `testCompile` 的输入、输出与执行顺序，以及 CLI 的模块路径。修复后分开验证选测和启动／restart。 |

### P2-3：原生也失败，需进一步取证

- **ANTLR `f78555a0`**：`Antlr4MojoTest` 在 JDK 17、Maven 3.9.9 下仍为 0/4。
  joLink 的资源、临时配置和描述符缺口已修复。下一步先在原生 Maven 中缩小
  Takari 构造 `MojoExecution` 的失败条件；取得原生通过的组合后，用相同版本和选测复验。
  [复测详情](#100-项复测跟进maven-编译后任务和上游依赖)。
- **PiggyMetrics `6bb2cf9d`**：`account-service/AccountRepositoryTest` 在 JDK 17 下失败。
  原生 Maven 先在 JaCoCo 0.7.6 插桩时退出；仅关闭覆盖率后，原生与 joLink 均因
  Spring CGLIB 无法反射访问 `java.lang` 失败。单独用测试 classpath 放开该访问后，
  嵌入式 MongoDB 3.2.2 的旧 macOS 下载地址又返回 403。先在兼容的 JDK 和隔离数据库
  环境中建立原生基线，不给所有项目默认添加 JVM 开放参数。
- **数据库前提**：`Mybatis-Spring` 的 `PageMapperTest` 连接本机 MySQL 被拒；
  `springboot-security-open-template` 的 `contextLoads` 缺少 JDBC URL。原生与 MCP
  均复现，待有授权的测试数据源后再跑，不能算作选测通过。

### 本轮不再作为 Runner 缺陷跟进

- JUnit Pioneer 原选测从 `1437c2b` 的 0/1 恢复到 1/1；符合 Gradle 过滤规则的
  `PioneerUtilsTests` 原生与 MCP 均为 23/23。StubbornJava 的 `JsonTest` 两侧都是
  5 项通过、1 项跳过。
- 两次增量中，scaffold-clean-architecture、gradle-download-task、gs-actuator-service
  分别约 23–24 秒、4.9–5.6 秒、2.8–3.0 秒，三者均只重编 1 个文件且未重新准备。
  主要耗时在 Runner 内；其中 scaffold 的 6 个测试每个都在 `@BeforeEach` 执行 Gradle
  `wrapper`。这些时间不能直接归因于 JDT 或 Probe。

## 100 项复测跟进：Gradle 准备阶段（P1-3）

2026-12-14，macOS ARM64；定向复测原来未到 JDT 的 19 项及 WireMock。非同机性能对照。
按项目取有效入口，允许预热和匹配项目 JDK；不回写原云端结论。13 项 Fast Test 通过
（6 项 JDT、7 项 Gradle 原生，复跑均为 0 编译）。15 项使用临时 HTTP 入口验证启动和
强制 restart，不代表启动了各仓库的完整业务服务。见[阶段与日志](gradle-modules.zh-CN.md)。

- JUnit Framework：使用带 Git HEAD 的工程和真实 Jupiter 选测。解决项目隔离与配置缓存
  参数冲突、嵌套 Kotlin 会话文件误失效，以及上游编译模块参数泄漏到消费方 JVM。选测 7/7。
- 首轮 5 项卡在准备（见下方复测）：scan-gradle-plugin、Mockito 的仓库 TLS，image-comparison 的
  http-builder 0.7.2，OpenRewrite 的构建插件，Caffeine 的依赖解析与外层等待超时。
- 2 项可启动临时入口但未通过测试：BlindWatermark 缺本机 JNI，lion 缺 JUnit
  EngineDiscoveryListener。原生选测也复现对应问题。不要按 Gradle 退出码代替测试 XML。

### 12 月 15 日：依赖解析和仓库复测

复用上述 5 个固定提交，原生 Gradle 和真实 stdio MCP 分目录执行，使用已有依赖缓存。
联网对照启用本机 JVM 系统代理选项；网络和缓存都在变化，不能单独归功于代理。
支持通过 [GRADLE_ARGS 指定用户初始化脚本](gradle-modules.zh-CN.md#依赖插件与仓库)，
不自动改仓库顺序，也不假设配置好插件仓库就能替代项目依赖仓库。

| 项目 | 结果与剩余条件 |
| --- | --- |
| image-comparison `779aee6f` | 插件传递依赖 http-builder 0.7.2 在 Portal / Central 返回 404。显式脚本只为该模块补充归档源，原生和 MCP 选测 2/2。不是默认仓库即可下载。 |
| Mockito `6cdb5562` | 原生和 MCP 选测 1/1。Gradle 原生编译：额外资源任务通过 Provider 读取编译后的 class，Probe 提前读取会失败，现由实际任务完成后采集。 |
| Caffeine `9b5cd24e` | 原生和 MCP 的 Issue1970Test 1/1，另测 MCP CaffeineSpecTest 3092/3092。Fast Test 用 Gradle 编译；修正空 JVM 属性误传字符串 None。 |
| scan-gradle-plugin `826527fc` | 原生及 MCP 均到达项目私服，缺少构建脚本要求的凭据，未验证编译和运行。 |
| OpenRewrite `3e778fd2` | 默认构建无法解析动态版本的构建插件。仅为公开插件指定来源后，原生和 MCP 都卡在私服凭据。所选 2.27.4 插件需要 rewrite-core 8.93.11，公开 Central 同版本 POM 实测 404，未降级。 |

前三项均验证无改动 Fast Test 零编译，并在隔离副本临时 HTTP 入口实测启动返回 A、
修改源码后强制 restart 返回 B。这里只说明所选模块的运行行为，不代表完整应用或全仓测试。
另有离线 MCP 回归覆盖同坐标切换仓库、删除脚本与恢复、延迟输入和同任务其他资源变化。

## 100 项复测跟进：Maven 编译后任务和上游依赖

- ANTLR `f78555a0` 的 **Antlr4MojoTest** 是另一个选测，不能和下面的 31 项合并统计。
  JDK 17、Maven 3.9.9：现已读取 Takari 生成的 `test.properties`、有效的 settings 路径
  和本轮生成的 `META-INF/maven/plugin.xml`。joLink 与原生 Maven 仍为 0/4，
  都在 Takari 调用 `DefaultMojoExecutionConfigurator.configure` 时遇到
  `MojoExecution.getPlugin()` 为空。暂未定位原生失败的更深原因。
  实测无改动、两次单文件方法体修改和重开 MCP 均未观察到 Maven 子进程；
  两次增量各编译 1 个文件，总耗时约 0.94 秒（含执行失败的选测）。
  [独立插件工程](../tests/e2e/test_maven_generated_resources.py)另验资源、描述符和应用行为。
- Gson `b222bd63`，JDK 17：原生与真实 MCP 均通过 `SubsetTest` 和
  `EnumWithObfuscatedTest`（共 3 项）。JDT 负责 Java 编译，Maven 在私有目录依次
  复制、混淆、回拷。单独破坏混淆配置，连续两次失败均未启动 Runner，恢复配置后
  0 个 Java 文件重编，重做加工即通过。无改动不重复加工。
- JLine `dbf69919`，JDK 25：上游插件按需读取 test scope 的工具依赖，临时 POM
  不再误报为配置变化。下游 Fast Test 已切换到 JDT。原生 Maven 与 MCP 分别验证：
  `reader` 的 `AutosuggestionTest`、`LineReaderResizeTest` 共 13/13；
  `builtins` 的 `TreeCompleterTest`、`OptionCompleterTest` 共 2/2。
  前者引用上游测试目录；后者明确引用带筛选的测试 JAR，原生须跑到 package（单独 test 失败）。
- ANTLR `f78555a0`，JDK 21、Maven 3.9.9：原生与 MCP 的 `TestUtils`、`TestParseTreeMatcher`
  共 31/31。无需预装 antlr4-maven-plugin：在消费模块的执行计划解析前，Maven 先在
  私有目录准备插件和它的上游，JDT 编译两个测试模块共 136 个源文件。开发机已有外部
  依赖缓存，不代表全新机器可无网络启动。见[同 Reactor 插件回归](../tests/e2e/test_maven_reactor_plugins.py)。
- 上游主 JAR 与测试输出分开复用。只改消费方方法体时，以上三组均单文件重编；
  无改动及重开均 0 编译。上游测试制品变动时可触发消费方 FULL。
  [专项用例](../tests/e2e/test_maven_reactor_test_outputs.py)覆盖测试资源更新、删类、
  恢复、主 JAR 复用、JPMS 及过滤附件。未验证任意 classifier、同一模块多补丁目录及自定义打包插件。
- 启动使用隔离副本中的临时 HTTP 入口，验证了 JDT 启动、强制重启、
  HotSwap 和重开；不是仓库自带服务或全套测试。见[执行顺序与范围](maven-source-preparation.zh-CN.md)。

## 34 个曾走原生编译的项目

本轮使用固定提交、本地独立副本、真实 stdio MCP。**本轮重跑 Maven 16 项；Gradle 18 项沿用同日 `1facbd0` 的实测。** 这 34 项原本都走原生编译，不是随机样本；以下仅指 Fast Test 选中的消费方，不代表全仓编译、全部测试或业务服务启动。

| 构建系统 | JDT | 原生 | 项目选测通过 | 无改动复跑明确零编译 |
|---|---:|---:|---:|---:|
| Maven | 12 | 4 | 15/16 | 15/15 |
| Gradle | 11 | 7 | 16/18 | 15/16 |
| 合并观察 | 23 | 11 | 31/34 | 30/31 |

34 项均完成编译。只有首次通过的项目才复跑；另一项是 sample-boot-jpa，实际 Java 任务为 `UP-TO-DATE`，但 joLink 仍调用了 Gradle。JDT 路径也可能先由 Maven/Gradle 生产依赖、生成源码、处理资源或执行后处理。

### 后续复测：Gradle 原生编译不再因自己的资源输出重复准备

`sample-boot-jpa@8f663e8a` 的 `classes` 任务会更新资源目录下的构建时间。原生编译使用私有产物，Fast Test 和启动现在只跟踪原始资源与生成任务的输入，不再把资源输出当成改动；JDT 直接使用的资源仍受跟踪。另一个入口重建相同内容的生成 Java 时，复用已有的内容比较逻辑。

- 原版 `ResourceBundleHandlerTest` 1/1，使用临时 PostgreSQL 启动并重启，健康检查和构建信息均正常。无改动复跑、重开 MCP 后再测、启动和 restart，Gradle 守护进程均未收到新的构建请求。
- 隔离副本增加临时接口和对应测试，分别只改资源、只改 Java：选测先看到新值，旧 JVM 不变，restart 后 HTTP 依次为 `v1/A → v1/B → v2/B`。另有[生成器回归](../tests/e2e/test_preparation_reuse.py)覆盖输出删除和失败恢复。此次只复测该项目，不重算上表，也未改变它的编译后端。

### 本轮已验证：同 Reactor 注解处理器

`Randgalt/record-builder@d9c81ac6`，构建和应用 JDK 17。Maven 解析选中范围的显式 `annotationProcessorPaths`，按依赖顺序把本地处理器及其上游交给[共享制品缓存](../java/maven-probe/src/main/java/io/jolink/maven/ReactorArtifactCache.java)。JDT 加载版本固定的处理器 JAR；不把处理器路径合并到应用 classpath。项目自己声明的普通依赖仍遵循 Maven 作用域。

- 原版 `TestCollections` 5/5，冷 JDT 编译 118 个源码文件，复跑 0。另一个副本加临时测试和本地 HTTP 入口后 6/6；处理器搜索顺序为 processor JAR → JavaPoet → core JAR。未替换依赖版本。
- 先启动或先选测，另一边初次建模时复用两个上游制品。只改下游方法，Fast Test 与 HotSwap 各编译 1 个文件，不调用 Maven。强制 restart、重开 MCP 后分别核对实际响应和复用。
- 修改生成器产生的 `toString()`，Fast Test 先看到新内容，旧 JVM 不变，restart 后切换。只改 core 实现，再反向验证应用先更新、测试复用。处理器版本变化后，消费方可能需要 JDT FULL，不等于普通编辑也全编。
- 上游处理器本身编译失败时，测试及 restart 返回 `MAVEN_NATIVE_COMPILE_FAILED` 和失败模块；旧服务仍可访问，修复后恢复。**另一种失败**：处理器已编过，但生成了非法 Java 时，实际观察到 `JDT_STARTUP_COMPILE_FAILED`，完整 restart 失败后旧服务已退出。不能承诺所有失败都会保留旧 JVM。
- [处理器多模块用例](../tests/e2e/test_maven_reactor_processors.py)覆盖仅在测试生效的处理器、传递依赖、资源、生成类及错误恢复；[普通上游制品用例](../tests/e2e/test_maven_reactor_artifacts.py)覆盖 Shade、测试插件依赖和打包资源。尚未验证任意嵌套处理器链、运行时动态发现的输入或所有自定义 packaging。

### 仍走原生编译的 11 项

| 类别 | 项目与现状 | 下一步 |
|---|---|---|
| 旧目标平台（3） | perfect-ssm、ssm-demo 目标 Java 7，均 4/4；Mybatis-Spring 目标 Java 6，已编译，运行见下表 | 原生支持可用；不可简单放开 JDT 级别。需要对照语言、平台 API 和实际字节码版本。 |
| U8 旧 Lombok / 生成代码（4） | uReplicator 1.16.16、lion 1.18.12 缺配置桥 API；charity_hub 1.18.30 调用旧 ECJ 接口；sample-boot-jpa 在 record 的 Builder 上出现编译差异 | 暂缓。保留实际 JAR 和错误证据；不按项目名适配或替换业务依赖。 |
| 混编或额外构建行为（3） | CycloneDX 测试源码含 Groovy；FreeFair gradle-plugins 有未映射的版本源码生成，且测试含 Groovy；ArchForge 为 Java 25 预览参数和 Groovy 测试。三者原选测通过 | 先看 Java 与其他语言的真实依赖方向；仅当边界可分离时再拆编译任务。 |
| ECJ 泛型差异（1） | Gestalt 测试 JDT 首轮失败，Gradle 35/35；此前主源码可走 JDT | 缩小失败用例，和 U2 并行对照，不假定根因相同。 |

### 三个选测未通过的项目

与上表有重叠。不能将环境或原项目问题算成 JDT 编译失败，也不把它们记作测试通过。

| 项目 | 观察 | 后续验证 |
|---|---|---|
| Mybatis-Spring | 这轮仍在 Spring DataSource 初始化时连接 `localhost:3306` 被拒 | 使用获授权的隔离数据库和初始化数据，对照 Maven 与 Fast Test。 |
| springboot-security-open-template | JDT 编译通过，启动测试上下文时没有 JDBC URL 或可用内嵌数据库 | 按项目要求提供测试环境，复跑原生和 joLink；不假定自动替换数据库。 |
| lion | Launcher 1.6.2 配合 Platform Engine 1.5.2 缺 `EngineDiscoveryListener`。同日原生 Gradle 的 XML 也失败，`ignoreFailures=true` 让命令退出成功 | 保留依赖冲突诊断；此前独立统一版本后通过，不能算作原样成功。 |

### U6 复测：MyBatis 3.5.19 的 whitespace 不再触发重复准备

`mybatis/mybatis-3@ee0d4f48`，Maven Wrapper 3.9.9 离线、JDK 17，沿用定位时的
`-Dlicense.skip=true` 和 2 个可见处理器。父 POM 绑定的 `whitespace:trim` 既会改写
源码，又会把整个 `src` 纳入准备输入。仅设置 `whitespace.skip=true` 不会阻止收集输入。
现在由[开发期映射](maven-source-preparation.zh-CN.md)在收集前跳过，保留项目显式覆盖。

- 原 POM，真实 MCP 选测 `StringTypeHandlerTest`。修复前后各做三次单文件方法体修改，
  每次 4/4 通过。修复前后总耗时中位数 4.06 → 1.27 秒；修复后三次均 JDT 增量编译
  1 个文件，无 Maven 子进程，Worker 不变，class 中的标记随编辑更新，行尾空格保留。
  重开 MCP 后无改动复跑，0 编译、无 Maven 子进程。
- MyBatis 是库。另一副本添加临时入口和断言，5/5 通过。HTTP 返回 A，Fast Test
  先验证 B，旧应用仍为 A；强制 restart 后为 B，再通过 HotSwap 切换到 C。
  重开 MCP 后复用启动模型，仍返回 C。不是业务服务或整个 MyBatis 测试套件的验收。
- 另用组合工程将 21 组插件坐标（含历史坐标）的 44 个整理及检查目标绑定至
  `process-sources`。真实 MCP 选测列出全部 44 个跳过项，启动和 restart 后 HTTP
  均符合预期。覆盖的是本次选择的插件版本及目标，并非 21 个独立项目。

## 下一批建议

1. **继续查 Maven 重复准备。** Maven 同路径资源覆盖仍待排查。记录二次实际执行的任务、耗时、JDT Worker 是否重建，区分“准备慢”和“重新编译”。验证真改输入仍会更新。
2. **扩大抽样前补失效用例。** 本地脚本条件文件、生成器输入、可变的上游制品和多窗口同目录；对照无变更、只改辅助文件、删除、错误恢复、重开。不要为每个仓库增加专用开关。
3. **复杂编译先做最小对照。** 混编优先找只有测试用其他语言的工程；独立 ECJ 能复现时保留最小样例。旧 Lombok 仍按此前决定暂缓。

## 从 09 文档迁移：已复现、仍待处理

| 编号或领域 | 问题及验收方向 |
|---|---|
| U2 · Guava 31.1 | 暂缓。javac 原选测 4,274 项通过，独立 ECJ 3.46 复现同样的 14 条诊断：递归/交叉上界、捕获通配符强转、方法推断、重载与条件表达式。保留[最小样例](../tests/fixtures/compiler_compatibility/)与[严格对照](../tests/e2e/test_guava_compiler_compatibility.py)，不能把预期失败算通过。 |
| U5 · Checkstyle | 暂缓。泛型方法类型参数之后的注解归属在新版 ECJ 与原生 Eclipse Java Builder 上都出现 5 条错误。不同于已修的生成步骤和包目录映射。见 [JDT 升级记录](jdt-346-upgrade.zh-CN.md)。 |
| U8 · Lombok | 除上表外，1.18.20 的部分 `@Builder(toBuilder=true)`、Keyist 使用的 1.18.12 也有历史不兼容证据。不代表所有注解都失败；继续报告实际版本和异常。 |
| U6 · 准备成本 | MyBatis 的 whitespace 已解决。真实生成器输入变化仍会重新准备，没有逐 goal 的独立调度。 |
| 资源覆盖 | 仍为 XFAIL，见[复现条件与验收](#jolink-待修与性能优化)。 |
| U17 · 处理器文件输入 | 单个绝对路径已跟踪。输出型 `-A` 被当输入会多编一次；相对路径、目录、路径列表、隐式读写尚未完整覆盖。验收增删、恢复、撤参和重开。 |
| 旧 Gradle 原生缓存 | 4.10.2 的 main/test、5.2.1 的 test：仅改编译参数 Provider 的声明文件，joLink 能感知并调起原生编译，但原生任务仍可能 UP-TO-DATE。4.10.2 同工程原生对照强制执行后才报告新参数导致的编译错误。后续研究针对实际变化的任务失效，不对全部构建强制执行。 |
| Gradle 运行资源共享（已修，待旧版复测） | 运行入口保存准备后的资源快照。[resources 复现](../tests/e2e/test_gradle_build_boundaries.py) 已去掉 XFAIL，8.14 下切换资源后 Fast Test 读新值、旧应用保持旧值，restart 后才更新。4.10.2、9.9.2 尚未复测此项。 |
| JRE Worker | 合成处理器自行调用系统 javac 时，JRE 与完整 JDK 行为不同。保留原异常，不把普通 NPE 都判为缺 JDK。未确认是常见项目问题，暂不自动回退。见 [JRE 评估](jdt-worker-jre-evaluation.zh-CN.md)。 |
| 平台依赖 | BlindWatermark 在 ARM Mac 缺 `jniopenblas_nolapack`，原生 Gradle 和 joLink 都运行失败。旧版 Gradle 的 Probe 加载问题已解决，JNI 仍需匹配平台复测。 |

### 调试、重启与待取证反馈

- **求值上下文**：带类或方法类型变量 T/U 的帧仍可能无法解析，不能用擦除上界冒充原有赋值约束。还缺 `super`、内部类外部实例、部分嵌套类型简名。见[上下文对照](../tests/e2e/test_debugger_evaluate_contexts.py)和[泛型对照](../tests/e2e/test_jdt_snippet_generics.py)。
- **JDT snippet**：私有方法的引用类型参数、无接收者的静态导入、lambda 省略 this、lambda 块内声明命名局部类、裸 null 仍有具体反例。没有结果时不再报成功，但表达式本身未修通。保留[编译器对照](../tests/e2e/test_jdt_snippet_compiler.py)。大量不同表达式生成的类随业务 ClassLoader 存活，需量化 Metaspace；执行超时不会取消目标方法。
- **U9 后续**：已加载和未加载类已分开处理。HotSwap 不会替换正在执行的旧栈帧；要发起新请求、进入新方法验证。框架重新扫描、任意自定义加载器、命名模块增包不能一概当作普通热替换。真正失联或超过确认上限仍可能返回 `HOT_SWAP_OUTCOME_UNKNOWN`。
- **待取证**：曾有未配置 readiness 的 restart 后，本机接口仍返回旧内容。提示已修，缺失当时 PID、端口归属和产物证据，根因未确定。复发时记录同一请求的 MCP/应用日志、时间线、PID、端口、就绪和实际响应。不要把 `unverified` 当成业务就绪。

## 尚未完整覆盖的通用边界

这些不等同于已复现的故障。优先用真实项目证明有影响，再决定是否扩展。

- **Maven**：动态模块路径、非祖先聚合器、特殊 packaging、不同编译输入的多 execution、复杂正则和需要额外 fork 的生成链。区分必要生成、质量检查及会改源码的动作；protobuf / OpenAPI 等应按实际项目验证。
- **生成资源与后处理**：已接入 Sisu、Plexus 和 [Maven 插件描述符](maven-source-preparation.zh-CN.md)。未完整验证未声明且保留时间戳的原地改写、构建目录外的输出、自定义描述符位置或提取器。未知插件、复杂 Ant、归档与索引/描述符混用仍有原生路径。多模块后处理可能一起失效；后续按受影响输出核对。Plexus 对 Javadoc 与声明的关联仍为词法判断。见[后处理回归](../tests/e2e/test_maven_test_metadata.py)。
- **构建输入（U10/U12/U13）**：远端脚本、内存脚本、插件隐式 I/O、条件文件首次出现、构建中并发编辑不属于完整快照保证。Java 热扫描依赖 mtime/大小，刻意同时保持两者可能漏检。共享 JAR 尚无历史清理策略；缓存 JAR 丢失恢复后，JDT 可能因 classpath 变化重编目标模块。
- **Gradle（U14）**：常见混编、已声明额外输出、常规 included build 已有实现；仍需覆盖复杂自定义任务/变体、Android、混编 JPMS、未声明副作用及 Test 任务额外的发布/fixture 依赖。见 [Gradle 多模块](gradle-modules.zh-CN.md)。
- **测试运行**：自定义 Provider / ClassLoader、复杂 suite XML、迟绑定参数和 CLI 属性的完整传递、并行/重试/多 fork、完整 CI 矩阵和外部服务编排。已有开发调度提示，不承诺复刻原生执行顺序。
- **JPMS / APT（U16/U18）**：已覆盖测试有独立描述符的两种布局：[真实 MCP 用例](../tests/e2e/test_jpms_test_modules.py)检查模块身份、同名资源优先级、增量编辑、重开和应用隔离。JDK 17 下 Jackson Core `63005e3d`（异名）和 Jackson XML `b9826c87`（同名）的原选测分别为 1/1、2/2；应用验证使用隔离副本中的临时 HTTP 入口。复杂自动模块与服务加载、多重或外部 patch、模块版本元数据、`processor-module-path`、归档隐式 Java 编译及任意文件管理器行为仍有限制。
- **分发与平台**：补新版 Windows/Linux、不同 JDK 与 Maven/Gradle/处理器组合的真实运行，关注历史 ACL、国内镜像 403 和低带宽。Worker 使用的 Java 版本不是目标应用或测试 JVM 的版本。
- **后续能力**：跨 MCP 常驻 Worker、Test Runner 保活、受控 Spring DevTools 重启尚未实现；与现有磁盘恢复、HotSwap 分开评估。

## 不再作为待办

旧单模块 direct-javac 拦截、Java 17 编译、主/测试配置分离、Lombok 配置原始与生成路径、普通 APT 无位置错误漏报、已声明脚本与构建偏好变更、未加载类整轮强制重启、Error Prone 显式 IN_PLACE 保护均已有修复。旧记录中的“待查”或“未提交”不覆盖后续证据。
