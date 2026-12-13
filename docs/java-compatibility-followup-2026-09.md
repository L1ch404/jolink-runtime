# joLink 产品边界与兼容性跟进

长期目标是让 **4,000+ 个不同的开源 Java 项目**能用 joLink 运行适用的开发流程。
按上游仓库去重；多个 JDK、多个模块或几百个测试都是覆盖深度，不是更多项目。
Fast Test、应用启动／restart 分开记：测试实际执行，服务以请求和响应验收，CLI 以实际输出和退出码验收；
不把结构化拒绝、跳过、依赖没下载或仅创建进程计为通过。目标数字不是当前支持数。

兼容性按**根因**跟进，不按报错仓库分别补丁。修复时保留原项目、一个会暴露同一机制的不同配置
（最好是另一仓库），以及此前已通过且会走到该改动的用例。扩大抽样时单看两个数：
多少新仓库走通了、多少失败又落回已修的问题；后者是回归或上次修复范围不够。

## 12 月 13 日：共享 Maven 上游 JAR，下游使用 JDT

Maven 仍按实际执行计划准备必须打包的上游及其依赖（例如 Shade 重定位）。
Fast Test 和应用各有自己的 Probe 模型及编译工作区，但使用同一个
`maven-artifacts/<Probe 版本>` 缓存。每个生产模块记录上次输入和固定版本的 JAR 路径。
上游主制品作为普通二进制依赖，不再单独触发整组 Maven 编译；下游另有原生编译
或测试后处理要求时也使用已经准备好的 JAR。需要上游测试类目录时仍走原有流程。

- 一般下游 Java 修改只做 JDT 增量。首次进入另一条路径、配置变化等可能重新执行
  Probe 和准备步骤；同一上游的编译与打包输入未变，直接绑定已缓存制品。
- 上游 Java、资源、编译和打包配置、已观察到的插件文件输入、依赖或 JAR 缺失
  会触发相应检查。新的制品路径可使下游 JDT 重新全编；原 JVM 继续使用旧路径，
  restart 才切换。缓存不追踪任意插件隐藏的网络或文件输入，不自动清理旧版本 JAR。
- 真实 MCP，`apache/maven-surefire` 的 `f5560ed`：原版 ClassMethodIndexerTest 6/6，
  JDT 首次 145 个文件，无改动复跑 0。隔离副本另加 HTTP 入口和断言，核对
  Base64.class 的实际重定位路径。下游方法体编辑后测试和 HotSwap 均只编译 1 个文件，
  无 Maven 调用。修改上游重定位规则，任一侧先刷新时只打包一次，另一侧复用。
  删除缓存 JAR 后可补建；已有 JDT 工作区重开后第一次编辑曾因 classpath 变动重编目标模块。

回归：[Shade、原生消费者、测试插件依赖与打包资源](../tests/e2e/test_maven_reactor_artifacts.py)。

## 12 月 13 日：编译参数、预览语法与附加系统模块

Maven 和 Gradle 的 Fast Test、应用启动与 restart 共用编译参数分类。区分“选测通过”
和“使用了 JDT”，原生编译也仍使用 joLink 的测试执行器和应用更新流程。

| 参数 | 开发时的处理 |
|---|---|
| `-Werror`、Maven `failOnWarning=true` | JDT 快速编译不把告警当错误，Fast Test 列出跳过项，启动和 restart 提示。其他原因选用原生编译时，仍按原配置执行。 |
| `-Xdoclint` 及已识别的分组、访问级别和包选择 | JDT 快速编译不执行 javac DocLint。Fast Test 通过 `skipped_compiler_checks`、启动通过 warnings 提示；正式构建仍有可能因文档错误失败。显式 `-Xdoclint:none` 不提示。原生编译不报告跳过。 |
| `--enable-preview`、Maven `enablePreview` | 当前 ECJ 3.46 只给 Java 26 开预览。旧级别由对应 JDK 的原生编译器处理，不升级用户项目。运行预览字节码仍需要版本匹配的 JDK。 |
| `--add-modules` | 对非命名工程，识别目标 JDK 的系统模块，保留 JDT 的默认模块及依赖闭包，再合并指定模块。命名模块、补丁、聚合选项或无法确认的模块交给原生构建。 |

测试 JVM 使用主源码及测试配置，应用不引入测试选项。预览和附加模块参数会补入对应
JVM，保留已有参数。编译模型变更后首次启动和 Fast Test 各自刷新旧缓存。

34 个原生路由样本中的 6 个固定仓库复测：VanillaGradle（2/2）、micronaut-llama3（1/1）
以及 problem（1/1）、idiomatic-gradle（1/1）改走 JDT。ArchForge（3/3）仍有 Java 25 预览语法和 Groovy 测试源码，
maven-surefire（6/6）仍需要原生上游制品。各库在隔离副本中加临时 HTTP 入口，检查
启动、HotSwap 与强制重启后的响应，不代表完整业务服务或全量测试。ArchForge 的入口
曾因 Error Prone 告警触发 `-Werror`，只修正临时入口后通过，未放宽项目配置。

回归：[Maven / Gradle 参数与运行](../tests/e2e/test_compiler_options.py)、
[告警与真实编译错误](../tests/e2e/test_cohort_compiler_configuration.py)、
[Maven 多个编译执行项](../tests/e2e/test_maven_active_compiler_executions.py)。

**已修复：Error Prone 的原地改写模式。** 之前 `-XepPatchLocation:IN_PLACE` 被当作
未映射参数交给原生编译，插件实际删除了隔离工程中 App.java 的无效表达式。
现在 Maven 和 Gradle 的 Probe 共用参数识别代码，在选中的编译任务上发现该选项时
返回明确错误，要求先关闭原地改写。不自动编辑构建配置，也不在事后覆盖用户文件。
Maven 在上游打包前检查本轮所需模块；Gradle 还在 JavaCompile 执行时检查
项目动作和参数 Provider 追加的选项。普通 Error Prone 检查和真正的 APT 保持原有处理。

[真实 MCP 回归](../tests/e2e/test_skipped_compiler_checks.py)：Fast Test、启动和 restart
遇到改写配置时源码字节不变；运行中的服务仍能响应，关闭配置后可以恢复。
只在测试编译中启用时，不拦截独立应用启动或更新。该处理针对解析到的 Error Prone
编译参数，不是任意构建脚本、第三方插件和外部参数文件的写入沙箱。

## 12 月 13 日：Maven 测试后处理与 Plexus 描述符

**已修复的边界**：同一个测试源码文件中，把相同的 Javadoc 从一个类或字段移到另一个，
注释列表和 class 结构都可能不变。此前 JDT 已增量编译，但 Runner 仍读取旧的
`META-INF/plexus/components.xml`。现在把 Javadoc、紧随的声明及外层声明一起比较。
只对涉及 Plexus 的测试后处理更新缓存格式；升级后首次使用时重建描述符，
不要求清空 JDT 工作区。普通方法体修改不必重新启动 Maven。

回归见 [真实 MCP 元数据测试](../tests/e2e/test_maven_test_metadata.py)。
这是声明级的词法比较，不是完整的 Java / QDox 语义解析。

**待推进，暂不改变现有选路**：

| 缺口 | 当前行为 | 后续验收重点 |
|---|---|---|
| 未知后处理插件 | 尚未识别输入输出的目标或复杂 Ant 动作仍交给 Maven 原生编译 | 区分只读 class 的产物生成和原地字节码变换；验证真实产物与 Runner 可见性，不能直接跳过目标 |
| 归档与元数据混合 | 同一选中模块组既有归档又有索引或描述符时，整组仍走原生编译 | 保留 Maven 执行顺序，确认包内含最新元数据，删除组件时没有旧条目 |
| 多模块执行粒度 | 支持的后处理按所选模块组共同失效，一处变化可能重跑其他模块的目标 | 跟踪目标间依赖，只更新受影响的产物；验证未变模块的复用与失败后的重试 |

## 12 月 13 日：Gradle 首次编译选择与复用

接上轮的 18 个 Gradle 原生路由样本，固定提交不变。这里记的是 Fast Test
所选模块的编译路径，不是全项目通过率。选择规则见 [Gradle 模块说明](gradle-modules.zh-CN.md)。

- 首次 JDT 编过 6 项：spring-blog-api、java-ddd-example、gradle-multi-project-example、
  springboot-security-open-template、microjava-compiler、native-build-tools。
  后两项的生成仍由 Gradle 执行，原选测分别为 9/9、3/3。
- 首次 JDT 未编过、原生 Gradle 编过 4 项：sample-boot-jpa、charity_hub、gestalt、
  lion。没有更换 Lombok。gestalt 的应用主源码走 JDT，测试因泛型编译差异走原生，
  所选测试 35/35。两条路径独立保存选择；普通编辑编错不换编译器。
- 直接走原生 8 项：ArchForge、CycloneDX、pg-index-health、FreeFair gradle-plugins、
  idiomatic-gradle、micronaut-llama3、VanillaGradle、java-stacksrc。仍保留混编、
  未映射生成任务、变体及必要编译参数的原生语义。
- 18 项均编译完成，16 项所选测试通过，原有的 lion JUnit 版本冲突和
  springboot-security-open-template 缺 JDBC URL 未解决。通过的 16 项无改动复跑，
  15 项明确零编译；sample-boot-jpa 的 bootBuildInfo 仍触发准备，没重复试 JDT。
  8 项在独立副本中加临时本机 HTTP 入口，验证编译、启动、编辑后 restart、强制重启、
  MCP 重开后实际响应；不是原业务服务验收。

待查：最小 APT 对照中，处理器调用 Messager 报 ERROR 但不传源 Element 时，
在 Eclipse 的 .metadata/.log 看到了错误文本，Fast Test 却报告通过。传入源 Element
后可以正常得到编译错误。首次选择依赖实际编译诊断，不解决这类漏报；后续单独定位。

## 12 月 13 日：Gradle JavaCompile 动作与直接源码集依赖（上一轮）

34 项原生路由里有 11 项带额外编译动作，实际解包看到的是 Spring Boot 的元数据
配置（7 项）和 Error Prone 的进程配置（4 项）。不能把它们等同于任意字节码变换，
也不能直接删除动作判断。Probe modules23 只识别标准编译器之前、作用已知的配置动作；
项目另有未知动作时仍由 Gradle 完整执行。详见 [Gradle 编译路径](gradle-modules.zh-CN.md)。

- `java-ddd-example`、`gradle-multi-project-example` 的原选测已走 JDT。前者还原了
  直接依赖根项目 main、上游 test 的输出关系；后者实际执行配置处理器。
  隔离入口验证 HTTP 启动、HotSwap、强制重启，不代表业务服务及外部依赖通过。
- **仅去掉动作限制会引入回归**：`sample-boot-jpa` 在带 Lombok Builder 的 record 上
  出现构造器／方法错误；`charity_hub` 的 Lombok 1.18.30 调用了旧版 ECJ
  `Expression.print(int,StringBuffer)`；`gestalt` 的测试编译出现泛型参数不匹配。
  三者原生选测分别 1/1、3/3、35/35。此前带配置动作且使用 Lombok 或实际 javac 插件
  时直接选原生，这个判断偏宽：`spring-blog-api` 单独试过 JDT，4/4 通过。现已改为
  上文的首次选择，不再仅凭这一组合绕过 JDT。
- **Lombok 版本兼容继续暂缓**：除上述样本外，`lion` 用原版 Lombok 1.18.12
  单独试走 JDT 时，配置桥加载 `lombok.core.LombokConfiguration` 失败。这与下方
  原生编译后的 JUnit 执行失败是两件事。本轮不修改项目依赖，不新增版本黑名单。
- `lion` 原配置仍缺 JUnit EngineDiscoveryListener，独立统一 JUnit 版本后 1/1；
  `springboot-security-open-template` 原配置仍缺 JDBC URL。均非编译失败，不算选测通过。
  `sample-boot-jpa` 无改动复跑仍执行 bootBuildInfo；该次 compileJava、compileTestJava
  均为 UP-TO-DATE，不是 Java 全量重编。后续单独看准备阶段复用。

## 12 月 11 日：Javadoc 阻塞及同类附件误选路

固定版本：highdsa `ec97827d95fcd118535050a5e96efb6735d11499`、cicada
`b5a99af98ad85d0f9af715e997a46c7bfc1de9a9`。在 `5da6a9e` 复现报告中的 NPE；相关代码
与报告使用的 `b104e1e` 相同。问题发生在 Maven Probe 阶段，不是 JRE/JDT 编译失败。

根因与本轮处理：

- 参数表达式存在但求值为 `null` 时漏读默认值，导致 Javadoc、Source 附件被当作
  主产物处理，既可能失败，也可能让本可走 JDT 的项目转入原生。现使用共享求值函数，
  同时覆盖生成器输入、资源输出、编译选项和映射参数，不只修改 classifier 一处。
- Javadoc 2.9.1 的文档 classifier 是插件内部常量，补默认值还不够。旧版文档附件
  通过现有 m2e 执行映射处理，保留显式 execute 覆盖；不是修改用户 POM 或升级其插件。
- 直接执行必要 Mojo 时，项目的 `dependencyArtifacts` 未初始化。现复用 Maven 的
  直接依赖工厂与依赖图转换，填充直接／解析后两套依赖视图、文件和依赖路径；
  Reactor 产物重绑定也同步两者。不是设置空集合或只修 Javadoc 插件。

真实 MCP 原项目验证（不加诊断时的 classifier 属性／忽略映射）：

- highdsa：JDT 编译 101 个源码，原有 EncryptTest 5/5。
- cicada：JDT 编译 46 个源码，原有 ClassScannerTest 1/1。
- 所选模块是库，无安全的原生 main；另在隔离检出中临时加入仅监听 loopback 的 HTTP
  入口及断言，调用原库的加密／类扫描 API。两项目均完成 Fast Test → 启动 → 方法体编辑
  → Fast Test（应用仍是旧行为）→ HotSwap → 强制 restart → 重开无改动复用。
  临时入口和断言随后移除，原源码及 POM 保持原样；不将其算作完整业务系统启动。

最小回归覆盖 Javadoc 2.9.1/2.10.4/3.3.0、Source 2.2.1/3.3.1，main/test 附件、
显式 execute 覆盖、未知坐标的辅助附件、自定义生成器的默认输入与输入变化，以及
真实主包资源处理。必要的 Shade／插件依赖产物／资源打包也保留交叉回归。
Maven 3.3.9 与 3.9.11 均验证；Worker 仍用默认 Temurin JRE。

收尾结果：1,638 项普通回归通过；58 个不同的真实 MCP 用例通过，另有 1 个原有
ordered-overwrite XFAIL。打包后的默认值求值 Java 用例通过，覆盖未设置、表达式返回
null、显式值、空字符串、false、0、File 默认值及异常传播；Maven 3.3.9 下另外跑了
9 项组合验证（含该 Java 用例），均通过。wheel/sdist 构建及独立安装 wheel 后的真实
MCP 冒烟通过。测试平台为 macOS ARM64，不据此宣称 Windows/Linux 已复测。

边界：本轮不能推断原报告 34 项原生路由全部应转入 JDT，也没有加入逐 goal 调度或
完整服务依赖编排。已有“ordered-overwrite 相同内容仍重写资源时间戳”的 XFAIL 保留，
未将其算作本次修复。流程见[源码准备](maven-source-preparation.zh-CN.md)。

## 12 月 10 日：Maven 测试参数绑定、准备刷新与活 Worker 复用

在 joLink `b104e1e`、MyBatis 3.5.19 `ee0d4f4831ffdd311b0183c202f4ad6492a3f404`
上，以原始 POM 和独立原生／MCP 检出确认两项问题。均不是默认 Worker 改用 JRE 新增的回归：

- Surefire 的项目属性 `argLine` 没有进入 Probe 模型，实际 Runner 缺少项目声明的
  Byte Buddy agent 和堆参数。额外夹具还确认同类 `excludedGroups` 属性丢失，会运行
  本应排除的测试。修复从所选插件版本的 Mojo 参数表达式读取属性绑定，保留已有
  插件／execution 优先级及迟绑定；不按 Mockito、Byte Buddy 或仓库名称处理。
- whitespace 的 `src` 输入使 Java 修改触发准备快照变化，原实现先关闭 Worker，再
  重新 Probe。实际是恢复工作区后 INCREMENTAL 编译一个文件，并非每次 FULL。
  现改为先得到新模型，再按启动／Fast Test 共用的编译身份判断复用；模型没变时保留
  活 Worker、更新资源映射并编译增量，模型真的变了才重建。

应用 restart 的模型刷新在后台执行，准备／编译失败不更新旧应用；真正需要完整
重启时仍使用既有启动链路，并保持原 `reload_id` 在新 launch session 中可观察。
日志 `jdt.workspace.live_reused` 明确区分活进程复用与磁盘工作区恢复。

已完成的定向证据：

- Surefire 3.5.2／Failsafe 3.2.5，项目属性／插件配置／execution 覆盖的 6 组真实 MCP
  流程：agent 实际 premain、带空格路径、额外 classpath、JUnit tag 排除、重开缓存，
  并交叉验证应用启动、HotSwap 和强制 restart，测试 agent 不进入应用 JVM。
- 普通 Ant 生成步骤：源码编辑、真实生成输入变化、准备失败、编译失败／恢复，
  Fast Test 与启动／restart 两个 Worker 保持原 PID；测试不会提前修改运行中应用。
- properties-maven-plugin 改变真实编译选项：必须替换编译器并重启 JVM；用
  `timeout=0` 验证状态查询仍能跟踪并返回完整重启结果。
- MyBatis 原始 POM，4 项选测：初次、无改动、连续 3 次方法体编辑、编译错误及恢复，
  全程保持同一个默认 JRE Worker；每次修改只编译 1 个文件，并核对 class 中的新标记。
  Mac 的 Runner 约 1 秒，未复现原 Linux 报告的 10 秒动态 attach 等待，不外推该耗时。

仍有准备成本：whitespace 自带 m2e 映射明确要求增量执行，Java 变化时仍会重新 Probe，
而不是不执行插件。逐 goal 增量调度、Maven 保活不在本轮；不能把 `bootstrap_ms`
出现等同于 Worker 重启。相关流程见[源码准备](maven-source-preparation.zh-CN.md)。

本机收尾：1,638 项普通回归通过；46 个不同的真实 MCP 用例通过（其中两项 ANTLR
首次因 JDK 11 变量未设置而跳过，设置后补跑通过）。包含 Maven／Gradle、上下游模块、
生成器、运行配置、启动／HotSwap／restart、无改动及重开。wheel/sdist 构建和独立
安装 wheel 的真实 MCP 冒烟通过。验证平台为 macOS ARM64，不替代 Linux/Windows 实测。

## 12 月 9 日：JRE Worker 下处理器自行调用 javac（先记录）

同版本 JDK/JRE 的合成 APT 对照已确认：处理器若主动使用系统 JavaCompiler，完整
JDK 可执行，JRE 缺实现而失败。这不是已确认的常见开源项目阻塞；本轮常用处理器
场景通过，没有据此认定所有 APT 需要完整 JDK。

用户决定暂不实现特判。将来可在真实处理器错误证据充分时给出“需要完整 Worker JDK”
提示，保留原异常并指向现有完整 JDK 覆盖入口；普通 NPE、源码错误或构建工具报错
不得一概归因。处理器吞错/自行降级无法靠外层错误分类完全识别。无需现在添加全量
扫描、白名单或自动回退，也不把合成反例当作 JRE 试用的硬门槛。
识别边界、正反例及回归要求见 [JRE 对照报告第 5 节](jdt-worker-jre-evaluation.zh-CN.md#5-已实测的-jre-差异系统-javac)。

## 12 月 8 日续跑（`f7e1196`）：四项等待取得明确结果

本轮保持上一轮的项目固定提交，不修改 joLink 产品代码；继续处理之前未完成的
freefair、java-ddd-example、native-build-tools、lion。使用独立原生／MCP 检出，
共享下载缓存但不把原生 class/JAR 复制到 MCP 副本。受版本控制的项目文件未改动。

先确认传输差异：同一个 Jakarta Transaction 2.0.1 POM，Central 直连在本机超时或
异常 404，而 Google Central 镜像与阿里云 Central 镜像均返回 13,635 字节，SHA-1
均为 `5ea0f7ca81255825d28b937eb08d718087a0daa9`。随后仅在隔离 Gradle 用户目录
使用本机下载转发与公开镜像，保持坐标／版本不变；不修改用户全局仓库配置。
这是测试环境准备，不是新增产品自动换源功能。

| 原项目固定提交 | 本机原生对照 | 真实 MCP 结果 |
|---|---|---|
| freefair/gradle-plugins `bbefeb55` | CpioPluginTest 1/1 | 首次／无改动／重开均 1/1 |
| java-ddd-example `3a58e329` | 主 classes 通过；CreateCourseCommandHandlerShould 1/1 | 首次／无改动／重开均 1/1；另见下方启动验证 |
| native-build-tools `d332c36b`，common/utils 独立构建 | ClassPathEntryAnalyzerTest 3/3 | 首次／无改动／重开均 3/3；Runner JDK 17、21 都通过 |
| lion `3e19958b` | 编译通过；原样测试在框架初始化失败 | 编译通过；同样缺少 EngineDiscoveryListener，未计为测试通过 |

前三个项目均使用产品已支持的 **`gradle_native` 编译后端**，不能将这些结果记为
JDT 编译通过。无改动和重开后的 `compiled_source_count=0`；重开的本地模型恢复仍可能
显示十几毫秒的 `bootstrap_ms`，不等于重新执行全量构建。这里只验证复用，不把并行
环境下的总耗时当性能基准，也不将所选测试结果扩成整个仓库全量测试通过。

**DDD 启动已不再卡在构建准备：**先用非法应用名确认 JVM 执行到原 Starter.main，
该次预期失败不计为成功。随后用原有 `backoffice_frontend server` 入口、独立端口、
loopback 地址及 `--spring.main.lazy-initialization=true` 做健康检查：真实 MCP 返回
ready，`GET /health-check` 为 HTTP 200、`application=backoffice_frontend,status=ok`；
强制 restart 换 PID 后同接口仍为 200。数据库／RabbitMQ／Elasticsearch 地址限制为
本机未使用端口，未触碰外部服务；这不代表默认 eager 启动或数据库业务链路通过。

**lion 已定位为原项目的 JUnit 版本冲突：**`dependencyInsight` 显示 Launcher 1.6.2、
Jupiter Engine 5.6.2，但 Platform Engine／Commons 被依赖管理规则选成 1.5.2，
Jupiter API 为 5.5.2。原生和 joLink 都缺 `org.junit.platform.engine.EngineDiscoveryListener`。
原生 `ignoreFailures=true` 使命令仍显示 BUILD SUCCESSFUL；XML 是测试执行器失败，
不是 AlgTests 通过，也不是业务断言失败。joLink 正确返回 TEST_RUNNER_FAILED。
额外对照只通过 `-Pjunit-jupiter.version=5.6.2`（MCP 使用对应的
`ORG_GRADLE_PROJECT_junit-jupiter.version` 环境属性）统一组件版本，两边均 1/1，
MCP 无改动复跑也 1/1。该测试原本只打印算法结果，没有业务断言；不放大其证明力度。
此对照不计入原样通过，产品不自动升级依赖，也没有新增旧 Lombok 的 JDT 兼容。

证据保存在本机 `jolink-timeouts-2026-12-08-followup`：原生日志／XML、JUnit 依赖解析、
MCP 原始请求返回、重开结果，以及 DDD 启动／restart 的 HTTP 响应。
本轮没有新增已确认的 joLink 产品缺陷；上述四项不再仅以“准备超时、原因未知”跟进。

## 12 月 8 日第五批后续：Gradle 准备阶段与构建入口

从原报告的超时项继续实际排查，当前确认并修复三处公共路径问题：

- **跨项目任务查询缺少所属 Project 的模型锁**：ArchForge 固定提交 `f9b21a0d`
  在 Probe 递归追踪 JavaCompile 输入生产者时，查询上游任务的依赖，抛出
  `Current thread does not hold the state lock for project`。现在通过已有
  `CompositeProjects.read` 在所属 Project 内读取依赖／输入／输出，并将集合和文件树
  patterns 物化后再递归；保留空文件树和过滤，不改成遍历全工作区。
- **启动额外枚举无关任务输出**：旧 `runtimeExecution` 字段为过时的单模块模型扫描
  所有 task.outputs，当前产品的 modules 路径不消费它。删除该额外扫描，沿用已有
  SourceSet／依赖／生产任务模型。最小例中的无关输出 Provider 主动抛错，原生测试
  与 Fast Test 可通过、修复前应用启动失败；修复后两条链路均通过。
- **混淆 Wrapper 目录与 settings 目录**：独立 included build 可以有自己的 settings，
  同时借用父目录 Wrapper。原入口却跳到父构建。现在共享入口先区分构建根和 Wrapper，
  测试／启动／原生编译均使用正确 cwd，记录真正的 Wrapper 配置输入。
  子目录新建 settings 也会使旧模型失效。不是按 native-build-tools 的目录名做特例。

ArchForge 原提交、原依赖、Gradle 9.5.1／JDK 25：原生 URLUtilsTest 3/3，真实 MCP
首次与无改动复跑均 3/3，暖跑无编译／bootstrap。该仓为多模块服务，未在本机配置其
外部中间件；启动和 restart 的行为验收使用同机制 HTTP 工程，不能算原服务完整启动。
原报告只有等待结果，没有当时线程栈；不声称历史超时已被逐项证明就是此锁问题。

新增 `test_gradle_task_queries.py` 同时覆盖跨项目解析、无关惰性输出、父 Wrapper 与
独立 settings，以及该入口下的原生编译动作；每例保留原生对照、冷暖 Fast Test、HTTP
启动、源码修改、测试与活跃应用隔离、默认／强制 restart、MCP 重开复用。
Gradle Probe 更新为 modules22，不增加新工具参数，也不增加每轮全量校验。

验证结果：可移植测试 **1,610 项通过**；Gradle 9.5.1 的新增 4 组及既有
composite／编译动作／额外输出的 15 组真实 MCP 回归通过。Gradle 6.0.1 源码运行的
三组通过，最终 wheel 独立安装后四组全部通过（包含原生编译入口）；旧版首轮夹具
因 JavaVersion 使用 String 而在原生 Gradle 中失败，改为枚举后重跑，未计为产品失败。
最终 wheel／sdist 的真实 MCP 启动、HotSwap、restart、Fast Test 安装 smoke 均通过，
compileall 与 diff --check 通过。原项目检出未留下受版本控制源码修改。

以下是本轮修复时的历史阻塞，已由上方 `f7e1196` 续跑取得后续结果：freefair 冷准备下载大量构建插件依赖，真实 MCP 达到
900 秒预算；本机原生同选测也在构建插件依赖解析失败，尚未取得这一轮选测通过。
java-ddd-example 的本机原生 classes 与 MCP 同样受依赖解析影响；lion 在设置插件
`io.spring.dependency-management:1.0.9.RELEASE` 解析失败。native-build-tools 使用修正
的独立 utils 入口后，继续在 Kotlin 构建插件下载超时。没有把这些记成 JDT 编译失败，
也没有把未完成对照记成已支持。使用的临时本机下载转发只转换传输，不换坐标／版本；
线程栈、原始 MCP 返回、失败日志均保留在本机 `jolink-timeouts-2026-12-08`。
后续下载复跑仍有相同坐标的传输错误；DDD 的额外原生命令重试主动中止，未记为通过。

## 第五批后续：Maven 测试插件依赖与前置产物

本轮针对 Cosium 和 Maven Surefire 的实际阻塞，不按仓库名选择后端：

- 测试插件依赖通过 Maven 解析完整闭包，Reactor 中需要的生产模块纳入执行顺序。
  普通插件库不直接加入应用／测试 classpath；JUnit Engine 的运行依赖继续保留。
  按实际 SPI 声明识别官方标准 Surefire Provider（包含重定位后的 shadefire），
  使用对应测试框架；未知自定义 Provider 仍不能声明已经支持。
- 有测试插件依赖时，冷 Probe 先导出执行配置，由已有的 `execution_groups` 选择器
  决定实际 Surefire／Failsafe 环境，再准备其依赖。未选中的 Failsafe 生产模块不会
  阻断 Surefire；切换环境会刷新模型。无此依赖的普通项目仍只查一次，持久化复用
  不增加 Maven 调用，两次冷查询共用一个超时预算。
- 需要后置生产步骤的上游主产物不再用 classes 目录替代。复用 Maven 的执行计划，
  在依赖顺序上执行编译及 process-classes／prepare-package／package 阶段的生产步骤，
  取实际 `MavenProject.artifact.file` 供消费者使用。Goal 声明的 fork 交给 Maven 自己执行，
  不在 Python 重写生命周期。没有把所有项目统一改成全量 package/install/test。
- JAR 产物复用已有 NativeCompileSession 的私有输出存储与增量输入扫描，应用与测试
  保持隔离。生产步骤的显式文件输入会被跟踪；生成文件复用现有内容比较，因此 Shade
  重写相同 dependency-reduced-pom.xml 不会让下一轮无变化测试重复准备。
- `useSystemClassLoader=false` 不再直接拒绝。原生 Surefire 3.2.5 forked 对照实际使用
  系统类加载器，joLink 保留现有独立 Runner；没有根据参数名字额外创建 URLClassLoader。
  Maven 内执行测试、未知自定义 Provider、任意插件的隐藏 I/O 不属于本轮支持声明。

新增 `test_maven_reactor_artifacts.py` 保留原生 Maven 对照，并通过真实 MCP 检查：
Shade 重定位的类必须来自 JAR、普通插件库不可泄漏、未选中／选中 Failsafe 的生产依赖、
额外打包输入的修改和删除、编译／生产失败恢复、Fast Test 不更新活跃应用、默认与强制
restart 的实际 HTTP 响应、无变化与重开复用。应用与测试共用产物模型和编译实现。

原报告固定提交下，Cosium 所选测试 4/4、Maven Surefire 所选测试 6/6，均已取得原生
Maven 和 joLink 结果；没有把所选测试通过扩成两个仓库全量测试通过。两者是插件／库，
应用启动与 restart 的行为验证使用上述同机制 HTTP 工程，不冒称原仓库启动了服务。

Maven Probe 为 fasttest69，Test／启动缓存版本为 v25／v20；旧模型重新导出一次，
不删除持久编译工作区。原项目均保持原提交和依赖版本，下载握手失败通过隔离的
公开 Central 转发处理；原生对照用独立检出，不复制其 class/JAR 到 joLink 测试副本。
两仓无变化复跑均零编译、无 bootstrap，本机所选测试总耗时约 0.5 秒，仅作本机观察。

本轮普通回归 1,605 项通过。既有 MCP 回归初轮发现一个显式 Engine 优先级问题，
修复后包含新产物用例、JUnit 配置的 17 组真实 MCP 验收全部通过；此前的多模块、
准备复用场景也保留了结果。未把未执行的测试算为通过。
最终 wheel 独立安装后重新执行 3 组产物／插件作用域／失败恢复的完整 MCP 流程通过；
wheel、sdist 安装后的启动／HotSwap／restart／Fast Test smoke 均通过，compileall 和
diff --check 通过。原项目和原生对照检出未留下受版本控制文件修改。
自定义附属 classifier、私有源码替换与产物生产的组合、插件隐藏／远端输入等未完整覆盖，
不从当前三个同机制工程推广为所有 Maven 生命周期组合都已支持。

## 12 月 6 日第二批：旧 Gradle API 与 Lombok 版本诊断

上一批已提交为 `e072bf0`；这一批不改测试框架、不升级项目依赖、不新增旧 Lombok 兼容回退。
Gradle Probe 为 modules20；Test／启动模型分别升为 v23／v19，让之前漏记录 buildSrc
输入的模型重新导出一次。不删除持久编译工作区，编译配置没变时仍复用已有产物。

- **Gradle 5.2.1 Probe 加载**：文件集合访问按实际可用接口选择新 `visitStructure` 或旧
  `visitLeafCollections`。保留目录根、includes/excludes、空文件树和归档输入，不改成
  只看已有文件，也不扫描整个工作区。源码生产者、资源／附加输出、编译器／测试 JVM
  参数 Provider 共用同一读取层。编译任务类型使用新旧版本均有的 unpack(Class)，
  Provider 属性读取适配旧 PropertySpecFactory/PropertyVisitor；不只是移除错误检查。
- **旧 buildSrc 缓存缺口**：实测 6.0.1 不把 `-I` 传给 buildSrc，因此原来的子构建
  observer 未运行。现在用 Gradle 的 build-tree 任务事件及 ProjectStateRegistry 找到
  配置阶段真正执行的源码生产工程，在消费前记录其真实 SourceSet 输入；UP-TO-DATE
  的构建同样记录。通过构建身份／工程路径匹配，不按 buildSrc 目录名猜源码位置。
  业务编译阶段不新增这类配置扫描；5.2.1／6.0.1 的 buildSrc 改源码根及恢复已通过。
- **Lombok 按用户决定暂不增加版本兼容**：JDT 配置桥实际发生 Lombok 类／反射 API
  加载失败时明确返回 `LOMBOK_JDT_INCOMPATIBLE`，附 `lombok_artifacts`（实际 JAR 路径、
  内部版本和版本来源），保留原异常。读取 Manifest 的 `Lombok-Version`，缺失时读该
  JAR 内的 Maven pom.properties；都没有则返回未知，不根据文件名或声明的 POM 猜。
  普通配置读取失败保留原错误类型，成功／无变化复用不新增版本文件 I/O。
  没有设置推测的版本黑名单，也不改变此前已经验证的原生编译通道。

Keyist 原固定提交、原 Lombok 1.18.12：真实 Fast Test 已得到明确版本及加载失败原因，
没有将拒绝记为支持。Maven／Gradle 夹具交叉验证 Fast Test、launch、restart 的拒绝，
以及切换回已支持版本后的恢复；项目版本由测试显式修改，产品不会自行替换。

BlindWatermark 原固定提交、Gradle 5.2.1／JDK 11：Fast Test 已编译 11 个源码并执行
4 个测试；应用启动也越过 Probe／JDT，实际执行到 main。两者在本机 ARM Mac 上均因
`jniopenblas_nolapack` 缺失失败，原生 Gradle 同选测 0/4、同 main 帮助入口同样失败。
因此结论是 **Probe／编译阻塞已修，原项目 JNI 运行未通过**，不是整个项目通过。
下载使用隔离配置将同坐标公开依赖转到 Central；没有修改业务源码／依赖版本。

额外记录：Gradle 5.2.1 原生 `compileTestJava` 对仅修改 CompilerArgumentProvider 的
声明文件出现 `UP-TO-DATE`，`-Werror` 未重新执行；新鲜原生副本也复现。joLink 使用
原生编译时仍可能继承该缓存行为，本轮未为旧 Gradle 增加强制重编策略。输入能够读取
不等于旧 Gradle 自身会正确失效，后续单独处理；不把该原生失败用例计为通过。

验证入口：`test_gradle_build_logic.py`、`test_gradle_compile_actions.py`、
`test_gradle_modules.py`、`test_selected_test_model.py`、新增
`test_lombok_version_diagnostics.py`，以及 JAR 元数据／错误分类／缓存迁移单元测试。
本机普通回归 1,600 项通过，现代 Gradle 的 18 组 MCP 流程通过；5.2.1 已覆盖多模块、
buildSrc／外部脚本变化、文件树输入／编译 actions、3 种测试任务选择，6.0.1 的 buildSrc
变化／恢复／重开通过。最终 wheel 安装后再跑旧 Gradle 多模块与 Maven／Gradle Lombok
诊断共 3 组通过；wheel／sdist 独立安装后的真实启动／HotSwap／restart／Fast Test
smoke 均通过，compileall 与 diff --check 通过。
原项目 JNI 失败和原生 5.2.1 Provider 缓存失败不计为通过。

## 12 月 6 日第五批：先统一显式选测模型

原报告为 `joLink-cohort-5-20-projects-2026-12-04.md`，固定源码提交 `a0aa00a4`。
本轮先处理同一层的三个问题，不把整份报告标记为已解决：

- **Maven 默认跳过测试但 Runner 仍选类**：Fast Test 在模型构建前显式关闭
  `maven.test.skip/skipTests`；实际需要的标准 testCompile/testResources Mojo 复用
  `RequestedTests`，包括原生编译会话。原 POM 不变，应用 main 编译不受影响。
- **Gradle 默认 test 被禁用／非默认测试源码集**：Probe 通过 Test 输出与 SourceSet
  关联实际任务，使用其框架、classpath、编译作用域和 JavaLauncher。默认可用时直接选，
  否则唯一匹配自动选择；歧义返回候选，新增可选 `test_task` 供调用者明确指定。
  运行模型及持久缓存区分任务，普通默认项目不因此提前初始化所有额外 Test 任务。
- **Gradle JVM 参数 Provider 漏读**：执行实际 Provider 的 `asArguments()`，保留配置
  的模块开放及其他参数。编译器和 JVM Provider 的声明输入统一通过 Gradle PropertyWalker
  读取，文件变化进入现有准备失效机制；不为 ProjectBuilder 添加包名／插件特例。

新增 `tests/e2e/test_selected_test_model.py`：覆盖 Maven 属性／硬编码 skip、JDT／原生
编译、Gradle 任务矩阵／独立源码集／唯一任务、Provider 文件变化、冷暖／重开复用，
以及同一输入下 Fast Test 与应用 HTTP 启动／restart 隔离。没有更换 JDT 或 Test Runner。
Maven Probe 为 fasttest63、Gradle Probe 为 modules19；Test 模型 v22 首次重新准备。

原项目 perfect-ssm 与 ssm-demo：不改 POM、不由调用者传开启测试开关，MCP 首次与
无改动复跑均 4/4；对应原生 Maven 显式开启后也是 4/4。gradle-download-task 的
TempAndMoveTest 在不额外传模块开放参数时恢复 2/2；原生同选测也 2/2（排除额外
functionalTest 矩阵）。下载握手失败使用临时本机 HTTPS 转发，同坐标、同版本，
不是产品修复或测试断言变化。

CycloneDX 原固定提交：未指定任务返回 5 个实际候选；指定 `testJava25` 后，
SchemaVersionMapperTest 首次／无改动均 10/10，第二次零编译；原生同任务同选测
10/10。没有修改源码或依赖版本。原生命令还执行了该任务要求的 SBOM／本地发布／
legacy fixture 准备，不能从这一不读取它们的测试类推导所有其他 TestKit 测试都已通过。

本机验证：可移植测试 1,592 项通过；新增 6 组与既有生成／编译回归合计 22 组真实
MCP 通过，另有 8.14 buildSrc 交叉回归通过。最终 wheel 独立安装后再跑 3 组 Gradle
任务选择／源码集／Provider 输入／缓存测试通过；wheel 与 sdist 的真实 MCP 安装后
启动／HotSwap／restart／Fast Test smoke 均通过。compileall、diff --check 通过。
Gradle 6.0.1 的一项已确认旧缺口单列如下，不计为通过；不是“所有兼容性项已修复”。

### 此批仍需继续处理／确认

- Keyist / Lombok 1.18.12：实际 OSGi 加载不兼容；按用户决定不新增兼容，第二批补充
  实际 JAR 版本及明确拒绝，见上文。
- Cosium：同 Reactor 的测试插件依赖已在后续批次接通，所选测试 4/4，见上文。
- Surefire：前置 Shade 产物及继续暴露的标准 shadefire Provider 配置已接通，
  所选测试 6/6，见上文。
- BlindWatermark：Gradle 5.2.1 Probe 内部 API 已在第二批适配；OpenCV JNI 问题保留，
  两者不能混为同一个故障。
- 补测确认 **Gradle 6.0.1 的 buildSrc 变化感知**仍有缺口：普通 Java 编辑可触发
  增量，但修改 convention plugin 使源码根从 business-java 改为 alternate-java 时，
  模型仍使用旧根。修改前 `1969186` 同条件复现，8.14 同例通过；普通 6.0.1
  多模块启动／restart／选测／重开通过。与 5.2.1 的加载 ABI 问题一起推进，但不混作
  同一根因。测试夹具先将 JavaPluginExtension 的 String 参数改为所有版本均接受的
  JavaVersion，已用原生 Gradle 确认前一个编译失败来自夹具，而非 joLink。
  第二批已修复此变化感知缺口，见上文。
- CycloneDX 所选 Test 任务的额外 fixture／发布产物依赖，仍需按实际运行继续核对；
  本轮任务选择不等于完整执行它的全部 actions 和前置任务。
- ArchForge 跨项目锁错误已修复，所选测试 3/3；freefair、java-ddd-example、
  native-build-tools 的所选测试已通过冷暖／重开验证，DDD 另完成隔离配置下的 HTTP
  启动／restart。lion 原样因 JUnit 版本冲突失败，原生同样失败，统一版本的对照通过；
  具体范围见 12 月 8 日续跑记录，不再将这四项笼统归为未知超时。
- git-commit-id 两边同样发生 Byte Buddy 附加失败，目前未证实 joLink 特有问题。

## 12 月 5 日：准备阶段复用与 restart 参数

已用原固定 SHA 的 Jar Plugin、Archetype、MicroJava 在真实 MCP 中复现并定位：
前两个项目每轮分别更新 4/8 个 Maven 编译器清单的 mtime，内容和 class 均未改变；
MicroJava 的 parser 额外生成资源目录中的 `parser_astbuild.cup`，使编译前记录的准备快照过时。
日志分别为 `Nothing to compile` 和 `UP-TO-DATE`，不能把这些调用计成重复全量编译。

本轮按共同机制处理：

- Maven 不再把实际 buildDirectory 根目录递归展开为准备输入；保留已存在目录的存在性，
  以及单独列出的具体文件和子目录。不是按 `target`、`.lst` 或插件名称加黑名单。
  真实的构建目录内输入、命名生成文件及其删除仍触发准备。
- 同一文件同时是命名生成产物和资源树成员时，保留已有内容比较方式，不再被资源遍历
  覆盖成普通 mtime 比较。原生编译会话也复用这套比较，避免另一个消费方重写相同内容
  后，Probe 命中但编译器又被无谓唤起。
- Gradle 根据实际源码生产任务的依赖关系，先准备生产者，再处理资源和导出模型；若
  生成器本来依赖 processResources，则保持该原生顺序，避免添加反向循环依赖。
  同步保存这些任务的输入选集和输出，普通消费者 Java 源码不因此变成 Probe 配置输入。
- 干净目录直接启动时，原生构建的生成动作不再被旧的“Probe 前后源码／资源必须相同”
  检查误拒绝；构建配置变化仍由共享 ProbeConfiguration 检查，原生编译在准备之后执行。
  准备输入、目录、命名输出和资源选集也统一组装，补齐启动路径漏传的 Gradle 资源选集。
- 原生 Gradle 编译与 Probe 共用任务初始化环境，避免用户 doFirst/doLast action 的指纹
  在两种调用间变化。原生模式不采集配置、不导出 Build World，只运行请求的编译任务。
- restart 在选择复用或重新准备路径之前统一合并 java_home、app_args、vm_args、就绪及
  显式调试端口参数。未传入时保留，空数组明确清空；后续配置刷新仍保留已经接受的参数。
  已结束 CLI 和持续运行 HTTP 应用都覆盖，未向 jdwp_adapter 增加编排逻辑。

Maven Probe 更新至 fasttest62，Gradle Probe 更新至 modules18。旧 Probe 模型会重新准备一次，
不删除现有编译产物；不能把升级时的模型迁移误算成稳定版本的无改动复用。
新增测试入口：`tests/e2e/test_preparation_reuse.py`，覆盖标准／自定义构建目录、真实输入变化、
生成器失败／恢复、产物删除、应用与测试隔离、跨 included build 生成器、参数替换与清空、
MCP 重开；并补充输入比较、缓存迁移和 restart 分支的单元测试。

本机验证：可移植测试 1,589 项通过；新增 7 组真实 MCP 流程通过，既有资源／生成／
编译重启回归 12 项、Gradle 6.0.1 两项、Gradle 9.4 composite 四项、配置竞争四项通过。
wheel/sdist 隔离安装 smoke 通过，最终 wheel 再执行四组完整流程。
原项目 Jar Plugin 2/2、Archetype 1/1、MicroJava 9/9；连续无改动和重开 MCP 均为零编译，
本机无改动选测总耗时约 0.4～0.8 秒（不是跨项目性能基准）。重开时的少量 bootstrap_ms
是恢复会话对象，不是再次启动构建工具。MicroJava 干净目录首次直接启动及两次 restart
分别按新 app_args 写出不同目标文件，三份均为 1,178 字节且 SHA 相同。

## 12 月 4 日第三／四批：编译配置、JUnit 引擎和源码生产者

按根因处理两批报告，没有按仓库名分支，也没有把未知编译参数简单丢弃。

- Maven Probe 从实际 compiler Mojo 的属性绑定求值，不再看到
  `maven.compiler.proc` 就报告 `PROC_PROPERTY_UNRESOLVED`。保留已选 execution 的显式配置；
  旧插件未声明的属性不由 joLink 猜成已生效。`none/full` 的参数形式也进入同一处理流程。
- 共享编译策略区分诊断／调度偏好和编译语义：`verbose`、`-verbose`、`-Xdiags:*`、
  `showCompilationChanges`、`staleMillis`、debug/lint 等不再阻断 JDT 的开发态编译。
  当时 `-Werror`、`failOnWarning=true` 使用原生编译；现已改为上方 12 月 13 日的开发策略。
  `compilerId`、compilerVersion/executable/toolchain、`implicit`、`proc=only`、
  preview 等设置按相同策略分流；并非宣称所有任意插件、平台组合均已实测。
- JUnit API-only 的项目按实际 API 版本解析 Jupiter Engine；混用 JUnit4 时补充对应 Vintage。
  项目／插件已经声明的引擎仍保留其版本，传递依赖遵循项目已有选择，Launcher 使用对应
  Platform 版本。这些依赖只进入所选测试执行的运行时，不污染应用 classpath。
- Maven/Gradle 共用 Wrapper 启动方式：POSIX 脚本没有执行位时通过 `/bin/sh` 运行，
  不替用户 chmod。关闭 Gradle configuration cache 使用新旧版本均可解析的系统属性，
  不再把新版 CLI flag 传给 6.0.1。Java task 的输出、APT 输出、toolchain/modularity、
  项目状态锁按对应版本 API 读取；不存在的旧版能力不伪造为新版配置。
- 标准 JavaCompile 的 actions 没变化，不代表没有生成步骤。按 Gradle 实际任务依赖和
  输入／输出关系识别源码生产者（包括中间聚合任务），复用原生 Gradle 任务图和持久会话。
  跟踪生产者的原始文件／目录输入，不按 lexer/parser、文件后缀或项目名字写特例。
  生成源码在构建后记录状态，之后仍观察这些目录，避免多编一次或漏掉混放的普通源码。
- 红绿测试又确认了共享 native 会话的恢复缺口：新增坏文件编译失败后删除它，输入可能
  恢复到上次成功快照，但工作输出仍需恢复。现在额外保留本次失败输入，能够识别该回退，
  不把旧诊断永久卡在 Fast Test；测试和运行产物仍隔离。

验证入口：`test_cohort_compiler_configuration.py` 覆盖冷、暖、修改、失败／恢复、HTTP
启动／restart、测试不更新活跃应用、关闭／重开；另保留 native 输入与编译策略单元测试。
旧 execution 选择、debug 信息、JUnit 配置、Gradle 自定义编译 actions、跨 included build
继续交叉回归。Maven Probe 为 fasttest61，Gradle Probe 为 modules17。

原固定 SHA 的 Problem 1/1、Flatten 1/1、Assembly 1/1、Archetype 1/1、Jar Plugin 2/2、
CSRFGuard 4/4、MCS 1/1、MicroJava 9/9、Micronaut 1/1 已经通过真实 MCP；
MCS 的版本入口和 MicroJava CLI 退出 0，后者生成
1,178 字节样例产物，没有执行该字节码。MicroJava 第二次无改动复用为零编译。
没有入口的库／Maven 插件不硬造原项目入口；同配置的独立 HTTP 夹具验证启动和 restart。
Gradle 6.0.1/JDK11 验证直接与间接生成任务两条完整 MCP 路径；9.4/JDK17 回归 composite。
Micronaut 保持原 Wrapper 无执行位，测试暖跑零编译；launch／restart 使用不同 PID，
本地 HTTP 均返回该项目根路径的 404。没有调用模型生成接口，不将 404 描述为业务健康验证。

定向 39 个 MCP 用例最终均通过；初轮缺少 Vintage 的离线缓存，补齐同版本依赖后单独
重跑通过。生成状态收口后，又运行 15 个编译配置／自定义 action 交叉用例，全部通过。
另有 Gradle 6.0.1 两项、9.4 composite 一项，可移植测试 1,572 项通过。
wheel／sdist 隔离安装 smoke 通过；wheel 还执行了 5 组上述完整 MCP 场景。

本机网络准备与产品问题分开：冷缓存的 Surefire/Vintage、Gradle 插件 TLS/缓存问题
先修复测试环境，再重跑；依赖坐标、版本和业务源码不改。私有临时下载转发只在测试环境
使用，没有进入 joLink。历史失败日志保留，不把依赖未下载当作产品通过。

当时的后续观察（12 月 5 日已修复并验证，见上方）：Archetype、Jar Plugin 的所选测试连续及重开均通过，但无源码修改时仍再次
准备 Probe／原生编译；日志显示工作区 `reusable=True`，不能把它说成 JDT 丢失状态。
已记录为准备阶段／配置失效范围的性能跟进，尚未确定根因，不为消掉耗时跳过生成步骤。
image-comparison 的原生历史仓库依赖问题仍沿用报告中的环境阻塞记录；本轮用真实
Gradle 6.0.1 验证了已修的协议／接口，不把它等同于整个原项目已通过。

## 12 月 3 日同批回归：旧编译插件刷新与 Fast Test 目标 JDK

uReplicator 的原生编译成功，joLink 则在原生回放中给 Compiler Plugin 2.5.1 注入了
它不支持的 useIncrementalCompilation。已用原版 Probe 复现同一参数错误。
刷新现在读取实际 Mojo 参数表：支持该能力的插件沿用输入清单刷新；旧插件使用自己的
source/class 时间戳判定，因此只在已发现的配置、处理器等刷新场景过期对应编译输出的
class 时间戳。没有修改源码内容或 mtime，没有升级项目插件，也没有每轮执行 clean。
旧插件及现代插件的配置变更都验证了真正生成新 class，而不只是消除参数报错。
源码删除且缺少可靠产物记录时的既有 clean 要求未在本轮改变，保留原有回归。

UUID 暴露的是两套发现逻辑：Fast Test 的私有扫描只看 build JDK、IDEA 表和 JAVA_HOME，
遗漏了公共选择函数已有的 ~/.jdks／系统目录。现已删除这段重复扫描，共用
select_target_system_home；保留调用者的已知候选顺序以及 Fast Test 的缺失平台错误码。
在 JAVA_HOME、构建及运行 JDK 均保持 21 时，独立 HOME 下的 JDK8 目标平台可被找到；
Java8 目标误用 List.of 仍编译失败，不会因宿主 JDK21 而混入较新平台 API。

uReplicator 越过编译后又实际暴露 TestNG 6.5.1 的 XmlTest.setPreserveOrder(String)
与新版本 Boolean 签名差异。Runner 按实际 API 绑定，保留执行顺序，不替换业务依赖。
新增 6.5.1／7.5 的真实原生对照与 MCP 排序、红绿、HTTP 更新及重开测试。

验证：Compiler Plugin 2.3.2、2.5.1、3.1、3.11.0；新增定向 MCP 9 项通过，
既有原生源码删除、Reactor Processor、私有源码回归 7 项通过。
可移植测试 1,555 项通过；最终 wheel/sdist 隔离安装验证通过，Maven Probe 为 fasttest59。
原固定 SHA 的 uReplicator 原生所选测试 1/1，UUID 原生 4/4；安装后的 wheel 在
独立源码检出与全新 joLink 缓存中分别冷、暖、重开通过 1/1 和 4/4。
ControllerStarter 和 Jug 的 launch/restart 均实际运行并正常退出 0，
验证的是帮助入口和编译链路，不代表 Kafka／ZooKeeper 服务已就绪。
使用临时 Restlet HTTPS settings 和已下载的相同坐标依赖；没有修改原项目 POM 或源码。

## Gradle 跨 included build 产物已接通

此前 `GRADLE_INCLUDED_BUILD_UNSUPPORTED` 的 Java 业务依赖路径现已接通，
不是仅删除拒绝：按 Gradle 完整构建／项目身份查生产者，保留跨构建任务引用，
由原生 Gradle 负责所需产物，继续复用现有测试／运行隔离和无改动缓存。
纯聚合根的入口也能查到参与构建内的 main/test，不再只搜索本构建的 subprojects。

扩大用例时发现并处理了两个关联问题：

1. 首次没有产物时，运行模块路径漏掉外部构建的命名模块。现在依托已配置的
   JavaCompile / Jar 元数据补齐意图，保留自动模块的 JAR 身份，不把普通 JAR 全部推入 module-path。
2. 把所有 included build 源码都算构建配置，会让 test-only 业务源码修改触发应用多余 Probe。
   现在按实际准备过程消费的源码跟踪构建逻辑；普通源码仍由选中编译会话负责。
   用真实导出事件计数验证没有额外 Probe，并保留插件源码新增、变化、失败恢复验证。

回归包含同名模块、嵌套／重命名构建、聚合根、外部 APT 和 helper、test fixtures、
test-only 隔离、资源及其目录配置变化、未加载类仍读旧应用产物、HTTP restart、错误恢复和重开。
详细流程与当前边界见 [Gradle 多模块文档](gradle-modules.zh-CN.md)。
这些是实际执行的构建和 MCP 场景，不代表对所有 Gradle 版本、平台和插件组合的承诺。

modules16 验证：Gradle 6.9.4/JDK11 的直接与聚合根场景通过；Gradle 8.14/9.4/JDK17
覆盖完整组合与 JPMS 冷启动，并回归既有普通多模块和 build-logic。可移植测试 1,553
通过。wheel 与 sdist 分别隔离安装并通过真实 JVM/HTTP/Fast Test 检查；安装后的 wheel
又运行聚合根、双用途构建的完整 MCP 流程。RxJava 原固定提交的所选测试为 7 通过、
1 原有跳过，暖跑和重开零编译。
早期验收夹具误在聚合根读取消费构建的 Probe 计数文件，以及使用不符项目 vendor 要求的
测试 JDK，均保留失败记录、修正测试环境/夹具后重跑；没有据此修改业务依赖或忽略断言。

## 第二批抽样：构建依赖、运行布局和命令完成（2026-11-28）

输入为两份 11 月 25 日的 Linux 记录，基线 `7654f45`。本轮在 macOS 上修复、实测；
新证据不替代原记录，也不等于 Windows/Linux 全矩阵已重跑。

- **Reactor APT 也是构建依赖。** 探针补齐只出现在 annotationProcessorPaths 中的模块及
  传递依赖，按普通依赖与处理器依赖一起排序。处理器是本 Reactor 尚未生成的产物时，
  共享 Maven 原生编译会话负责先编译生产者再编译消费者，外部缺失文件不混作本地产物。
  Processor、辅助模块及资源变化会刷新消费者的编译输入；不只放宽路径存在性检查。
  main 与 testCompile-only 两种作用域均验证冷、暖、更新、失败恢复、重开，
  测试专用的处理器、生成测试类和资源不能进入应用 classpath。
- **Gradle 构建身份跨版本读取。** 使用依赖解析根组件与依赖组件的构建身份比较，
  不再调用 Gradle 9 已移除的 isCurrentBuild，也不把另一个 included build 的同名模块
  当成本构建模块。Gradle 8.14/9.4 的同构建多模块真实 MCP，以及同名跨构建 Probe
  都有对照。当时尚未实现跨构建产物集成；后续修复见上方 included build 记录。
- **编译模块不等于模块化启动。** 显式读取运行任务的模块模式和运行 classpath；
  无 mainModule 的 JavaExec 走 classpath，JPMS 运行布局包含 runtime-only 模块、
  同时保留普通 JAR 在 classpath。新增完整 native run／Fast Test／HTTP 启动、
  restart、错误恢复和持久重开的双模式回归，不靠给缺失的 JAR 写特例。
  入口发现选标准 run，或 classpath 确实包含本应用 classes/JAR 的唯一 JavaExec，不为匹配 mainClass 强制求值
  依赖尚未执行任务的 Provider。多个候选且没有明确 authority 时沿用显式 main 的启动；
  以唯一 lazy 入口、多入口及只存在维护任务的用例验证，不按 bootRun 名称特殊处理。
- **正常结束不是启动失败。** 无 readiness 要求的命令退出 0，返回 completed、
  exit_code、有限输出尾部与 log_file，而不声称有运行中的服务。非零退出、取消、
  指定 ready_port 但未就绪就退出仍分别处理。直启 class/JAR、Maven/Gradle 项目、
  restart、异步观察与延迟退出均实测；命令完成不伪造服务 ready 或就绪时刻。
- **共用已知 JDK 信息。** 目标平台寻找保留原候选优先级，并补充 IDEA 已登记与本地
  Java 路径。隔离 HOME、仅登记外部 JDK17、构建和运行用 JDK21 的用例通过两条链路及重开。
  带 error_code/context 的准备错误直接保留到启动返回，避免变成笼统 LAUNCH_WORKER_FAILED。
- **旧 Lombok 按实际配置 API 选择现有后端。** 读取实际 JAR 的配置 API，不按仓库名
  或版本字符串禁用。缺少当前 JDT 配置桥所需 API 时，模型明确选择项目原生 Maven 编译，
  返回选择原因，不升级业务依赖，也不先失败再静默重试。1.16.16/1.16.20 的普通源码、
  私有替换源码、配置变化、HTTP、失败恢复和重开已验证；现代 Lombok 的既有 JDT 路径不变。

原项目证据：record-builder 所选 5/5，cicada-example 所选 5/5，冷暖重开通过；
Solidvessel 在 Gradle 9.4 下原生 AddressTest 3/3 与 classes 通过，joLink 冷暖
3/3（暖零编译），独立启动与 restart 实际进入两个 JVM，未验证外部服务就绪。
UUID CLI 与 record-builder Usage 在主仓组合修复后实际输出预期内容并返回 completed，
再次 restart 仍正确。cicada 的原 MainStart 已进入 JVM，但未配置服务 readiness，
不能把 runtime_active 当成业务健康证明。
Gestalt 原生所选测试 35/35、sample-module:classes 和 MainOverride 退出 0；安装包
实测所选测试冷暖 35/35，MainOverride 使用相同两个系统属性后 launch/restart 均
completed、退出 0，不再出现 msal4j 模块缺失。保留了依赖下载失败以及测试脚本错用
jvm_args（正确字段为 vm_args）的早期证据，不把那些尝试当成产品回归。
最终 modules15 wheel 在独立 venv、python -I 下以全新 joLink 缓存复验：
Solidvessel 冷暖 3/3、Gestalt 冷暖 35/35，两者暖跑零编译，以上启动/restart 结果保持一致。
最终可移植回归 1,550 通过；wheel 与 sdist 分别安装并完成发行包真实 JVM/HTTP/Fast Test
检查。源码和打包资产一致，Maven Probe 为 fasttest57、Gradle Probe 为 modules15。

uReplicator 的本机原生对照被 Restlet 2.4.0 仓库解析阻断，未走到编译，不宣称该原仓已验收。
原报告的 JHash、HTTP 429、缺凭据和双方超时同样不计入已修产品故障。
先前 U8 的 Lombok 1.18.20 / ECJ 内部转换差异不是此次配置 API 缺失，不据此关闭。
既有 MCP 回归中，ordered-overwrite 的同字节资源仍重写文件时间戳是已有预期失败，
内容校验通过，仍作为资源准备的性能跟进；此次没有把它改成通过或删除用例。

## 首批十个项目复测结果

本轮对照是 11 月 22 日在 `b700fc9` 测过的同一批提交和测试选择器。下面的数字是
**实际执行的所选用例**，不是整仓测试数；库项目不凭测试通过宣称有可启动服务。

| 原来的问题 | 实现和验收 |
| --- | --- |
| XStream 的旧资源插件、三个分组选源的编译 execution、JUnit 3 | 用资源插件自己的类加载器读取默认排除项；不同选源分组交给 Maven 按其真实顺序编译；独立 Runner 直接运行项目已有的 JUnit 3 TestSuite/TestResult，不注入 JUnit 4。原项目 4/4。 |
| Commons CSV 和 Tika 的 Probe 在 Maven 内缺类 | 从实际拥有相应工具类的 Maven 类加载器取用，而不往业务 classpath 添加 Plexus。CSV 31/31；Tika core 19/19、server 1/1，独立 launch/restart 后分别请求 `/version` 得到 200。 |
| JUnit 4 自身编译被拒，准备步骤还可能改写开发者的 Version.java | 对指定编译器版本的项目使用 Maven 编译。原路径上的 Java 输出重定向到私有目录，把生成结果交给编译器，不靠写回或 Git 恢复用户文件。JUnit 4 原项目 98/98；运行生成的 Version.class 输出 4.13.2，而原文件仍是开发快照。覆盖 Replacer 的命名、批量选择、outputDir 和未提交源码。 |
| RxJava 的原生 Gradle 编译与模块布局不能共用 | 沿用项目的 Gradle 编译，按真实输出区分普通 classpath、模块路径和多版本布局，不强行把库按命名模块启动。所选 7 通过、1 跳过，与原生相同。 |
| Zipkin core 的 Surefire 依赖与 server 缺少 Lens | 所选 Runner 使用项目声明的测试引擎及其运行依赖；不把测试引擎混入应用。对声明了 npm build 并把生成目录复制进 classes 的 Maven 流程，在私有工作区执行生产资源构建。core 56/56、server 2/2；独立应用启动和换进程重启后，健康接口与实际 Lens HTML 均为 200。 |
| Caffeine 最初卡在双方共同的依赖下载 | 补齐依赖后原生 6/6，也暴露出两个 joLink 缺口：Probe 提前创建所有 Test 任务，以及把 included build 的 Gradle 输出当成配置变化。修复后同一选择器冷、暖、重开均 6/6，改错实现会红，恢复后绿。 |

这些结果不等于任意自定义 Surefire provider、任意 npm 命令、所有 Maven 插件写盘行为都已经等价实现。
这里的验收是原项目的测试确实执行、运行的程序确实返回预期内容，而不只是旧错误码消失。

## Maven 3 的 Probe 和资源插件类加载隔离（2026-11-22）

Maven 3.9.11 的插件 API 不保证向 Probe 导出整个 Plexus Utils 包。旧实现直接引用
`SelectorUtils` 和 `CommandLineUtils`，在 Commons CSV 的模块描述符筛选和 Tika
的自由格式编译参数上分别缺类。现在从 Maven 运行时加载它自带的这两个工具，不在项目
POM 安装依赖，也不增加新下载。XStream 的旧 Resources Plugin 2.2 是另一个 realm：
现在从资源插件自己的 DirectoryScanner 读取 public DEFAULTEXCLUDES，兼容旧版本直接声明
该字段及新版由父类提供字段的形式。参见真实回归 test_maven_compiler_diagnostics.py。

Tika 3.2.3 的 core 所选 19 项和 server-core 版本接口 1 项冷暖均通过；真实
TikaServerCli 启动与 restart 后本机 HTTP `/version` 均为 200。XStream 与 Commons CSV
的后续编译和 Runner 验收结果见上表。

## Petclinic：另一次准备重写相同字节，不应让应用放弃 HotSwap（2026-11-22）

固定项目 `818c413`。应用启动后只跑一次 Fast Test，不改任何业务文件，152 个准备快照键中
唯一变化是 `target/classes/META-INF/build-info.properties` 的 mtime；大小始终 257 字节，
SHA-256 完全相同，POM/配置也没变。45 因 stat 不同就把后续普通方法体修改改成了重启。

46 不按项目名或文件名处理：Maven Probe 只标注非资源准备 goal 中明确引用、实际在本轮
新建/重写且位于模块 build 目录内的单个文件。这些文件首次保存摘要，之后按观察到的
文件版本（含 mtime、size、ctime 及文件标识）复用；版本变了才核对字节。源码、普通资源、
Replacer 的选择器、测试 WAR 准备等未放宽。没有把内容哈希扩展到目录或所有复制资源；
未标注输出的旧缓存仍采用原有的保守检查。

Petclinic JDK 17/21 的 Fast Test 均 2/2，暖/重开 0 编译；改实现后 1 项真实失败，修正
期望又通过。在跑的 `/vets` 仍返回 James；普通 restart 通过 HotSwap 改为 Sharon，
JDK 21 显式禁用 HotSwap 时仍真正换 PID。独立 Apache Ant 准备夹具也验证：若仅重写
相同字节则保留进程；故意写入等长但不同内容并还原 mtime，仍会重新准备，纠正输出并换 PID。

## Maven 原生编译：删除源码之后仍可能运行旧测试 class（2026-11-22）

已有真实 MCP 对照：删除唯一的 main 类型，测试代码的一个未执行分支仍引用它。
旧原生后端和普通 `mvn test` 非 clean 重跑均误报 1/1；独立的无 target 同源码
在 javac 阶段明确找不到已删除的类。缺口是消费者 testCompile 沿用原增量状态，
不是 joLink 根本没看到文件删除，也不能只检查“运行时找不找得到旧 class”。

现在仅在已经观察过的 Java 源码被删除/改名后，根据当前 main/test classpath 找出
受影响的编译范围（包括跨模块依赖），使 Maven 编译器自己重查这些源。只处理对应
compiler execution 的输入清单，保留插件维护的产物清单及正常空源码清理流程；
不清空用户 target 或改写源码，常规编辑、无改动复用不额外强制重编。
若项目关闭了增量记账或记录缺失、删源一侧仍有来源不明的 class，则明确返回
`MAVEN_NATIVE_SOURCE_REMOVAL_REQUIRES_CLEAN`：用户可先对提示的模块运行 Maven clean 再试。
测试覆盖模块最后一个 main 源删除、Reactor 上游改名、失败后旧应用保持可用、
修正引用后测试与 restart 生效，并单独验证无账本时的提示与 clean 后恢复。

## MockServer：无改动时不应因上轮编译写入 class 而重新 Maven Bootstrap

3 个 Reactor 模块用 Maven Replacer 的 `basedir=target`、`includes=dependency-reduced-pom.xml`。
以前记录了整个 target，编译器写入别的 class 后，暖测试被误认为准备输入发生变化。
现在按该插件原生 Ant 扫描器的 in-place include/exclude 选择记录文件（包括 CSV 配置及
插件所用 Ant 的默认排除），真正命中的文件后续增删改仍可触发准备。字面路径直接
stat，不枚举不相关的编译目录。不对任意插件猜测选择器，辅助文件/重定向等未建模
模式仍沿用原来的跟踪。MockServer 固定提交冷/暖均 7/7，暖 0 编译、无 bootstrap；
真实红绿和应用 HTTP restart 行为通过。测试见 test_maven_replacer_input_selection.py。

同次实测还发现，应用已经运行后单独修改准备输入再 restart，以前只查 POM 等配置，
会绕过准备步骤，HTTP 读到未处理的原文。现在运行中的计划携带与磁盘启动缓存相同的
准备输入基线；匹配项变化时复用现有重新 Probe/启动路径，无需先 stop，也不用新建
工具参数。测试分别在 launch 和 restart 前单独修改文件，两次 HTTP 均需读到转换后内容。

## Commons Codec：测试产物准备与 API 签名检查（2026-11-22）

`commons-codec` 1.17.2（`1962613`，JDK 8）原生 Maven 的 234 项 HexTest 全过。
引入后置测试产物准备后，`animal-sniffer:check` 也因绑定在 `process-test-classes`
而被 joLink 当作生产步骤。main/test 实际已编译成功，但随后的签名验证缺少原生
`build-helper:parse-version` 生成的属性，不能解析原生成功使用的 `java18:1.0`。

默认开发映射只把 [Animal Sniffer 的 check 目标](https://www.mojohaus.org/animal-sniffer/animal-sniffer-maven-plugin/check-mojo.html)
留给正式构建，在 Fast Test 结果中列出已跳过的执行。不是按生命周期阶段或目标名
`check` 一刀切；生成签名的 `animal-sniffer:build`、其他插件及项目显式 m2e execute
不受此默认值覆盖。同一阶段真正使用编译好的测试 class 打包的任务仍执行。
原项目冷/暖 234 通过，修改 Hex 实现后按预期出现 2 个断言失败，修正期望后
234 通过，重开 MCP 仍 234 通过且 0 编译，恢复原源码亦通过。

MockServer 5.15.0 整体验收：C2 之后的两个阻塞（javac 平台符号、JUnit 4
provider listener）均已接通。所选 MainTest 冷、暖 7/7，与原生 Maven 一致。
在隔离副本增加 HTTP 响应头断言，改业务代码后测试变红，更新预期后又是 7/7；
期间独立运行的应用仍返回旧响应，restart 后真实 HTTP 才带上新响应头。

## JFlex：执行项上的 m2e 处理指令与生成器输入

JFlex 1.9.1 的 POM 同时给 `jflex-maven-plugin:generate` 配置了通用 m2e
`<ignore/>`，又在实际 execution 中写了 `<?m2e execute onConfiguration,onIncremental?>`。
前者不是该 execution 的最终指示。现在按 Maven 保留的文件、行和列匹配有效
plugin/execution 的直接子指令；本 POM 的指令优先于 XML 通用规则，execution
优先于 plugin，不读取注释或嵌套 configuration 中的同名文本。
依据：[m2e 声明定位](https://github.com/eclipse-m2e/m2e-core/blob/c4e43cff2cbcc/org.eclipse.m2e.core/src/org/eclipse/m2e/core/internal/lifecyclemapping/AnnotationMappingMetadataSource.java)
和 [m2e 映射来源顺序](https://github.com/eclipse-m2e/m2e-core/blob/c4e43cff2cbcc/org.eclipse.m2e.core/src/org/eclipse/m2e/core/internal/lifecyclemapping/LifecycleMappingFactory.java)。
只接入 ignore/execute；未实现 Eclipse configurator 或任意远端、隐藏输入。

JFlex 未设置 lexDefinitions 时由插件自己查找 src/main/jflex。对显式请求
onIncremental 的源生成动作还会检测相应 src/main 或 src/test 树；这可能使这些工程的
Java 源码修改也重新运行一次准备，普通项目不增加整树扫描。

固定版本实际 Fast Test 冷、暖、新会话所选 18/18；不改源时后两次都没有编译。
在独立副本仅改 LexScan.flex 扩充词法规则，检查真实生成词法行为的 JUnit 先红、
修改预期后绿；原来运行的服务仍返回旧识别结果，restart 后 HTTP 返回新识别结果。
原项目 `jflex.Main --version` 的两次应用运行都输出正确版本并正常退出 0；
当时 joLink 将快速退出报告为 JVM_START_FAILED。11 月 28 日已修复该类命令完成语义，
见本页第二批记录；completed 仍不等于服务 ready。

MockServer 后续：main/test 的 `-XDignore.symbol.file` 现在交给项目 Maven 的真实
编译器处理，不会当成告警删除。JDK 8 的 forked javac 可以据此编译引用隐藏平台类型
的源码；Fast Test 和启动/restart 共用原生产物会话。该项解决编译阶段，不代替
Surefire Provider 配置的 Runner 验收。

## C7：Gradle 项目的 javac 参数无法映射到 JDT（2026-11-22）

WireMock 3.13.1 的 main 在同一项目中曾因 `-XDenableSunApiLintControl` 提前拒绝；
两种写法的 `--add-exports` 不是本次拒绝原因。现在无法映射时由 Gradle 运行项目原有的
编译任务，并复用原有的隔离、增量和重启路径。并未将任何未识别参数标记为“可忽略”。
使用独立项目副本和真实 MCP：所选 4 项通过，`GET /__admin/version` 实返 3.13.1。
Fast Test 先验证改动 B 时运行的服务仍返回 3.13.1；调用 restart 实际 HotSwap 后返回
3.13.1-compat-b。仅修改 schema 的 YAML 后，旧期望按预期失败、更新期望又通过。
文件型编译参数 Provider 的输入变化单独用 `-Werror` 和真实原生编译失败/恢复交叉验证；
未声明的文件访问和远端输入仍不能保证触发重建。

## C4：测试资源需要已编译的测试类（Winstone）

2026-12-13 更新：这里的原生编译方案已拆分。Winstone 的测试 WAR 现在由原生
AntRun 消费 JDT 测试产物，普通主方法体修改且测试输出不变时不重新打包。
索引、描述符、归档及保留原生编译的范围见[测试编译后处理](maven-source-preparation.zh-CN.md)。

项目在 `process-test-classes` 打包用于测试的 WAR。只执行到
`process-test-resources` 太早：运行打包插件却没有新编译的 class，也是不正确的。
最初 Probe 保留实际绑定的后置 goal；仅需要它的测试使用 Maven 原生 compiler
和对应后置 Mojo，按生命周期计划顺序执行。不会再执行一遍源码准备，也不会执行
Surefire 或整个 test 生命周期。运行时与 Fast Test 分别持有成功构建的私有产物。
编译源码、声明的打包输入或生成的具名文件发生变化时重新构建；未修改时，包括
重开 MCP，直接复用。Maven 原生编译没有精确源码计数时不返回该字段。

Winstone `0b9170f` 用原始 POM 生成了真实含测试字节码的 WAR。
原样测试在本机仍受其硬编码回环地址影响，Runner 达到 300 秒内部上限；
只改测试里的 `127.0.0.2` 为 `127.0.0.1`，冷/暖/重开均为 6/6。
原生 Maven 的同一地址对照也为 6/6。独立启动和 restart 的真实 HTTP 访问通过。
另外在未修改源码/POM 的副本，使用仅限测试进程的本地 HTTP 转发，将这 5 次对
`127.0.0.2` 的请求送到同一真实 Jetty 的 `127.0.0.1` 及原端口；保留响应内容与压缩，
原生与 Fast Test 冷/暖/重开亦均 6/6。这是网络可达的对照，不是无条件的 macOS 直连通过。
回归：[已编译 class、资源打包、源/资源修改及生成文件删除](../tests/e2e/test_maven_post_test_classes.py)。

## C3：Gradle 消费其他 SourceSet 的 artifact（2026-11-22）

WireMock 3.13.1 `1a9a615`，Gradle 8.6/JDK 17。以前 `:test` 的 `testFixtures`
依赖在 Probe 阶段被拒绝。现在使用 Gradle 的已解析产物和对应生产任务；支持同项目、
上游项目和只在测试使用的夹具。未识别的 classifier 或其他构建的业务产物不据此放开。
真实 MCP 的两个版本接口测试及两项 schema 测试冷/暖均 4/4；无改动时 0 编译。
仅改 YAML、保留旧期望时 schema 测试实际 1 过 1 失败，更新期望后 2/2。
此项单独修复时应用仍被编译参数映射拦截（C7），不是启动成功证据。

## C2：同一 Maven 编译范围内，多次执行只差可选告警（2026-11-22）

MockServer 5.15.0 / Maven 3.6.3 / JDK 11 的原生 `default-testCompile` 和
`default` 均编译同一批 76 个文件，class 输出目录及注解生成目录相同。两次都传了
`-XDignore.symbol.file`，只有前一次多传 `-Xlint:all`；两个执行都生效，并非禁用项。
旧 Probe 比较配置 XML 后拒绝，原生同一选择器则 7/7。

`fasttest40` 比较同范围的重复执行时，会区分输出告警的差异与改变编译结果的差异。
识别出的可选 javac 告警开关及 `showWarnings/showDeprecation` 不单独构成歧义；
保留原生选定配置及原参数顺序，不删除传给后续模型验证的参数。输出目录、语言级别、
`-parameters`、处理器等差异仍不能合并。若告警决定成败、使用 fork/toolchain 或参数形式
无法可靠分辨，就维持严格比较。应用与 Fast Test 对真正冲突都返回
`MAVEN_COMPILER_EXECUTION_AMBIGUOUS`、范围和执行 ID，不启动 JVM/Runner。

**当时的后继阻塞（现已修复）**：消除执行歧义后，MockServer 起初仍未进入 JUnit：main/test 共用的
`-XDignore.symbol.file` 触发 `FAST_TEST_COMPILER_ARGUMENT_UNSUPPORTED`。这是一个参数被计两次。
JDK 8 对照已证实它能改变平台类型的可见性，不能当作普通告警直接忽略。
同项目应用启动和真实 restart 的 HTTP 验收通过，不等于其 Fast Test 或全部编译参数已支持。
回归见[执行选择、产物与实际应用行为](../tests/e2e/test_maven_active_compiler_executions.py)和
[Maven 由 JDK 17 启动、实际 fork JDK 8 javac 的反例](../tests/e2e/test_maven_forked_execution_diagnostics.py)。
后者中，`-Xlint:module` 在 JDK 8 是非法选项，不是可忽略的告警。

## C1：未改动的 Maven 根 POM 被误报变化（2026-11-21）

JFlex 1.9.1 和 MockServer 5.15.0 在干净副本上重试仍返回
`BUILD_CONFIGURATION_CHANGED`。文件哈希与 Git 一致；不同的是 Maven 保留的
`originalModel`：一个已注入插件管理中的版本，另一个已展开并合并了 `${basedir}`。
因此不能只凭内存模型与重读 POM 的序列化差异，断定文件发生过编辑。

Maven Probe `fasttest38` 区分“仅模型表示不同”和文件缺失、解析失败等硬错误。
Fast Test 与 launch/restart 共用判断：只有调用前已观察到该文件、三次文件摘要
（调用前、原生 Probe、结束时）一致且文件身份与时间属性没有变化，才不因此拒绝。
未提前发现的父 POM 没有这份证据，仍保留原保护；这不是对任意并发文件编辑的原子快照保证。
不增加重复执行 Maven 的流程。已有配置和编译缓存的无变化复用不扫描额外文件。

- MockServer：真实 MCP 启动和 restart 两次都在新 JVM 通过本机
  `PUT /mockserver/status` 返回 200 和版本 5.15.0。当时 Fast Test 受另一项
  `MAVEN_COMPILER_EXECUTION_AMBIGUOUS` 阻塞；后续进展见上方 C2。
- JFlex：当时真实 MCP 的 Fast Test、启动和 restart 均不再报 C1，但都出现了后续编译错误。
  这一生成步骤后续已修复（见上方 JFlex 专节）：原生 Maven 生成 `LexScan.java`，旧版 joLink 则按项目给
  `jflex-maven-plugin:generate` 配置的 m2e `<ignore/>` 跳过了它。该轮 53 条诊断
  都涉及这个缺失的类型，不能据此认定 ECJ 无法编译它，也不能把整个项目列为已通过。
- [竞态和稳定重试回归](../tests/e2e/test_probe_configuration_race.py)包括旧 Maven 的
  活动 profile。配置在 Probe 执行期间真实变动仍应拒绝，不变重试、应用实际返回值与重开复用分别验证。

同批报告里 U13 夹具的提前结束是独立的测试问题：状态查询可仍处于
`resolving_runtime` 且不返回顶层 `status`。异步 launch/restart 现在按本轮
attempt/reload ID 等终态；不把旧结果或状态查询自身的成功当作本轮操作成功。

## U13 续：Java 编译任务原地改写 class（2026-11-20）

此前不仅是“该拒绝却没有拒绝”：有三个原生 Gradle 测试通过的项目，joLink 的
JUnit 或已 ready 应用的 HTTP 返回却读到了未改写的值。现在 Probe 比较项目最终配置
的编译任务和本次发行版的标准 JavaCompile，发现定制动作时让 Gradle 构建，测试和
应用继续使用各自的产物。无需用户传参数，也不解析回调源码。

- Gradle 8.14 的真实 MCP 覆盖项目给 main 追加动作、上游插件追加动作、以及仅 test
  追加动作；7.4.2 也通过 main 场景。测试先编译不会改变还在运行的应用，restart 后
  HTTP 才读到新值。仅改声明的文件、在空文件树中新增/删除匹配项也能更新；不匹配的
  文件不会触发编译。另实测了由 Copy 生成的文件输入：旧候选只改原件时曾误报 0 编译；
  最终版对 provider 连接和显式 `dependsOn` 加文件路径两种形式都读到了新值。
  8.14 四组、7.4.2 两组真实 MCP 全部通过。仅定制 test 时启动和 restart 仍走 JDT，重开后无改动复用。
- 历史 8.10 / Java 8、8.14 / Java 11 两项启动验收保留了前面的热替换、结构重启和
  资源刷新，再就地修改构建脚本，不清缓存。用合法等长常量替换验证：旧版新进程实际返回
  `structural:resource-v2`，新版两组均实际返回 `doLast-ran:resource-v2`。
- 这是 Gradle 在需要构建时真正执行动作，不是 joLink 实现字节码增强。未声明的 I/O、
  依赖每次运行的副作用、仅在真正执行时才临时改写任务图等，不能据此宣称支持。

## U13：Gradle 已声明的额外输出（2026-11-20）

Mockito `7834859` 的干净副本以前在 Fast Test 编译阶段报 2 条 build path 错误：
项目将编译得到的 `MockMethodDispatcher.class` 复制为运行时需要的 `.raw`，
但 joLink 没有调度生产任务。现在应用和 Fast Test 共用 Gradle 导出的额外输出和
任务依赖，不要求先手工构建、不按项目或扩展名处理。没有额外输出和自定义编译动作的普通 Java 仍用 JDT。

用 Gradle 8.5、干净项目输出和新 joLink 缓存复验，沿用已有 Gradle 依赖与构建缓存。
项目自己的 `copyMockMethodDispatcher` 实际执行；编译的 class、生成的 raw、
Test Runner 私有副本三者 SHA-256 一致。所选 23 项冷、暖两次与原生均为
21 通过、2 跳过、0 失败；最终候选本机冷跑约 21.5 秒、无改动暖跑约 1.4 秒，后者未编译。
这不是 Mockito 全套测试，也不是应用启动证据。

启动/restart 单独用可真实发 HTTP 的工程验证，覆盖单模块、上游模块和 test 专属输出。
测试先编译不会改变在跑的应用；应用 restart 才读新产物。详见[Gradle 流程及验收](gradle-modules.zh-CN.md)。
最终 Probe 在 Gradle 8.14 跑三种布局，另在 7.4.2 跑上游、8.10 跑主模块，5 次真实
MCP 验收全部通过；包含冷时不存在、后来新增的文件，以及大小写不敏感的文件筛选。
隔离安装 wheel 后，已有纯 Java 和 Java/Groovy 多模块两项真实 MCP 回归也通过。
没有注册额外输出、直接在 `compileJava.doLast` 改写原 class，是另一条路径，见上方续篇。
远端或未声明的生产任务输入不在本次范围。

## U14：Gradle 混合源码联合编译（2026-11-18 至 19 日，优先于下方调查记录）

已接通原生编译链，不是要求用户先手工编译一次。Probe modules6 导出源码根、classes
任务及多个输出目录。目标和必要上游存在混编输入时由 Gradle 编译，包括相应 Java；
不再让 JDT 重编这批源码。纯 Java 保留 JDT，应用 main 和目标 test 分别判断。
测试、应用只读取各自的成功产物；错误不发布，无变化不进入 Gradle。真实构建时
Gradle 不报告精确重编文件数时省略 `compiled_source_count`；确认未编译时返回 0。详见[流程与边界](gradle-modules.zh-CN.md)。

TestNG `9665805` 隔离副本，Gradle 8.7/JDK17、原依赖版本和业务源码，本地公开依赖
镜像并关闭 build scan：testng-core 的 AnnotationTransformerTest 冷/暖均 16/16。
首轮冷请求约 126s（其中原生编译与同步约 45s）。最终复验清除 core 输出并使用全新
joLink 缓存、复用已有 Gradle 依赖和上游缓存，首次 51.8s（编译与同步 34.2s，
Gradle 报告 73 个任务中 62 个 up-to-date），再次无修改 4.85s（Runner 4.79s），
没有编译。原生 Gradle 跑相同选择也为 16 通过、0 跳过。
这是选定测试和本机耗时，不是全项目所有测试或通用性能承诺。

新增真实 MCP 验收覆盖 Java＋Groovy、Java＋Kotlin、Java＋Scala、Java/Kotlin/Groovy
共存的单/双模块。检查原生测试对照、测试先更新但应用首次加载类仍得旧值、HTTP
热替换、错误保留旧 JVM、恢复、Java 源修改及真实重启、MCP 重开复用。另测从纯 Java
新增 Kotlin/Groovy/Scala 测试类、方法选择和删除；纯 Java 应用不受影响。此前记录的
“缺少其他语言输出”和“改动后仍报 0 编译/返回旧值”在这些路径上已修复。
macOS 回归：Gradle 8.14 的混编 11 组通过（8 组单/双模块组合、3 组仅测试语言）；
另有 Gradle 7.4.2 Groovy 和 8.10 Kotlin 双模块实测。普通测试 1496 项通过；
原有 Java 多模块/可选 classpath 共 8 项、JPMS 11 项真实 MCP 通过。
隔离 Python 3.13 安装 wheel 后，三语言双模块和 Scala 测试源码切换两项真实 MCP 也通过。
混编 JPMS、Android/任意自定义 source set、隐藏输入和 U13 任意后处理仍不能宣称覆盖。

## U14推进：联合编译实测与运行classpath小修（2026-11-17）

以下为修复前调查。后续编译归属已确定，当前行为见上方 11 月 18–19 日记录。

本轮使用隔离的Gradle8.14／JDK17 Java+Groovy工程取得了新的真实证据；没有修改公司
源码，也没有把它当作Kotlin已经完成支持的证据。

- 原生compileGroovy实际先执行compileJava；Groovy源码与同目录的JointJava.java共同
  产出到classes/groovy/main，原生JUnit通过。这是联合编译，不只是把额外目录加进classpath。
- clean后真实MCP Fast Test因缺少Groovy主产物在JDT阶段失败，应用也因找不到类未能启动。
- 先让原生Gradle准备产物后，另遇到一个通用小bug：没有Groovy测试源码时，合法的
  classes/groovy/test目录不生成，Python和Test Runner却分别要求runtime classpath路径
  必须存在。两处已改为保留原路径并遵循JVM加载行为，不建假目录、不改变顺序；真正
  需要却缺失的类仍由编译器／框架／JVM报告，不把缺框架当测试成功。
- 小修后，已准备产物的项目经MCP测试及启动通过。继续修改Groovy及联合编译目录里的
  Java，Fast Test仍compiled_source_count=0/source_changes_pending=false，测试读取旧值；
  restart也因NO_CODE_CHANGES只重启旧产物，HTTP仍为旧值。原生Gradle再次test则通过。
  所以“首次准备一次额外输出”不等于接通混合语言的后续开发循环。

小修回归：新增optional runtime classpath真实MCP覆盖Fast Test、直接及项目启动/restart，
JUnit4/5和TestNG既有排序/重开回归一并通过，共7项；普通回归1494项通过。仅更新Runner
及其资源锁，Maven/Gradle Probe、JDT Worker、Build World格式未改。新增测试为
test_optional_runtime_classpath.py；本项不宣称U14主体已解决。

待确定的产品方向：纯Java目标继续现有JDT；需要联合编译的目标及必要依赖范围允许
原生Gradle增量编译，避免同一份Java被两个后端重复编译。测试仍用joLink Runner，并
保持测试与运行应用的产物隔离。需要补通用生产任务、输入变化、完整输出集合映射及
编译后端归属，不按仓库/语言目录硬编码任务顺序；不是每轮clean/test完整生命周期。
这一取舍尚未实施，先与用户确认，再接主链路。上游输出集合当前被折叠为单Java输出的
映射也需要一起处理；这是已读代码确认的结构，不冒充本轮跨模块实测结果。

## U12续：原生冷发现配置输入（2026-11-17）

补上上一轮Python事前不知道路径的常规本地输入：Gradle根入口首次选子工程、子工程
gradle.properties、首次项目外apply脚本，以及Maven profile内上游模块和外部父POM。
固定136a99a的真实MCP门控已复现这些缺口，包含脚本执行体内修改而不只是任务执行期。

- Maven Probe在准备目标前读取Maven已经解析的项目及父链。通过注入的ModelProcessor
  对单次读取的bytes解析，并与getOriginalModel经MavenXpp3Writer规范化的内容比较；
  不匹配记录configurationChanges，匹配的bytes形成configurationStamps。没有Maven
  extension、手写POM语义或重复执行两遍Probe。capture后的修改由Python核对原始SHA。
- Gradle复用原有原生脚本观察点，在普通本地脚本apply前记录首个SHA；按原生
  ProjectDescriptor在settingsEvaluated捕获子工程配置，避免properties已加载后才取值。
  后续重复观察不同内容会留下changes，不用新值覆盖旧观察。
- 普通配置继续同时受Python事前快照保护。构建逻辑SourceSet可以由配置脚本合法生成，
  对这类原生声明的输入，在classesDirs实际生产任务beforeTask捕获消费基线；不按任务名、
  语言或项目名称特判。配置求值结束不是可靠的源码消费点：另一个included build的配置
  仍可能生成它。这点已通过正常included-script回归发现并修正。
- 启动/restart和Fast Test共用bind/finish，合并原生路径及已验证基线；构建逻辑源码以
  实际消费快照为准，消费后文件内容或目录成员变化仍会报BUILD_CONFIGURATION_CHANGED。
  不额外扫描业务Java源码，不给warm复用增加Probe或检查，不自动循环重试。

新模型缓存为Test v20、启动v17，让旧的冷发现错误基线重新Probe一次；实际JDT编译
身份规则、Worker和Test Runner不变，没有清空编译产物。Maven Probe升fasttest37，Gradle
Probe升modules5。回归资产包括test_discovered_probe_configuration_race.py及实际
Maven模型测试test_maven_configuration_snapshot.py／MavenConfigurationSnapshotHarness.java。

最终验证（macOS，冻结Maven Probe b77116f4／Gradle Probe f12b6f8b）：冷发现竞态十一项、
既有已知窗口八项、正常Gradle构建逻辑六项真实MCP通过；后者包含7.4.2、8.10、8.14，
没有把合法生成源码误判为配置竞态。Maven3.3.3/3.3.9＋JDK8、3.9.11＋JDK17共24项
原生模型/API测试通过（不是MCP测试）。普通回归1492项通过，wheel/sdist构建通过；
隔离Python3.13安装wheel后，Maven父POM launch、Gradle外部脚本test及正常included-script
生成链三项通过。失败基线和过程中发现的正常流程误拒证据均保留，未放宽验收断言。

边界：这是原生标准本地输入的关联，不是文件系统锁或所有构建行为的原子事务。
自定义插件预先缓存/构造的ScriptSource、内存或远端脚本、任意隐式I/O，以及Maven模型
构造时非Reactor父对象被二次构建的更早交错，不据此宣称完整覆盖。UTF-8 BOM和UTF-16
中文POM则已实际验证，不与“所有dependencyManagement BOM行为”混为同一承诺。

## U12：已知配置的Probe基线窗口（2026-11-14，已修；冷发现输入仍待补齐）

本节保留11月14日的实现与边界；上方11月17日续篇优先，常规冷发现输入已继续接入。

真实Maven和Gradle均已复现，不再只是受控Python方法：原生构建已读取旧parameters=false，
资源准备任务等待期间配置被改成true，旧版本仍继续编译/启动，并将false模型配上新文件
哈希写入缓存。Gradle重开MCP后仍0编译且继续使用旧模型；同份新配置原生测试已通过。

现在四条冷路径（Maven/Gradle × Fast Test/启动）共用ProbeConfiguration：

- 消费配置前记录已知内容快照。Maven早于settings复制及localRepository读取，包含
  本地父链/静态模块、.mvn、所选用户及全局settings；Gradle包括根配置和明确目标子目录
  的构建文件。既存缓存即使schema/模型失效，也只复用它的输入路径清单，不复用旧值。
- 模型转换完成、进入JDT前检查这些输入；变化返回BUILD_CONFIGURATION_CHANGED、
  retryable=true及变更路径。调用者等编辑结束后重试原请求，不在内部循环重试。
- 已验证快照随模型保留，_stabilize不重新用当前文件为旧模型背书；迟到修改不会把已知
  基线覆盖成新值，后续缓存比较仍能发现过期。缓存保存及活跃模型共用已有快照机制。
- 只增加冷Probe阶段的配置读取；普通Java编辑及warm复用不新增扫描、哈希或重试。

Test缓存升v19、启动缓存升v16，让既存可能错误的旧基线重新Probe一次。不删除JDT
workspace/产物，Worker、Probe JAR及实际编译配置身份不变；配置相同仍可复用编译状态。

实际回归：Maven四项、Gradle四项真实MCP通过，覆盖cold Test/launch、单/子模块或父POM、
运行中restart重导出、失败不写新缓存、重试后反射/HTTP新行为、warm0编译及跨MCP复用。
使用原生Ant/Gradle任务的文件门控，不mock Probe或靠sleep碰时序。单测另覆盖settings
复制期间修改、同mtime/size编辑、删除/新增配置、保留模型快照及旧缓存路径清单迁移。
普通回归1469项通过；已有配置刷新链路三项真实MCP、隔离Python3.13安装wheel后的
Maven/Gradle两项通过，wheel/sdist构建通过。没有新增工具参数或修改jdwp_adapter.py。

**仍未完整覆盖的同类窗口**：冷Probe首次才发现的输入，没有事前内容快照。例如根目录
入口通过类名首次定位出的Gradle子工程、动态/profile模块POM、仓库父POM、首次发现的
项目外apply脚本。在“原生已读取、Python尚不知道路径”期间修改它们，仍可能发生旧模型
与新基线关联。本轮只给这些输入建立事后基线，不能据通过结果宣称整个U12已关闭。
已有输入清单后的后续Probe会纳入检查；完整封闭首次发现窗口需原生读取阶段的捕获，
本轮没有引入扩展/监听框架、两遍Probe或mtime猜测。

## U9：未加载类不再导致整轮重启（2026-11-14，已实现）

固定旧提交14eba08的独立真实MCP复现：只修改未加载类，原策略因CLASS_NOT_LOADED
重启。现有应用已经直接使用持久JDT输出，所以无需增加副本或加载动作：已加载类送
RedefineClasses，未加载类留在当前输出等待首次加载。不区分内部类/普通类/上游模块。
混合更新返回hotswap及两组类名；全未加载返回class_output/updated，redefined_classes
为空，不发空HotSwap，不增加已确认HotSwap的code_revision。status仅保留deferred数量。
只有成功后清待应用清单，失败或unknown不冒充整轮成功；结构不兼容、删除、资源变化、
加载器歧义及显式hotswap=false仍沿用真实重启。框架不会因此自动重扫/初始化。

扩测发现并处理了真实JPMS约束：运行中命名模块无法仅靠新增磁盘class获得新包。
原生JDK17和真实MCP均复现existing package新类可加载、新package会ClassNotFound，
但Fast Test的新JVM已通过。现在每次新应用JVM启动前通过已有Worker/JDK ModuleFinder
获取本模块及上游named模块包集合；reload只比较本轮未加载类，遇到新包以
MODULE_PACKAGES_CHANGED重启。重启后刷新基线，后续同包新增类可继续延后加载。
不删除模块限制，不对所有JPMS新增类一概重启，也不增加每轮整树扫描或哈希。

真实回归沉淀在test_deferred_class_loading.py、test_deferred_module_packages.py：
Maven/Gradle单/双模块，以及JPMS本模块/上游共六项通过。HTTP findLoadedClass与初始化
计数共同证实没有强制加载或初始化；Fast Test先编译不改变live应用，首次使用新字节码、
错误恢复、已加载类结构变化及跨MCP复用均验证。旧compile_restart/source_layout断言
已更新为新语义，readiness测试改用显式强制重启，保留原验收目的。
本轮未修改jdwp_adapter.py或新增工具参数；Worker仅增加私有包集合查询命令。
最终Worker为78fad2a3前缀；新增六项、既有启动/restart五项、JPMS十一项真实MCP均通过，
普通回归1434项通过。wheel/sdist构建及隔离Python3.13安装wheel后的Gradle reactor、
JPMS上游模块两项通过。更新输出状态的摘要及说明已同步，未重新设计缓存或编译后端。
此处验证的是joLink管理的项目JVM与当前JDT输出，不承诺任意自定义ClassLoader或框架
自动重新发现新类型。构建系统、编译器差异等其他待办仍按各自条目处理。

## JPMS基础编译、测试和启动（2026-11-13，已验证）

已接入普通命名模块及两项目模块依赖，不把普通classpath测试通过当作JPMS证据。
实际回归检查应用/测试类的getModule身份、package-private白盒访问、模块资源读取，
以及引用上游未导出包时原生编译与JDT均必须失败。

实现沿用共享Build World/CompileSession：Maven从实际compiler-plugin的ClassRealm
复用Plexus模块解析及路径分类，干净Reactor通过原生解析的源码requires补齐尚未生成的
上游输出；Gradle复用JavaModuleDetector及Gradle自带解析器，不自行解析构建DSL。
JDT使用原生module/patch-module/add-reads/add-exports属性，main/test仍是分开的
持久工程。语言级别先于classpath配置，防止初次发现模块时缓存错误的Java8模型。
模块属性仅用于实际JPMS工程或显式模块参数，普通非模块工程保留原来路径。

编译与测试运行策略分别处理：Maven默认白盒测试可patch进main模块，实际测试插件的
useModulePath由MojoDescriptor能力/默认值及项目配置确定，旧Surefire2.12.4不被当作
新版默认true。Gradle默认classpath测试保留unnamed行为；显式配置的模块化测试按
原有参数映射。应用使用--module-path和--module，测试Runner保留现有实现；模块资源
通过对应模块的patch路径可见，没有重新复制整棵class输出。项目JAR别名复用既有
Gradle artifact映射，避免启动/测试误用尚未打包的原生JAR。

不新增MCP参数。module-info.java纳入配置输入，模块图变化走Probe刷新和真实restart，
不会对模块描述符做HotSwap。普通方法体修改在同一Worker内已验证增量与HotSwap。
长模块命令使用Java9+参数文件，普通classpath/JDK8仍走原路径；Unicode/引号实测在Mac。

### 重开后FULL及多余restart：已定位并修复（2026-11-13）

真实产品中：MCP重开后无变化测试0编译、应用复用；随后只改方法体，POM和module-info
字节均未变化，Fast Test未重新Bootstrap，但JDT请求INCREMENTAL实际退成FULL。
日志报告CLASSPATH_CHANGED，测试工程另有SAVED_STATE_NOT_FOUND。八阶段快照确认
classpath/工程设置和state.dat并未被重写或丢失；直接调用锁定JDT的State.write/read
证实两处读写不对称：空模块限集被读成null，多条AddReads只读取一条导致后续数据错位。
不是Probe失效、没有保存或10轮增量阈值。

Worker现在只替换锁定JDT的State类：null写-1，空集写0并恢复NO_LIMIT_MODULES哨兵，
按数量读回全部AddReads（不删除或去重）。State格式版本升至0x28，旧格式由原生版本
判断拒绝并重建一次。一个单目标OSGi hook在加载State后立即注销，不增加每轮编译扫描，
不修改下载的Eclipse JAR或引入新的字节码依赖。修改源、原版权和EPL许可随Worker及
源码包交付，详见java/jdt-worker/patches/README.md及THIRD_PARTY_NOTICES.md。

另一个独立问题在joLink：FULL会通知module-info.class被重写，原HotSwap代码将它
当普通类查询，因此返回CLASS_NOT_LOADED。实测描述符SHA未变，真正变化只有Service。
现在输出分类排除模块描述符，不添加整树哈希；真实module-info.java变化仍走既有配置
刷新及restart。原始诊断不能再表述为业务类未加载。

新增严格真实MCP回归：单/双模块连续三次重开，中间包含无改动重开后关闭；方法编辑
均要求实际INCREMENTAL、1个源文件、HotSwap及PID不变，test-only编辑也只编1个源。
独立删除隔离fixture的原生state.dat，强制FULL，仍要求方法更新HotSwap且描述符SHA不变；
另保留真实描述符修改必须restart的对照。这不是放宽复用判断或强制假报增量。

### 验证及后续范围

- 本次修复JPMS真实MCP十一项通过：Maven/Gradle单/双模块、白盒与classpath测试模式、
  旧Surefire、模块描述符变化、多次重开后严格增量，以及原生状态丢失后的FULL/HotSwap。
- 非模块多工程MCP七项、Lombok/APT四项通过；普通回归1419项通过，包含真实Java状态
  编解码（null/空哨兵/非空、多条不同或重复reads、exports、旧格式拒绝），没有只测mock。
- wheel/sdist构建成功；隔离Python3.13安装wheel后Maven严格重开与Gradle双模块两项通过。
  新旧分发Worker的唯一后续差异是EPL文本末尾换行原样同步，所有class字节相同；最终
  Worker再次完整跑过十一项JPMS。前轮的旧Maven/API及长命令验证证据仍保留，不重复计数。
- 产物：Worker SHA前缀d07027855d，State格式0x28；Maven Probe36、Gradle Probe modules4、
  Test模型v18及启动v15本轮未变。旧Worker/编译状态按现有规则重建一次，不用手动清缓存。
  公开版本号未改；包含EPL补丁的分发包许可表达式已同步，joLink自身MIT许可不变。

这不是完整JPMS实现声明。独立命名测试模块、复杂自动模块/混合路径/服务加载组合、
processor-module-path及完整平台矩阵仍需单独验证。多重/外部patch输入尚未映射，
不会静默只取最后一项。显式module-version未接入，Maven自动生成的模块版本元数据
也尚未映射，不承诺模块描述符逐项等价。没有改业务依赖或解除所有模块参数检查。
回归资产：test_jpms_runtime.py、test_jpms_command.py、test_jpms_runtime_plan.py。

## U16：旧Maven显式APT路径解析缺类（2026-11-12，已review）

已在Maven3.3.3及3.3.9/JDK8重新复现Probe34的DependencyFilterUtils缺类。类实际存在于
Maven安装包的aether-util.jar，但旧版Maven的插件API realm没有导出util包，Probe错误
依赖了这个不可见工具类；不是用户Maven安装损坏，也不是JDT或Processor本身失败。
Maven3.9.11导出了该包，所以同一代码在新版可工作，不能据此认定旧版都兼容。

修复只替换共享ProcessorPathResolver的一处runtime范围过滤：使用已导出的Resolver
API排除provided/system/test，保留根节点及其他scope。与旧Aether及现代Resolver原实现
对照一致，不能改成只接受compile/runtime的白名单。仓库、传递依赖、版本管理、optional
和exclusions仍由Maven原生session/collector处理，没有新增依赖、版本特判或备用解析器。

Probe升为fasttest35并重建Java8字节码；Worker、Test Runner与公开工具参数未变，
不提升构建模型schema或要求清缓存。Fast Test和应用启动继续共用同一Probe。

验证：

- 原始JMH最小案例同一POM在3.3.3/3.3.9修复前失败，修复后导出相同四项Processor路径。
- 三组真实MCP矩阵通过：Maven3.3.3/JDK8、3.3.9/JDK8、3.9.11/JDK17。原生Maven对照
  通过；验证main/test处理器分离、compile/runtime辅助类实际执行、provided/test/optional/
  excluded类不可见、Processor依赖不泄漏到应用classpath、HTTP启动/HotSwap、失败恢复及重开。
- 两组真实Java API oracle通过，直接调用已打包的Resolver并与原Aether过滤器比较，
  覆盖根节点、空/custom/大小写scope及父节点/optional；这不是MCP传输测试。
- 既有显式APT/传递依赖管理及有效execution真实MCP六项通过；普通回归1401项通过。
- wheel/sdist构建通过；独立安装wheel后Maven3.3.3/JDK8完整双链路1项通过。

新增回归为test_maven_processor_runtime_compat.py及test_maven_processor_filter.py。
最初测试夹具的install-plugin版本不兼容旧Maven，改用其支持的版本后才取得原生与MCP
有效基线；没有通过改变用户项目插件或升级用户Maven来制造通过。以上为本机macOS证据。

## U18扩展：archive/JAR/ZIP型sourcepath（2026-11-11，已review）

SourcePathFiler现在按原顺序处理目录及归档：普通文件根通过ZipFile查找条目，不按
扩展名区分，不整包解压。FileObject提供正确jar URI，目录/归档共用字符读取和编码
逻辑。查询及时关闭ZipFile，读取流负责关闭其归档句柄，错误路径也释放资源。

输入跟踪记录外层归档文件，而不是把jar!/entry当作文件系统路径。缺失条目和缺失的
高优先级根也保留观察，替换/删除归档、新增优先条目后能增量更新；暖路径只检查已有
输入状态，不打开压缩包或重跑Probe。仍按main/test和模块隔离。

Maven原生对照确认：通过构建工具注册的归档compileSourceRoot会进入javac sourcepath。
模型现在保留原始有序compileSourceRoots/testCompileSourceRoots给Processor读取，
Java镜像仍只扫描目录。Gradle继续使用已导出的显式sourcePath。未放开Maven现有
显式-sourcepath参数边界，也未实现从归档隐式编译任意Java源码；本轮解决APT资源读取。
Test缓存v17、启动缓存v14刷新之前丢失Maven归档路径的模型；Worker已重新构建。

验证：新增四项真实MCP用例通过（Maven/Gradle双链路及UTF-8/GBK），原生构建对照
通过；覆盖混合优先级、缺失条目新增、归档替换/删除恢复、main/test隔离、零编译复用、
MCP重开和离线期间改动，并核对实际HTTP结果。既有SOURCE_PATH/U17/Lombok共21项
真实MCP回归通过，普通回归1401项通过。未修改业务源码/构建文件来制造增量变化。
本机Java POC连续200次正常及错误读取未发现文件描述符增长；这不是Windows实测结论。
wheel/sdist构建成功，隔离安装wheel后Maven完整双链路1项通过；构建依赖曾遇到PyPI
超时，随后使用本机已有依赖离线构建及安装验证，未改产品下载源来绕过问题。

初轮测试两处预期已纠正并保留日志：生成物缺失后恢复可合法选择restart，不强求
HotSwap；原生javac拒绝的Filer relativeName不作为有效正向fixture，特殊字符仍在
归档外层路径和合法Unicode条目中验证。该轮尚未接入JPMS；后续基础支持见本文顶部，
不据此扩大APT归档sourcepath与模块路径组合的验证范围。

## U18：APT的SOURCE_PATH资源读取（2026-11-11，已review）

Worker在Processor初始化前为原生Eclipse ProcessingEnvironment安装委托式Filer，
仅补getResource(SOURCE_PATH, package, relativeName)。不包装每个Processor，
不改处理器选择规则；其余读取位置及所有生成/写入接口继续委托Eclipse。

资源从原始源码根目录按顺序读取，不要求复制到私有Java镜像。main/test及模块各自
配置；Reader/getCharContent使用实际编译源码文件夹的字符集，流接口保留原始字节。
Gradle Probe导出真实sourcePath，保留顺序并区分未设置与显式空列表；显式外部目录
不能被Java源码目录替代。Gradle原生默认不一定启用sourcepath，原生对照明确配置它，
不把本轮结果扩大成所有原生构建默认值均等价。Maven现有未支持的显式-sourcepath
编译参数边界没有在本轮删除。

读取/查找时记录命中文件及此前缺失的候选，用纳秒mtime/size或缺失值加入U17共享
source-index。新增高优先级同名文件、修改、删除、恢复均可触发相关工程增量编译。
首次观察在读取前记录；已知路径保留本轮源码选择前的快照，不用编译后文件状态覆盖。
增量构建只访问部分源码时保留既有依赖，可能有保守的额外重编，但不会漏掉其他单元
的输入。不扫描整棵目录，也不增加MCP参数或项目名称特判。

已验证目录型sourcepath、main/test隔离、多根优先级、仅模板变化、错误恢复、MCP
重开及GBK中文读取。Fast Test与HTTP启动/restart交叉验证；显式空Gradle sourcepath
返回找不到文件的编译诊断，不回退到旧路径；SOURCE_OUTPUT/CLASS_OUTPUT接口保留。
目录版当时未接入归档，后续archive/JAR扩展见上方；仍不宣称完整JavaFileManager实现。
JPMS及任意直接文件/网络I/O不在已验证范围。U17输出型-A参数额外编译的性能边界不变。

Worker及Gradle Probe已重建（modules3），Test缓存v16、启动缓存v13刷新旧模型；
首次可能建立新的编译缓存，后续复用、配置删除及重开仍走共用流程。

验证：新增六项真实MCP用例通过，既有U17/Lombok十五项和多模块七项交叉回归通过；
普通回归1399项通过。wheel/sdist构建成功，隔离安装wheel后的Maven完整双链路1项通过。
初轮测试因输出API控制资源内容同时变化却强求HotSwap而失败，产品实际正确重启；
控制资源改为固定字节后，纯class变更HotSwap断言通过，未为测试改动产品重启策略。
测试代码保存在test_processor_source_path.py，原始用例、调用与日志已保留在本机。

## U17：绝对文件参数跟踪，输出误触发暂作性能边界（2026-11-10，已review）

共享CompileSession新增文件输入跟踪：从-A单个绝对路径参数收集候选，按JDT工程
保存编译前mtime/size快照到source-index；输入变化标脏所属工程，即使Java字节未改。
Maven/Gradle真实MCP的Fast Test与HTTP启动/restart已验证文件修改、删除/恢复、
main/test隔离、缓存重开。初始文件缺失后仅创建辅助文件，也能恢复编译与启动。
仅检查这些明确路径的mtime/size，不猜相对路径、不扫描目录。普通字符串、无值开关
不参与跟踪；尚未存在的文件也有缺失状态，创建后可触发重新编译。

追加反例确认：同一个Processor通过-Areceipt接收绝对输出路径，每次编译写入报告。
自动将该路径当输入后，三次无源码改动的真实MCP调用仍编译4、2、2个文件，无法进入
零编译复用。-A是无输入/输出类型信息的字符串，不能靠路径形态或参数名可靠区分。

影响补充：这不是后台无限循环，也没有每次重新Probe；每次用户再次运行测试/更新应用时，
该输出路径的变化会额外触发所属JDT工程编译。小型反例两次暖运行compile_ms为75.9、
25.8ms，总耗时247.5、178.0ms，测试均通过。它首先是复用/性能问题；不能由此推断
数千源码的大模块代价也很小。候选会将所属工程的原始Java纳入变化集，实际重编范围仍
由JDT决定。本轮没有大型项目输出型Processor的性能证据。
反例中的-Areceipt是自定义Processor的可选报告输出，删除它仅停止写报告；真实Processor
参数可能是必要输入或输出，joLink不能为了省编译而擅自删除。性能边界先记录，后续取舍
无需自动扩大为新的必填MCP参数。

候选曾因这个反例暂时撤下。用户确认先接受输出型参数可能额外触发编译的取舍，
将其保留为后续性能优化，现恢复共享实现。不增加必填输入声明、不删用户参数、
不按Processor或参数名称写特例，也不强制全量。没有相关文件变化时仍复用编译产物。
旧source-index没有此记录时，只补编有相关文件参数的工程来建立基线，不提升Probe
或Worker版本，不全局清缓存。

参数删除生命周期已通过Maven/Gradle真实MCP验证并加入持久回归：用户从生效构建
配置删除-Areceipt后，Fast Test重新Probe，参数表和当前输入跟踪不再包含该路径，
后续零编译；再改旧报告文件也不触发重编。应用restart自动走配置刷新/重新启动，
不需要手动stop/launch；重开MCP后仍复用。删除必需-Ainput则正确返回Processor的
编译诊断，不会从缓存恢复旧值。

本轮覆盖通过单个绝对路径-A参数提供的文件，不宣称发现Processor任意文件读取。
相对路径、目录内文件、路径列表、环境变量或网络等隐式输入仍需后续处理。

最终普通回归1388项通过；U17真实MCP五项通过（Maven/Gradle双链路、初始缺失、
两组参数删除），既有U15/U19十项真实MCP回归通过。单元测试覆盖两条旧索引恢复路径
及编译期间修改辅助文件后仍保留下一轮变化；不把输出误触发的固定编译次数写成断言。
wheel/sdist构建成功；隔离安装wheel后Maven完整双链路再测1项通过，确认不是源码目录导入。

## U19：APT生成源码的Lombok配置来源（2026-11-10，已review）

共享编译链路新增“私有生成目录→原生生成输出目录”的映射，保留已有逐文件映射。
Maven Probe从有效compiler execution及插件参数默认值解析main/test生成目录；
Gradle使用其已有的generatedSourceOutputDirectory。没有写死生成目录，也没有
把生成文件配置等同于originating input的配置，Fast Test和应用启动消费同一模型。

真实MCP暴露了原生Lombok forUri要求Java文件实际存在的问题：逻辑原目录没有生成
文件时，返回null并丢失配置。现使用Lombok自身ConfigurationFile.forDirectory解析
映射后的目录；不在业务项目写占位文件，不重新实现配置继承/import规则。

同轮APT新文件首次被Lombok查询时记录其逻辑目录。编译结束（包括正常返回错误诊断）
先取得配置输入及指纹，再随现有source-index保存。配置变化驱动所属JDT工程重编；
同一会话无改动复用不重新解析配置、不重编；重开时重新绑定并比较持久化状态。
目录映射也属于共用编译配置与workspace identity。
Probe升为fasttest34，Test模型v15、启动模型v12；首次刷新旧模型，后续按新模型复用。

专项用例同时通过Fast Test和真实HTTP启动/restart验证：main/test配置隔离、默认及
自定义生成目录、Java增量/HotSwap、仅配置变化、失败恢复、MCP重开与配置删除。
Gradle默认目录用例将配置放在项目根：初版fixture放在build内的配置被原生Gradle
清理，不能拿这份原生不通过的fixture宣称joLink回归。自定义目录仍测试子目录覆盖。

最终固定Worker产物回归：新增4项U19及既有6项U15真实MCP测试全部通过；11项
Maven/Gradle多模块、旧Lombok及有效execution交叉回归通过；普通回归1381项通过。
wheel/sdist构建成功；独立安装wheel后再跑Maven自定义生成目录完整双链路，1项通过。
原芋道trade所选测试在最终产物上冷/暖各1/1通过，暖运行0编译；没有启动其完整业务服务。
没有把未执行的Java E2E排除项计入普通回归通过数，也未修改用户项目源码或POM。

U17任意Processor辅助输入失效、U18 SOURCE_PATH读取接口仍未修，不包含在U19内。
本轮为隔离fixture的实际验证，不代表所有处理器、操作系统及业务应用组合已验证。

## U15原始源码配置修复及同类风险复测（2026-11-03，已review）

芋道这次已证实的Lombok配置遗漏已修，未修改业务源码或POM：`TradePriceServiceImplTest`
真实MCP冷/暖均1/1通过；首次编译2138源文件，先前639条诊断消失，第二次0编译。
暖运行约4.69s，source_scan约179ms；并行回归期间的观察，不是隔离性能基准。

修复不是复制一份根配置，也不自己解释Lombok语法。共享CompileSession把现有
私有源码→原始源码映射交给Worker；通过实际ECJ Parser类加载器中的Lombok配置
解析接口，按原始路径解析继承、覆盖、import、clear及stopBubbling。
这保留不同source root、package重排、main/test、模块之间的配置作用域。

有效配置按原始目录分组，输入文件与指纹存入现有source-index.json；没有新数据库。
暖路径只比较已知配置文件状态，未变化不重新解析/编译。配置增删改后由Lombok重新
解析有效值，只有受影响的Java组被touch进入现有增量构建，绕过“字节相同就跳过”的
源码快路。新Worker重开重新绑定来源并比较持久化指纹；Worker命令使用已有操作锁。
没有Lombok的工程不发送配置命令。未修改jdwp_adapter或新增MCP参数。

验证：新增6项Maven/Gradle真实MCP配置回归及既有Lombok1.18.20循环共7项通过，
包含链式setter和equals/hashCode/toString实际语义、目录覆盖、缺失import新增/删除、
重复/循环import的原生oracle、同package多根、物理/package重排、上游模块和重开。
21项既有模块/布局/即时保存/GC/no-op重开回归通过；普通回归1376项通过。
另外通过真实MCP交叉验证Maven/Gradle应用冷启动、Java修改后HotSwap、仅配置变化后
restart、无变化重开及离线期间配置变化后的增量启动，共12个操作，均核对HTTP实际
结果；重跑3项有效execution的应用启动回归通过。原芋道证据仍是所选测试，不代表
完整业务服务及其数据库、中间件已全部启动验收。
仅确认已测版本与场景，不宣称所有Lombok/JDK版本或环境变量配置均等价。

### 本轮另外实测的边界，不混入已修结果

- **U17：Processor外部文件未触发重编。** `-A`绝对路径传递正确，冷/暖测试通过；
  只改辅助文件alpha→beta、Java/POM不变时，仍0编译、pending=false且用旧生成物，
  实际JUnit失败。原生clean test及制造Java delta后均生成beta并通过。需要后续
  处理已知辅助输入及失效，不等于普通参数读取失败。
- **U18：Eclipse APT Filer的SOURCE_PATH读取不支持。** 原生Maven通过，真实MCP
  返回`IllegalArgumentException: Unsupported location: SOURCE_PATH`。固定依赖的
  IdeFilerImpl反汇编确认其读取方法只接受CLASS_OUTPUT/SOURCE_OUTPUT；不是简单
  少复制文件，也不能泛化为所有Processor I/O失败。
- **U19：APT运行期间新生成的Lombok Java仍缺原始配置来源。** 小Processor创建
  `@Data generated.Bean`，原生Maven在root chain=true下1/1通过；当前MCP生成void
  setter并报1条链式调用错误。`.apt_generated`中的新文件不在原始源码映射中，
  解析回退到私有URI。这是生成源码上的剩余配置边界，不影响本轮芋道及已映射源文件
  的修复，不能把“U15已修”扩大为所有生成代码均支持。

三项都有原生/MCP对照和修复后的独立复测，未实现额外产品补丁。正向对照是Processor
JAR内模板及普通应用resources冷/暖均通过；不宣称所有非Java文件都被遗漏。
APT预生成并已列入Probe source roots的文件与运行期间新生成文件不是同一个场景。

## Maven标准编译配置与有效execution（2026-11-02，已review）

三项原始阻塞已修：`testCompile.showDeprecation`、`testCompile.debug`、禁用默认
编译后使用自定义execution触发的`EXECUTION_CONFIG_UNRESOLVED`。

- 统一标准诊断开关的true/false处理，沿用JDT仅错误策略；开发编译显式保留
  SourceFile/LineNumberTable/LocalVariableTable。`debug/debuglevel/-g`不移除这些
  属性，`MethodParameters`仍按项目配置，未把所有未知参数当成可忽略。
- Probe用Maven实际执行计划选择compile/testCompile，再用Maven合并/求值后的
  配置导出APT和编译选项。Python只消费所选配置，移除按XML顺序合并执行项的路径。
- 禁用默认、任意自定义名称、等价重复都可处理；真正不同的有效配置明确返回
  `MAVEN_COMPILER_EXECUTION_AMBIGUOUS`并给出scope/执行ID，不静默last-wins。
- Probe版本升为fasttest33，已重建Probe和Worker；Test缓存v14、启动缓存v11。
  只刷新旧模型，不要求清空用户缓存；JDT仍按自己的实际编译配置复用。

真实MCP原项目回归（保留原POM/业务代码，没有为通过删配置）：

| 原项目/选择器 | 结果 | 复用观察 |
|---|---|---|
| JFreeChart1.5.4 `RangeTest` | 14/14；首次编译1017源文件 | 第二次0编译，14/14 |
| Druid1.2.24 当前演示修改的 `PagerUtilsPostgresqlLimitCheckTest` | 6/6；首次编译5003源文件 | 第二次0编译，6/6 |
| 芋道jdk17分支 `TradePriceServiceImplTest` | 原debug拦截消失，实际编译2138源文件后639条诊断，测试未运行 | 后续缺口见U15，不能宣称项目已通过 |

三份原样最小复现均1/1通过。新增7项诊断/debug真实MCP回归通过，检查实际class
调试属性、错误恢复、参数形式、配置变更与重开；执行选择4项加既有APT2项共6项
通过，覆盖真实生成物消费、main8/test11、禁用release17/Processor不污染、等价
执行、不同有效配置及应用启动。19项既有Maven模块/作用域/源码准备回归通过。
最终普通回归1372项通过，未把独立E2E排除项计为通过。
独立安装wheel后，debug策略及自定义执行/生成物两组真实MCP回归通过；无源目录
导入。Maven3.3.3/JDK8的无APT自定义执行冷/暖测试通过；显式APT的旧依赖问题见U16。

### U15：Lombok目录配置未进入私有源码镜像（历史复现，原始源码已修）

芋道根`lombok.config`设置`lombok.accessors.chain=true`，但JDT私有目录没有
这份配置。实际使用Lombok1.18.48；真实DTO产物的setter返回void，而同一原始DTO
使用原生javac和原配置生成的setter返回DTO类型。不是旧1.18.20边界。

同JDT、同Lombok最小A/B：默认Java-only镜像失败；仅诊断性复制配置到私有工程后，
链式调用编译、运行均通过。全项目实际返回128条截断诊断，其中125条涉及void；
未据此断言全部639条都能消失，也未人工修补全项目workspace制造绿色结果。
此处保留11月2日的失败证据；11月3日已在共享来源映射/配置跟踪处修复，见上方。
运行期间新生成源码的剩余范围另列U19。

### U16：Maven3.3.3显式APT解析依赖不可见（历史复现，已修）

补充旧Maven对照时，显式JMH Processor路径在现有ProcessorPathResolver处出现
`NoClassDefFoundError: org/eclipse/aether/util/filter/DependencyFilterUtils`。
独立安装本轮修改前的a10 wheel、使用标准default执行布局和同一显式路径，也报
相同错误；不是本轮有效execution选择回归。不带显式APT的自定义布局冷/暖均通过。
这是当时仅确认Maven3.3.3/JDK8的记录；11月12日已确认3.3.9同类可见性问题并修复，
详见顶部。没有据此泛化到所有Maven/JDK组合，也未自动升级用户Maven。

## 项目启动默认关闭DevTools自动重启（2026-10-29，已review）

发版前在旧Petclinic（Boot1.5.4/JDK8）确认：应用restart编译失败时，joLink没有
执行HotSwap或替换JVM，但JDT已可能向运行classpath里的bin写出problem class。
Spring DevTools监视到变化后自行重启Spring，加载错误class，接口随后返回500。
独立对照中，只运行Fast Test不影响原应用；关闭DevTools自动restart后，同样的
应用编译错误也不再引发该自动重载。不是Fast Test输出隔离回归。

最小修复放在项目命令共用的`ProjectLaunchPipeline.materialize_command()`：

- Maven/Gradle项目launch及restart默认加入`-Dspring.devtools.restart.enabled=false`。
- restart替换或清空vm_args后仍应用同一默认值；旧缓存不需要清理，不改变JDT指纹。
- 显式提供该`-D`属性时保留调用者选择；主动开启后仍会承担自动重载的原有行为。
- 不扫描依赖、不移除DevTools JAR、不恢复class副本，不加schema参数或新状态机。
- 不改变Fast Test Runner、构建工具、Worker，以及直接JAR/classpath启动。

本修复针对已复现的DevTools自动重载，不宣称隔离了所有第三方重载器或延迟类加载。
对应回归资产：`test_java_command.py`、`test_project_launch_jdk.py`及真实MCP的
`test_devtools_restart.py`。已完成的本机验证：

- 普通CI：1361 passed，零跳过/失败；未把独立Java E2E排除项计入通过。
- 新真实MCP：Boot1.5.4/JDK8、Boot2.5.8/JDK17两组通过。观察HTTP内容、初始化UUID、
  PID和实际ClassLoader，覆盖失败后不重载、修复后HotSwap、vm_args替换/清空、显式
  true及跨MCP缓存重开；不能仅凭PID没变化断言框架没有重启。
- wheel/sdist各自在JDK8/17的四组真实MCP发布流程通过，安装包加载的是修复源码。
- 既有项目启动/JDK切换、编译restart、Maven/Gradle单多模块共享缓存及真实H2
  应用回归17 passed，确认参数默认值未破坏原有更新与复用流程。
- 出问题的旧Petclinic隔离副本再测：复用修改前留下的JDT缓存，未FULL；未手动设置
  vm_args也自动关闭DevTools。同样的restart编译错误后接口仍正常302，没有第二次
  Spring初始化；恢复源码后INCREMENTAL编译1文件并HotSwap成功。测试改动已恢复。

### 未来可利用DevTools，但本轮仅记录

DevTools的应用重启能力可以作为未来研究方向：由joLink在编译成功后受控触发
框架重启，评估能否减少整JVM重启的成本。它与HotSwap不同，会重建应用上下文和
类加载器；不能仅打开此开关就宣称已接入，也不能让文件监听绕过编译完成/失败结果。
后续先用真实Spring项目验证重载结果、耗时和就绪观察，再决定是否产品化。本轮
只关闭非受控的默认自动重启，不实现触发协议、监控器或新的重启策略。

## 求值接线修复：收好三项，泛型作用域暂缓（2026-10-26，首版收口）

本轮按上一轮随机证据修复，不处理super、外部实例及嵌套类型简名。
用户确认先完成下面三项；泛型上界替换候选从产品接线撤下，后续单独讨论完整方案。

- **构造器误标已修。** 不再把所有`<init>`帧都传成JDT的“显式this()/super()调用”。
  原构造器、super后首条实例语句、父构造器、this委托及内层构造器已在Java8/17/21
  通过真实MCP，与原生结果一致。
- **非有限数值已修。** `NaN`、正负Infinity统一为明确字符串`"NaN"`、`"Infinity"`、
  `"-Infinity"`，原Java数值类型保留；finite值及负零不变。Runtime与MCP共用输出
  规范化，TextContent和structuredContent一致，不再把观察到的数值写成null。
- **未配对UTF16输出已修。** JDWP读取保留code unit；正常中文/emoji仍是普通字符串。
  孤立代理项输出`{"_kind":"utf16_string","escaped":"\\ud83d"}`，可按JSON转义
  无损还原，且与用户真正的六字符字符串`\ud83d`区分，不用替换字符冒充原值。
  evaluate、variables、数组和异常消息共享同一表示，无新增tool参数。
- **泛型上界替换暂不接入。** 候选曾从JDWP类/方法签名读取声明上界，将T/U替换为
  Number/CharSequence等类型，使常见读取恢复；但Core生成的run没有原始类型参数
  身份，不能把读取成功当作完整泛型支持。候选实现及原测试已在本地独立归档。
  本轮撤下这套元数据传递、缓存和上界替换，不加泛型写入黑名单或新的拒绝策略。
  `List<String>`等具体类型参数保持现有支持；含T/U局部变量的帧仍有类型无法解析的
  已知缺口，按真实编译诊断返回，不能宣称已完成。

撤下候选的实证原因（历史结果，不代表当前产品仍会接受该赋值）：

1. `T extends Number`时，原生javac拒绝`value = 1.5`；上界替换候选会执行，下一次独立
   evaluate确认该局部变量变为Double。测试随后恢复原Integer，再继续HTTP验证。
2. List<T>采用`List<? extends Number>`读取视图，避免假装成可随意写入的List<Number>；
   但原本合法的`values.set(0,value)`关联写入也可能不再可表达。
3. 交叉上界的额外接口、显式<T>/<U>及递归泛型的完整关联仍未保留。

没有为此加“禁止所有泛型赋值”等AST黑名单，也未修改ECJ。Eclipse AST求值器源码
同样包含type-variable erasure处理，但未独立运行Eclipse的上述赋值，不把它当作
Eclipse已验证的等价行为。后续方向是保留原类型变量身份、交叉上界及关联关系，
不是将所有类型变量擦除成任意可赋值的父类；具体实现范围再讨论。

验证资产：`test_debugger_value_encoding.py`（三JDK、原生对照、JSON一致/可逆），
`test_debugger_evaluate_contexts.py`（构造器正向回归、完整上下文差异对照），
`test_jdt_snippet_generics.py`（具体泛型类型正向对照、T/U未解析及不得静默扩大赋值类型）。
完整上下文差异测试继续保留未解决的合法表达式，不以通过“拒绝测试”证明泛型支持。
不能将候选读取通过的证据沿用为当前实现结论。

撤下候选并重建Worker后重新验证（Worker SHA256
`c78d1c507a3adf989b1ebbf63e18570aa37c4e160deb279b25ffa496298584cc`）：

- 普通回归：1345 passed、2 skipped（可选tomlkit未安装），未包含真实Java E2E标记组。
- Java8/17/21随机表达式、状态修改及特殊值：9 passed；537次随机表达式和144次
  状态求值与原生对照一致，非有限数值及孤立UTF16代理项不再丢失。
- 原有求值/捕获/编译器错误恢复：36 passed、7项已知strict XFAIL；后者仍是
  named-local类、private-reference反射和static-import问题，不能算支持。
- 构造器与原有MCP启动/调试/HotSwap/restart：16 passed，其中3项构造器矩阵
  覆盖Java8/17/21，另13项为已有真实MCP流程回归。
- 泛型边界及随后恢复：3 passed。验证T/U解析失败没有可执行产物，具体List<String>
  和Number合法读写仍可编译、执行；这是错误返回/恢复测试，不是泛型支持通过。
- 完整上下文差异测试本轮未重跑为绿色验收；其已知泛型/super/外部实例等失败目标
  继续保留，不通过缩减正向子集掩盖。wheel/sdist构建、compileall、diff-check通过。
- 新wheel安装到独立虚拟环境后，Java17特殊值输出及构造器真实MCP回归2 passed，
  确认加载的是安装包而不是源码目录。

## 求值随机与上下文扩测（2026-10-25，修复前基线）

在`dd8b776`上的当时工作区evaluate实现运行，JDT3.46、Worker21，目标JDK8/17/21。
只新增测试和记录，未修改产品实现。固定seed便于重复；每份表达式/状态序列先通过
目标JDK原生javac/JVM建立oracle，再走真实stdio MCP。没有使用用户业务项目。

以下只计最终批次，不含smoke、重跑及测试生成器的无效中间批次：

| 测试组 | evaluate次数 | 与原生/预期一致 | 不一致 |
|---|---:|---:|---:|
| 随机运算/类型/字符串/集合/预期异常，seed20261025 | 537（179×3） | 510 | 27 |
| 7类栈帧上下文、3组值及错误后恢复检查，seed20261025 | 702（234×3） | 423 | 279 |
| 随机状态修改、重绑定、保存闭包、异常写回，seed281047 | 144（48×3） | 144 | 0 |
| 合计 | 1383 | 1077 | 306 |

“一致”包括符合原生语义的预期异常；306次不一致是相同问题在不同表达式/数值/JDK
上重复触发，**不是306个独立bug，也不是测试通过率的产品兼容性承诺**。
三种JDK的差异集合一致。另有78次HTTP/resume观察（纯表达式3、上下文63、状态12），
应用均正常恢复。状态序列的旧闭包没有再次出现被清空或后续求值覆盖的问题。

### 新确认的问题

1. **非有限浮点数的MCP结构化结果错误。** `Double.NaN`、正负Infinity等8种表达式
   每JDK都返回`ok=true`，但`structuredContent.result.value=null`；文本中的JSON仍
   含`NaN/Infinity`。已额外通过真实`variables`确认同样问题：double变量ratio显示
   `value_state=observed,value=null`，文本却为NaN。不是ECJ算错，而是输出序列化/表示
   没统一；不能把null当作原值。该组24次差异。
2. **未配对UTF-16代理项解码失败。** `text="ab中😀z"`，`text.substring(1,4)`
   是合法Java字符串，保留了emoji的高代理项；每JDK的MCP都报UnicodeDecodeError。
   普通中文/完整emoji是通过的，不应泛化成Unicode整体不支持。原生oracle按UTF-16
   code unit编码保存，避免oracle自身UTF-8替换字符造成误判。该组3次差异。
3. **构造器上下文标志过宽。** 已执行super()并完成字段初始化的断点中，`this.own`
   仍报Cannot refer to this/super while explicitly invoking a constructor。
   当前Python只因方法名为`<init>`就传`is_constructor=true`；隔离请求仅将此值设为
   false即编译成功。需要区分“位于构造器”与“正在显式调用构造器”，不能归为JDT
   无法调试构造器。
4. **泛型类型参数污染整个求值上下文。** 类的`T extends Number`或方法的
   `U extends CharSequence`局部变量进入snippet后，没有相应类型参数作用域；因此
   连`count`和`((String)null)`都报T/U cannot be resolved to a type。
   隔离对照：只传count成功，加TT;失败，改成Number擦除上界的对照成功。
   这是类型上下文接线缺口，不是所有List<String>泛型都失效。
5. **super语义未接通。** `super.base`报Code snippet support cannot find the class null；
   `super.inherited(count)`报super cannot be used in the code snippet code。
   普通`this.base`和继承方法调用有成功对照。
6. **内部类的外部实例作用域缺失。** `outerBias`、`ContextFixture.this.outerBias`和
   外部实例方法调用失败；内部类自己的this、locals及显式this的lambda可用。
7. **嵌套类型简名缺失。** `((Parent)this).base`不能解析Parent；
   `((ContextFixture.Parent)this).base`成功。需要补名称上下文，不能按类名写特例。

上下文组的不一致都是明确编译失败，未发现错误数值假成功；静态方法和
`frame_index=1`父帧各99/99观察一致。非有限数值则确实存在成功返回中数据丢失。

### 测试与证据

- `tests/e2e/test_debugger_evaluate_randomized.py`：按类型构造有界随机表达式，保留
  每条原生结果、MCP结构化内容和原始TextContent，所有差异最后统一断言。
- `tests/e2e/test_debugger_evaluate_contexts.py`：static、constructor、inheritance、
  generic class/method、inner/outer、parent frame；有原生oracle和逐条恢复检查。
- `tests/e2e/test_debugger_evaluate_state_sequences.py`：随机操作顺序和数值、每步完整
  状态对照、两次暂停、捕获复用与异常副作用，3个目标JDK全部通过。

前两组各3个pytest目前明确失败，未用XFAIL掩盖新发现；第三组3 passed。
第一轮状态生成器曾误用多语句而非表达式，已更正为合法单表达式，旧批次不计结论。
原始报告本地归档在`/Users/lich/jolink-evaluate-random-20261025-6grTZY/`，
编号0/1/2分别对应Java8/17/21；`context-isolation.json`保存构造器、类型参数、
嵌套名称的隔离对照。后续先处理自身接线/输出问题，再单独研究super与外部类作用域。

## 调试求值首版新增边界（2026-10-25，未发布）

新增 `java_debugger(action=evaluate)` 使用固定 JDT 3.46 的 Core snippet 编译，
由现有 JDWP 在真实暂停栈帧执行。本轮没有修改或重新分发 patched ECJ。

1. **私有方法的普通引用类型参数**：`private String decorate(String value)` 的求值
   辅助字节码会错误查找 `decorate(Subject.class)`，而不是 `decorate(String.class)`，
   实际抛出 `NoSuchMethodException`。独立 Java 执行已复现，非 JDWP 传参错误。
   固定源码包 `org.eclipse.jdt.core.compiler.batch.source_3.46.0.v20260528-0407.jar`
   中 `CodeStream.generateEmulationForMethod()` 第1883行，reference参数分支错误使用
   `methodBinding.declaringClass.constantPoolName()`。公开引用参数方法、私有原始类型
   参数方法、私有无参方法另有通过的正例；不能泛化为所有私有方法都不支持。
2. **静态import的无接收者调用**：当前类上下文中的 `max(1, 2)` 编译失败，
   `Math.max(1, 2)` 正常。固定Core源码 `CodeSnippetParser` 将此调用的receiver
   换成 `CodeSnippetThisReference`。没有按方法名重写用户表达式。
3. **Lambda内省略this的成员访问**：`((IntSupplier) () -> bias).getAsInt()` 在
   Java8 target下生成class后由真实JVM报`VerifyError: Bad local variable type`；
   Java17/21 target下触发`AssertionError: Attempt to push null on operand stack!`。
   `CodeSnippetSingleNameReference.generateReceiver()` 在静态lambda方法里错误发出
   `aload_0`。公开、私有字段都已复现；裸方法调用`()->twice(count)`另有未解析方法
   诊断。显式`()->this.bias`、`()->this.twice(count)`已通过真实MCP。
   本轮让snippet编译断言返回明确错误，保留堆栈，不再使共享Worker退出；
   没有屏蔽诊断或宣布这些裸成员表达式受支持。
4. **Lambda块内声明命名局部类的组合表达式**：`saved.add(((Supplier<Supplier<String>>)
   () -> { class Local implements Supplier<String> { ... } return new Local(); }).get())`
   原生javac正常，但Core会丢掉用户表达式，生成的run只读写临时locals，既不add也不
   写求值结果。直接raw Core API、无joLink包装/别名/重命名时也已复现，
   `javap`证实run无用户表达式指令；对照无命名局部类的lambda正常。
   首版曾误将辅助基类默认void结果当成功；现执行前清空resultType，只有真正写了
   求值结果（含正常void）才返回成功，否则报`EVALUATION_NO_RESULT`。
   **此组合语法本身尚未修通**，不以明确报错代替兼容性完成。
5. **裸null结果**：补测Java17真实MCP时，单独求值`null`返回
   `EVALUATION_EXCEPTION / NoClassDefFoundError: N`（cause为`ClassNotFoundException: N`）；
   `((String) null)`和类型已知的null局部变量正常。当前只记录这一实际观测，
   未将其扩展成所有null表达式失败，也没有按字符串改写用户表达式。

这些问题只说明本轮所用 **Core snippet求值路径** 的实际边界，不是业务JavaBuilder
编译普遍错误，也不能断言 Eclipse IDE 默认AST求值器存在相同故障。

复现保存在 `tests/e2e/test_jdt_snippet_compiler.py`：Java8/17独立目标执行，
严格XFAIL只匹配上述确切故障；其他异常仍失败，未来修好会XPASS提醒移除标记。
`tests/e2e/test_debugger_evaluate.py` 另验证真实MCP会返回明确目标异常且能继续调试。
本轮先保留功能和复现，依赖升级/上游修复单独评估，不增加全局拒绝策略。

### 已修：求值局部变量捕获与跨次复用

初版把locals注册成JDT的静态evaluation globals，求值后清空引用。真实MCP证实
保存的匿名Supplier当场返回成功，之后调用却NPE；不清空也会因缓存复用写入新值而
改变旧闭包。这是joLink接线错误，不属于上述上游限制。

现使用public suspended-local接口传入擦除类型的内部别名，再在片段中声明真实泛型
Java局部变量。每次求值创建独立实例；Java编译器处理捕获和effectively-final规则，
finally负责局部赋值写回。编译缓存只复用class，不复用调用状态。
Lambda显式this通过JDT DOM AST绑定到真实receiver，按实际表达式边界处理，
不替换匿名类/局部类自己的this，不用正则修改Java源码。

`tests/e2e/test_debugger_evaluate_capture.py`包含Java8/17/21的原生javac/JVM对照：
匿名类、lambda、延迟Stream、回调、保存后异常，以及嵌套lambda、匿名类返回lambda；同表达式复用、
对象mutation与local重新绑定、退出旧栈帧后的HTTP执行均验证。额外覆盖void返回、
匿名类内lambda的this、非法非effectively-final捕获被拒绝且不修改运行状态。
命名局部类组合保留严格XFAIL，只有上述NO_RESULT才算已知故障；其他异常仍失败。
同暂停中接着运行正常表达式也有回归，不能因已知编译器问题丢掉后续调试能力。
`tests/e2e/test_jdt_snippet_error_recovery.py`验证上述上游裸字段缺陷在三种JDK下
如实报告，同Worker后续正常求值/业务INCREMENTAL可用，业务JVM结果18→20。

另外，首版将求值class加载到业务ClassLoader以保持类型与包访问身份；相同表达式
复用编译结果，输入实例/闭包由目标JVM按引用关系回收，不再有共享静态输入槽；
但不同表达式生成的class会随该loader存活。大量不同表达式长期使用的Metaspace增长
及可回收加载方案尚待后续处理。执行超时不取消目标方法。

上游参考：[CodeStream](https://github.com/eclipse-jdt/eclipse.jdt.core/blob/master/org.eclipse.jdt.core.compiler.batch/src/org/eclipse/jdt/internal/compiler/codegen/CodeStream.java)、
[CodeSnippetParser](https://github.com/eclipse-jdt/eclipse.jdt.core/blob/master/org.eclipse.jdt.core/eval/org/eclipse/jdt/internal/eval/CodeSnippetParser.java)。
行号以本机固定3.46源码包为准，不把浮动master视为已经修复。

## 最新汇总（2026-10-12，优先于下方历史记录）

`eec9429`的0.1.0a8已经发布。源码过滤/WAR入口`1d3c772`与Reactor子模块入口
`9dead95`均已推送main。资源复用修复已提交为`59360e4`；未发布新PyPI版本。
测试进程环境、工作目录和断言配置已提交为`d7fd335`。
U4已提交为`edc8963`，U6为`885739e`，测试执行配置统一为`4c9e006`。
同文件多goal覆盖的资源复用边界及其他已暂缓事项没有一并改动。

### U2：Guava泛型错误已定位，用户决定暂缓修复（2026-10-12更新）

本轮以`4c9e006`重新验证Guava31.1固定SHA
`0a17f4a429323589396c38d8ce75ca058faa6c64`，使用两份没有target的独立副本：

- 原生Maven3.9.11＋Zulu JDK8编译成功；`StringsTest`、`ImmutableListTest`
  合计4274项通过。`-DfailIfNoTests=false`仅用于让没有所选测试的上游模块继续；
  没有改POM/Java源码、关闭项目profile或跳过目标测试。
- 当前源码启动的真实stdio MCP仍返回`JDT_TEST_FULL_COMPILE_FAILED`，14条错误，
  不是runOrder、Failsafe配置、源码目录或Processor配置的旧拦截。
- 同一批原源码直接交给产品同版本独立ECJ3.46，不经过joLink Worker/Maven Probe：
  Guava main报3条；`TypeTokenSubtypeTest`单文件使用原生Maven编译的依赖后报11条。
  文件、行号、错误类型与MCP全部对应，消除了“上游失败导致test误报”的猜测。

| 错误位置 | 条数 | 已隔离的形态 | 独立编译结果 |
|---|---:|---|---|
| TypeTokenSubtypeTest | 11 | 隐式/显式泛型上界，含递归Enum、嵌套和交叉上界 | 原文件ECJ3.25/3.46/3.46.100均报11条；代表性最小样例javac8/17通过 |
| ImmutableClassToInstanceMap | 1 | 捕获通配符的Map向泛型子类型强转 | 不依赖Guava的最小样例javac8/17通过，ECJ3.25/3.46/3.46.100拒绝 |
| MutableClassToInstanceMap | 1 | Class通配符捕获参与泛型方法推断 | 同上；不是缺依赖或Processor没有执行 |
| ClosingFuture | 1 | 多层泛型继承、Iterable/varargs重载和条件表达式共同参与推断 | 原文件及无第三方依赖样例：javac8/17、ECJ3.25通过，ECJ3.46/3.46.100拒绝 |

最小样例只依赖JDK，无APT、Lombok或项目注解处理器。ClosingFuture对应样例也
不需要任何注解，因此不能归因于Nullable/空值分析。另有较简单的重载调用正例，
所有被测编译器均通过，不能泛化成“ECJ不支持泛型或条件表达式”。

ECJ以Java8 source/target和JDK8系统库运行；javac17使用`--release 8`。
3.46.100只下载到本地诊断目录测试，没有替换产品JAR、升级Worker或修改锁文件。
旧版本仍有13条、新版本14条；小版本替换也没有消除本轮复现。
关闭warning（`-warn:none`）仍报硬类型错误，不能靠关闭诊断来修复。

**结论：这组已观察到的错误已定位为javac/ECJ编译行为差异，而非joLink输入映射缺口。**
这不宣称所有源码一定符合JLS，也不代表Guava已经受支持。真正修通要进一步处理
ECJ的捕获转换、上界/类型推断；不是加一个配置字段。尚未定位到可以直接采用、
覆盖上述四类的上游补丁；不能把检索到的其他泛型issue当作本问题已经修复。
本轮不屏蔽错误、不改用户源码、不选择性排除失败文件、不恢复direct-javac回退。
用户本轮决定先保留记录和回归，暂不进入ECJ修复/维护。
其中13条在旧ECJ3.25就存在，另1条是已复现的新旧版本兼容性退化；
未逐项判定哪一方符合JLS，不能把全部14条都断言为ECJ违反规范。
根因不在joLink接线，并不意味着用户不受影响：它仍是joLink的产品兼容性缺口。

证据资产：

- [四个最小复现及一个正例](../tests/fixtures/compiler_compatibility/)。
- [编译器对照与真实MCP回归](../tests/e2e/test_guava_compiler_compatibility.py)。
  使用`JOLINK_RUN_MCP_JAVA_E2E=1`与`JOLINK_TEST_JAVA8_HOME`运行最小样例；
  设置`JOLINK_TEST_GUAVA`为上述固定checkout后，运行原生Maven对照及冷MCP。
  镜像可通过已有`JOLINK_TEST_MAVEN_SETTINGS`指定。
- 已知差异用strict XFAIL跟踪，正常支持断言仍要求编译/测试通过；未来编译器修好
  会产生XPASS提示移除标记。其他异常、原生Maven失败、非本轮诊断不会被标成预期失败。
  XFAIL不是PASS，也不计为Guava兼容性通过。

本机实际运行：新增用例1 passed、5 xfailed（四个最小差异＋真实Guava MCP）；
已有class兼容比较单测3 passed；定向lint、compileall和diff检查通过。
原始checkout及两份运行副本的受版本控制文件均未修改。本轮仅新增证据和测试，
产品代码、Worker/JDK资产没有变化；本轮记录和回归已经用户review批准提交。

### 测试执行配置统一：jsoup的Failsafe误拦截（2026-10-11，已review）

在`885739e`用上游jsoup1.16.1（`062ebdb`）原POM和四个普通测试类复现：
原生Maven运行73项全部通过，真实MCP在JDT之前返回
`FAST_TEST_FAILSAFE_CONFIGURATION_UNSUPPORTED: parallel, threadCount`。
这里是项目里无关的Failsafe配置阻断普通Surefire测试，不是编译器/测试本身失败。

本轮删除Probe的两张全项目unsupported测试配置名单，以及Python里单方法特判的
Surefire兼容函数。Probe通过Maven合并/求值各test/integration-test执行配置，保存
同一Build World；独立的`test_execution.py`选择本次运行环境并顺序分组。未增加MCP
参数或action，未改变JDT Worker/编译流程，也未修改`jdwp_adapter.py`。

- Surefire/Failsafe共用环境、断言、工作目录、JVM、argLine、系统属性和额外运行
  classpath接线。properties文件及include/exclude文件进入现有配置快照；选择变化不
  重新Probe/编译。运行条件不同的组使用不同进程，保留总的Runner执行时限与取消机制。
- 迟绑定`@{...}`取准备阶段之后的Maven属性；系统属性合并保持legacy → file →
  variables顺序，保留原支持的两种property XML写法。Windows路径的反斜杠不当作
  POSIX shell转义。没有把任意Maven CLI用户属性传播宣称为完整实现。
- JUnit4 category、JUnit5 tag/engine/配置参数、TestNG groups用实际框架API运行。
  Gradle已有的JUnit Platform tags/engines也接入相同Runner；不声称全部Gradle TestNG
  选项已经由Probe导出。共享UTF-8 Properties写入函数用于Runner与已有Processor设置。
- 开发流程每个配置组一个Runner；Maven并行、多fork、重试等不再一律拒绝，偏离
  已配置策略时返回`not_applied_test_settings`，使用的配置返回`test_execution_ids`。
  不是声称测试已按8线程运行，也不强制关闭JUnit自身配置的并行。
- 明确点名的类/方法不被Maven发现过滤直接丢掉；这些规则用于选择环境。沿用IDE式
  首个相关执行项/默认配置，不运行同一测试的全部CI矩阵。匹配使用导出的规则与共用Ant
  匹配器，支持普通%regex；并非直接打包Maven TestListResolver，Java特有正则仍有边界。
- 自定义provider/classloader、复杂suite XML、其他未映射的实际运行字段仍在选中后
  报告；无关执行项的配置不再作为全局门槛。没有新增集成测试的外部服务生命周期编排。

Probe/Runner资产已重建，Probe fasttest29、两者仍为Java8字节码；Test模型v11首次
重新Probe导入执行配置，不清空JDT编译产物。启动模型及Worker产物没有因此升级。

真实证据：jsoup同四类73项通过；MyBatis默认配置87项、增量/错误恢复/重开继续通过。
混合Surefire/Failsafe测试在各自进程实际断言环境/目录/JVM参数，配置组PID隔离，切换
选择和配置文件更新没有改变class的mtime；无关坏工作目录不阻断单测。JUnit4/5/TestNG
过滤测试包含必须被排除的失败方法，JUnit5扩展实际读取了中文configurationParameters。
四组用例先运行原生Maven对照，再删除原生产物走真实MCP。已有运行配置6组、
Maven/Gradle模块与编译scope16组通过；独立安装wheel的上述四组及两个公开项目通过。
额外Gradle tags/engines用例先原生Gradle再MCP、重开通过。以上是本机macOS证据。
最终常规1008 passed；Maven3.3.9＋JDK8的四组新增执行配置用例通过，独立安装最终
wheel后Maven/Gradle五组通过；wheel/sdist、compileall、定向lint和diff检查通过。

回归：[执行配置MCP](../tests/e2e/test_test_execution_config.py)、
[公开项目](../tests/e2e/test_fast_test_public_resources.py)、
[路由/合并/取消单测](../tests/unit/test_test_execution.py)。旧测试中要求“多类并行字段必须
拒绝”“无关Failsafe必须拒绝”的断言已改为实际运行语义，而不是删掉断言来冒充通过。
参考：[m2e启动配置源码](https://github.com/eclipse-m2e/m2e-core/blob/8407b31375c90431e17cafefc84efcf53c5c25a8/org.eclipse.m2e.jdt/src/org/eclipse/m2e/jdt/internal/UnitTestSupport.java)、
[Surefire系统属性顺序](https://maven.apache.org/surefire/maven-surefire-plugin/examples/system-properties.html)。

### U6：读取已有执行映射，保留必要生成步骤（2026-10-10实测，2026-10-11已review）

已用`edc8963`原入口再次复现：MyBatis3.5.19固定SHA`ee0d4f4`默认配置在准备阶段
先执行格式化/排序，再因OpenRewrite的fork生命周期失败。没有把首次离线仓库ID不匹配
的依赖错误当作该复现；临时settings使用已缓存仓库ID后取得实际插件失败。

当前实现按执行项读取映射，顺序是：有效POM中的m2e pluginManagement配置 →
实际插件JAR内的`META-INF/m2e/lifecycle-mapping-metadata.xml` → joLink默认映射。
匹配group/artifact/version range/goal及参数条件，不按项目名、execution名或`format`
等goal名称猜用途。父POM/Profile由Maven合并；不设置`m2e.version`激活额外Eclipse
profile，不修改用户POM、插件版本或source/target。

- 明确`ignore`才跳过；项目的`execute`可覆盖插件默认`ignore`，未匹配的生成步骤
  保持现有执行。默认resources/testResources与必要生成器仍运行。
- formatter、impsort、license使用它们自己发布的ignore声明。旧OpenRewrite5.47.1
  没有该声明，因此增加一份joLink默认XML映射，仅覆盖run/runNoFork/dryRun/dryRunNoFork；
  这是明确的产品默认规则，不宣称是自动识别任意Mojo用途或Eclipse自带的规则。
- whitespace插件实际声明execute，仍执行。不能把这轮描述成“所有格式化任务都不跑”。
- Fast Test结果和摘要返回`skipped_build_steps`；launch warnings说明跳过的步骤，
  完整原因记在Maven准备日志。信息随现有缓存持久化，不新增action、用户参数或环境开关。
- Probe升级fasttest28，仍为Java8字节码、无新增运行依赖。Fast Test模型v10、启动模型
  v7让旧模型重新Probe一次以应用新策略；不删除JDT缓存，说明字段不参与编译身份。
  普通缓存命中不再读取插件JAR，跳过项的源码目录也不新加入准备输入扫描。

实际结果（本机macOS）：

- MyBatis原POM/默认profile/原依赖：JDT FULL编译1316份源码、0 errors，所选87项
  全部通过。未使用`-P!format,!license`或`-Dlicense.skip=true`，原始checkout保持clean。
- 无改动热复用、跨MCP重开通过；临时修改一个测试断言产生预期1项失败，插入语法错误
  返回编译诊断，恢复后87项再次通过。三次JDT实际均INCREMENTAL、1个编译单元，
  Worker编译约0.5秒；这些不是整次测试耗时，也不是公司项目性能保证。
- 通用自定义插件：同一个goal既用于生成也用于检查，参数条件只跳过检查；未知生成
  goal继续执行。项目/Profile/父POM三组真实MCP验证版本/坐标/goal不匹配、execute覆盖、
  fork跳过与未跳过、输入变化、错误恢复、缓存重开及HTTP启动，均通过。
- Maven3.3.9＋JDK8同样三组通过；Maven3.9.11＋JDK17通过。独立安装wheel后，上述
  三组和MyBatis冷/热/重开四组通过；MyBatis增量/错误恢复也用安装包重新验证通过。
- 常规995 passed。已有ANTLR单模块/Reactor、模板生成3组通过；资源复用4组通过，
  已记录的同文件多goal覆盖仍为1个xfail。Maven模块及main/test配置回归13组通过，
  另3组Gradle scope回归通过。wheel/sdist、定向lint、compileall、diff检查通过。

**保留的性能点**：MyBatis的whitespace execute把整个`src`声明为准备输入，实际
改Java时会再Probe一次，然后复用JDT状态增量编译；无改动不会反复Probe。本轮保留插件
明确的execute语义，不把它悄悄改成ignore。这是后续准备开销优化，不再是U6原来的阻塞。

本轮仅接入上述XML执行映射，不复制完整m2e：外部映射包、POM处理指令、Eclipse
configurator代码/工作区设置等未接入；非ignore动作继续原生准备路径，不等于执行了
对应Eclipse configurator。仍需要fork且未声明忽略的生成链继续报原错误，没有一概跳过。

回归：[通用执行映射MCP](../tests/e2e/test_maven_preparation_mapping.py)、
[MyBatis公开项目MCP](../tests/e2e/test_fast_test_public_resources.py)、
[既有生成器](../tests/e2e/test_maven_source_preparation.py)。
参考：[m2e映射说明](https://eclipse.dev/m2e/documentation/m2e-execution-not-covered.html)、
[已核对的m2e源码](https://github.com/eclipse-m2e/m2e-core/blob/8407b31375c90431e17cafefc84efcf53c5c25a8/org.eclipse.m2e.core/src/org/eclipse/m2e/core/internal/lifecyclemapping/LifecycleMappingFactory.java)、
[OpenRewrite goal语义](https://docs.openrewrite.org/reference/rewrite-maven-plugin)。

### U4：检查与编译分开，共用参数映射（2026-10-10，已review）

Maven/Gradle继续由原生Probe求值配置，共用`compiler_profile.py`分类，不按项目名称、
目录或Gradle Provider实现类分支。标准`-Xplugin:ErrorProne`检查模式及其检查选项、
javac执行策略参数不交给ECJ；`-processor`、Processor Path、`-A`和`-parameters`保留。
不能删除整条annotationProcessorPath：同一加载路径上可以同时存在真正的代码生成器。
本轮没有扩成任意javac插件执行器，也没有修改Worker、Java Probe或`jdwp_adapter.py`。

- Fast Test完成结果和精简摘要返回`skipped_compiler_checks: ["Error Prone"]`，提示正式
  构建/CI仍需执行检查；launch的warnings返回同一说明。没有使用这类检查时不增加字段。
- 信息写入现有Build World缓存，重开MCP仍可见；仅改变检查严重级别不会改写JDT class。
  启动模型缓存从v5升为v6，让旧的静默跳过模型重新Probe一次，不删除已有JDT产物。
- `-XepPatch...`自动改源码模式、`@argfile`、未知插件/未知选项不认作“仅检查”。它们
  仍留在公共分类器的 unresolved 结果中；当时的拒绝逻辑已被后续原生编译路径改变，
  原地改写问题见上方 12 月 13 日记录。
  Maven Runtime原有路径对部分未映射参数并没有统一拒绝，本轮未另加通用拦截层，
  因此不能把本项写成“所有入口已验证任意编译插件语义”。
- TestNG真实冷启动同时暴露一个简单共用bug：test-only上游工程尚未输出class，
  Python先`resolve(strict=True)`而报FileNotFoundError。改为保留路径，交给既有JDT
  工程依赖解析，不建立假目录、不吞掉真正的缺失库诊断。补充仅测试依赖上游的
  Groovy/Kotlin DSL多模块MCP回归。

实测依据：原生javac运行Error Prone因`DeadException`失败；同一fixture经joLink可
完成Maven/Gradle测试和HTTP启动，并明确说明检查未执行。共存的真实APT、生成代码、
`-A`、反射可见参数名、增量更新、无变化复用、配置重导出和跨MCP缓存重开均通过。
patch模式仍被Fast Test拒绝，源码未被改写。常规回归990 passed；最终新增Maven/Gradle
用例与补强后的Gradle模块回归共5组通过；前一轮含既有Maven模块共9组通过。
独立安装wheel后新增的Maven/Gradle两组再次通过；wheel/sdist、compileall及diff检查通过。
回归入口：[检查跳过MCP](../tests/e2e/test_skipped_compiler_checks.py)、
[Gradle模块MCP](../tests/e2e/test_gradle_modules.py)、
[参数分类](../tests/unit/test_compiler_profile.py)、
[缓存恢复](../tests/unit/test_build_configuration.py)。

原始开源项目复测（JDK17、业务源码与依赖版本未修改）：

| 项目与版本 | 修复前真实MCP | 本轮真实MCP |
|---|---|---|
| TestNG `9665805`，asserts | `GRADLE_COMPILE_CONFIGURATION_UNMODELED` | 所选70项，69通过、1跳过；跨MCP恢复也通过。原生Gradle同为69通过、1跳过 |
| TestNG `9665805`，core | 同上 | 干净副本已进入JDT FULL，6条诊断指向未生成的Kotlin/Groovy输出；原生Gradle所选16项通过。见U14 |
| Mockito `7834859`，core | 同上 | 干净副本JDT FULL有2条build path诊断，根因是未生成`build/generated/resources/inline`。原生生成资源后再跑MCP，所选23项21通过、2跳过，与原生一致；不计为干净项目完整支持。见U13补充 |

测试使用独立副本，离线缓存缺失的依赖先按原坐标补齐。仅调整测试副本的仓库地址，
让Gradle读取本机依赖，禁止Build Scan上传；不改变Processor/Java版本/业务代码以求通过。
Mockito副本缺少Git tag，原生构建派生版本为`0.0.1-SNAPSHOT`，源码仍为上述固定SHA。
修复前对照使用`d7fd335`源码，不能把此前依赖下载失败算作产品拒绝证据。

语义依据：[Error Prone flags](https://errorprone.info/docs/flags)、
[安装方式](https://errorprone.info/docs/installation)、
[patching模式](https://errorprone.info/docs/patching)。支持的是通用的参数语义接线；
目前已确认并实测的javac检查后端是Error Prone，不声称未知插件一概可跳过。

### 测试运行配置：复用同一个Build World与Runner（已提交d7fd335）

修复前真实MCP拒绝Maven的这组Surefire配置。代码链路还存在两个共用问题：Runner
在调用者JVM参数后强行加`-ea`，覆盖关闭断言的意图；Gradle的环境删除在转换时丢失，
随后启动进程又继承父环境。不是JUnit/TestNG本身无法使用这些配置。

本轮没有新增tool/action/参数，没有修改`jdwp_adapter.py`：

- Maven Probe导出`workingDirectory`、`enableAssertions`和私有环境覆盖字典，使用
  Maven自身的goal配置合并及表达式求值。Gradle复用原有Test任务导出，两边都接入
  现有`JavaTestBuildWorld`、缓存和公共Runner。
- 环境覆盖字典用null表示删除，用空字符串表示设置为空。公共ProcessSupervisor
  执行这种差量合并，不修改joLink自身环境，不把null转换为字符串`None`。
- 缓存只保存明确覆盖，不保存整个宿主环境；构建JDK的基础PATH/JAVA_HOME在恢复
  Runner配置时重建。Maven配置文件中的环境引用记录名称及摘要；只改普通继承变量
  不会因此重新Probe。Gradle已有输入跟踪边界未扩成任意脚本依赖分析。
- 断言默认在前、项目JVM参数在后，`enableAssertions=false`映射到`-da`；保留JVM
  原生的类/包级断言参数顺序，不为框架新增分支。
- 缺失工作目录由Runner创建；已有普通文件/不可创建目录返回结构化错误。还对照
  原生Surefire确认：显式目录表达式无法解析时应报配置错误，不能偷偷选择默认目录。
  仅测试配置无效不影响应用的main启动。

运行字段不加入编译身份；配置修改和跨MCP恢复时，回归直接比较JDT class文件mtime，
确认没有重新编译。Test模型缓存升为v9补齐这份运行配置；Probe内部坐标升为fasttest27，
仍为Java8字节码。JDT Worker与Java Test Runner JAR本身未改。

本机验收：常规973 passed；运行配置矩阵6组（Maven单模块/Reactor、Gradle、JUnit4/5/
TestNG、直接/execution/Profile配置）先通过原生构建，再通过MCP。独立安装最终wheel后
7组通过，含目录配置错误及应用启动不受影响的回归。Maven3.3.9+JDK8的5组正向配置和
目录错误用例通过；测试依赖/原生测试provider先准备到对应本地仓库，之后执行离线回归。
既有Maven/Spring/Processor回归16组、main/test与Runner排序12组、Gradle模块/资源/
JDK共享流程12组通过。公开java-diff-utils的核心子模块41项、jgit子模块3项也通过真实
MCP的冷启动、复用与重开。本轮为macOS证据，不替代Windows实际运行。

通用验收包含：覆盖/删除/空值、同名排除与显式赋值、普通继承、环境表达式引用变化、
中文/空格与相对工作目录、false→true断言、argLine的显式`-da`、配置错误后恢复、
运行配置改变但class不变、跨MCP缓存重开。先用原生Maven/Gradle执行同一批独立断言，
再用真实stdio MCP。Gradle原生Test要求目录已存在，原生对照先建目录；MCP侧将其删除，
另验证Runner创建目录的行为。没有用仅检查JSON字段来代替实际测试结果。

回归入口：[运行配置真实MCP](../tests/e2e/test_test_runtime_configuration.py)、
[缓存单测](../tests/unit/test_build_configuration.py)、
[真实子进程环境单测](../tests/unit/test_process_supervisor.py)、
[Gradle模型单测](../tests/unit/test_gradle_test_build_world.py)。
原生语义依据：[Surefire参数](https://maven.apache.org/surefire/maven-surefire-plugin/test-mojo.html)、
[Surefire3.2.5进程配置源码](https://github.com/apache/maven-surefire/blob/surefire-3.2.5/maven-surefire-common/src/main/java/org/apache/maven/plugin/surefire/booterclient/DefaultForkConfiguration.java)。

迟绑定argLine、多个Surefire/Failsafe执行项的完整调度、并行/重试/多fork不在本轮；
不能将本轮三个运行字段的接通表述成“完整复刻Surefire”。U4/U6等后续顺序不变。

### 资源准备：不改写相同输出（本轮修复，仍有一个窄边界）

真实MCP复现：Test已经编译并复用 → 冷启动应用 → 不修改任何源码/资源再跑Test，
却多出约2316ms的Bootstrap。根因不是Java改动，而是`ResourcePreparation`每次清空
持久资源目录，再无条件复制到原生输出；两份模型观察到的mtime因此互相失效。

本轮让Resources Plugin先输出到本轮临时资源目录，再同步到原有持久目录和原生
target输出：内容相同不覆盖，内容不同才复制，已删除资源按现有输出清单清理。
比较使用Java8流式读取，缓冲区固定，不引入额外依赖或把整个资源读进内存。
成功和异常退出都清理本轮临时目录；没有复制JDT class树、增加发布事务或共享模型服务。
后续准备goal仍能读取原生资源路径，原Maven执行顺序不变。

这不是合并launch/Test的Build World：两个入口首次仍分别取得所需模型。修的是一方
准备相同资源后，另一方被迫重复准备。内容比较只在实际Maven准备阶段执行，普通无改动
测试仍使用原stat检查，不新增每次请求的内容哈希或扫描。Python缓存规则未放宽。

本机证据：

- 先Test后launch、先launch后Test，单/多模块4组：连续互相调用与MCP重开后，输出
  字节及mtime保持不变；热Test不再Bootstrap，重新launch复用Probe模型。
- 仅触碰资源源码mtime后，重新准备仍不改写相同输出。真正修改内容（包括同大小替换、
  大于16KiB的二进制末尾变化）能到达原生文件和HTTP响应；空文件、class测试数据保留。
- 资源过滤、删除、输出缺失恢复、准备失败后恢复、ANTLR/模板生成5组通过；过滤文件
  缺失时不清空既有成功资源，本轮临时目录正常清理。不据此宣称任意准备失败都有回滚。
- 更新的资源复用/源码过滤合计11组通过；Gradle资源及显式JDK选择4组通过。
- Maven3.3.9+JDK8的资源复用/资源行为6组通过；Maven3.9.11独立安装wheel后同样6组
  通过。Probe仍为Java8字节码，内部分发坐标升为fasttest26，未改公开版本号/协议。
- 常规回归967项通过，wheel/sdist构建通过。以上是本机macOS，不替代Windows实测。

**剩余实测边界**：`resources`先写A、后续`copy-resources`覆盖同一个文件为B。
下一次准备仍要经历A→B，最终内容相同但mtime改变，仍会重复Probe（约2064ms）。
测试和HTTP结果均为正确的B；这是性能/复用缺口，不是编译失败或错误业务输出。
不能直接删掉中间同步，因为后续goal可能读取原生输出。暂未增加中间文件版本管理，
已保留仅针对这一已确认现象的xfail；其他错误仍正常报失败。

回归入口：[资源复用真实MCP](../tests/e2e/test_maven_resource_reuse.py)、
[资源行为/异常清理](../tests/e2e/test_fast_test_environment_resources.py)。旧源码过滤
回归中“先额外跑一次Test预热”的绕行已改为直接断言冷launch不会使Test重复Bootstrap。

### 子模块入口：区分Maven构建根与目标模块（本轮修复）

原复现是`project_path=reactor/app`：joLink以`app/pom.xml`开始整个Maven session，
同级library未进入reactor，导致缺少本地上游依赖或使用仓库里的旧JAR。根目录入口能通过。
启动有同类入口问题，本轮与Fast Test共用修复，不只改测试路径。

现在的流程：沿祖先POM中的模块声明找到聚合根 → 从根选择Wrapper并运行原Probe →
仍将用户选中的app作为target → 复用Probe已有的依赖解析及JDT多工程编译。
不执行Maven compile/install，不把所有模块都编译，也不修改用户POM或源码。

- 共用一个`maven_build_root()`；不会因为存在上层POM或继承parent，就把无关工程当成
  聚合根。支持字面模块路径、跳层目录、嵌套聚合和Profile里的模块声明。
- Profile是否激活、依赖关系与编译模型仍由Maven处理。这里不自动启用Profile，
  不实现属性表达式求值；依赖动态module路径或不在祖先目录的聚合器仍未覆盖。
- `project_path`、目标模块、Runner/应用工作目录的原语义不变，只调整Probe构建入口。
  启动仍使用调用者的主类/启动配置，不新增MCP参数，也不改JDWP adapter或Worker。
- 根POM及根`.mvn/maven.config`、`jvm.config`、`extensions.xml`进入原缓存输入。
  子模块入口能感知根配置修改；旧缓存缺少这些记录时重新Probe。没有新增缓存格式、
  清空编译目录或加入源码/JAR全量扫描。

实际回归覆盖根/子模块入口、三模块传递依赖、上游test-jar、错误恢复、增删源码、
restart实际输出、MCP重开、嵌套聚合、根Wrapper、Profile激活与根配置A→B刷新。
无关模块故意放置坏源码，确认没有顺便编译它；旧WAR子模块预期失败已转为正常验收，
不再保留xfail。测试均使用新的真实stdio MCP进程。

另从官方源码重新下载java-diff-utils 4.12（`0fd3bd8e061eed09dbb937c8ab9ba0969ba12264`）：
直接选择核心子模块，所选41项通过；直接选择依赖该模块的jgit子模块，所选3项通过，
均验证冷编译、无改动复用和MCP重开。jgit同样3项在原生Maven reactor中通过。
MCP用例使用不含target的源码副本，未改业务代码/依赖，没有先install上游；
本机只通过显式临时settings选择依赖镜像。

本机常规回归967 passed，158项需显式启用的集成测试未混入这个数值。wheel/sdist
构建成功；独立安装wheel后，嵌套/Profile根配置与WAR子模块的4组真实MCP回归通过，
包括此前失败的未安装上游依赖路径。单元测试还覆盖未聚合的继承parent、无关上层POM、
根配置新增/修改及旧缓存刷新。Python编译、新增测试lint与diff检查通过。
最终源码环境回归：Maven模块/源码过滤/根配置/配置刷新15组通过，Gradle模块和
Maven/Gradle应用JDK共享流程6组通过；没有跳过此前的子模块失败来获得绿色结果。

回归入口：[发现与配置单测](../tests/unit/test_maven_reactor.py)、
[实际缓存加载单测](../tests/unit/test_build_configuration.py)、
[根配置/嵌套真实MCP](../tests/e2e/test_maven_child_entry.py)、
[三模块真实MCP](../tests/e2e/test_maven_modules.py)、
[公开项目真实MCP](../tests/e2e/test_fast_test_public_resources.py)。

下节的源码过滤/WAR记录属于上一轮；其中子模块入口的xfail是修复前证据，不代表
当前仍未修复。资源时间戳的普通场景已在2026-10-08继续修复；同目标多goal覆盖的
剩余复用缺口见上节。

### m2e对齐第一批：源码过滤与WAR测试

- Maven Probe已经导出Maven解析后的effective model。本轮从现有main/test scoped
  model分别读取`includes/excludes`和`testIncludes/testExcludes`，保留父POM、profile、
  execution及属性插值后的值。不把main规则误用到test，也不另写一套POM发现机制。
- 普通Ant路径规则（`*`、`?`、`**`）按**各原始source root下的相对路径**匹配，再做
  joLink已有的package目录映射。FULL、增量扫描、显式source hint、持久化恢复共用一个
  选择器；被排除文件不读取内容、不进入私有源码镜像。新增/删除规则走既有配置失效流程。
- 无规则的模块不增加空规则字段，保持原来的编译身份。Test模型缓存升为v8、启动缓存
  升为v5，旧模型首次重新Probe以补齐字段；不删除JDT缓存或下载缓存。实测普通无过滤
  项目的旧schema重新Probe后，仍使用原class文件，没有重新编译；另将a8真实jar Reactor
  缓存交给本轮代码，原有3个class的路径与mtime也均保持不变。
- Probe选测试模块时不再只接受`jar`。WAR里的JUnit测试使用相同的JDT和Runner路径；
  并非新增WAR部署功能，不负责打WAR包、部署外部Tomcat或执行容器部署插件。
  本轮未宣称所有自定义packaging、多个不同compile execution或Maven特殊regex规则均已验证。

对照依据：[m2e源码固定版本](https://github.com/eclipse-m2e/m2e-core/blob/66500f4ff361757de9f244a03ed76c73284cb6d2/org.eclipse.m2e.jdt/src/org/eclipse/m2e/jdt/internal/AbstractJavaProjectConfigurator.java)。
m2e给JDT source entry配置main/test各自的inclusion/exclusion；joLink因为有package布局
归一化，在原始目录筛选后再映射到自己的JDT工程，并未照搬IDE/UI或新增Worker协议。

本轮macOS证据：

- 原生Maven能通过、旧joLink会编译到被排除坏文件的最小复现，现在通过真实stdio MCP。
- 4组单模块/Reactor、jar/WAR、公共配置/execution/profile场景，覆盖父POM继承、
  main/test独立、增删文件、无效编码的排除文件、显式hint、规则切换、启动HTTP、restart
  新内容和跨MCP重开；另测两个WAR模块同名测试的歧义与独立模块显式选择。
- [Spring Framework Petclinic固定版本](https://github.com/spring-petclinic/spring-framework-petclinic/tree/09351b3ee0bd5aec2d480c0280e84700978f56d3)
  是真实WAR项目，Java17/Spring7/JUnit6。原生Maven全部75项通过；joLink从不含target的
  源码副本FULL后，同样75项通过，并验证无改动复用与MCP重开。覆盖MVC、JDBC/JPA、
  Spring Data及H2，不修改项目源码/POM/依赖；本机使用显式临时Maven镜像配置。
- 既有Maven模块/源码生成/布局/Processor回归20组通过；Gradle模块/构建逻辑、资源与
  JDK选择等共享流程16组通过。新回归已沉淀，不只保留一次手工日志。
- 常规测试948 passed，153项需显式开启的集成用例未计入；Python编译、新增测试lint
  及diff检查通过。wheel/sdist构建成功，独立安装wheel后，公开WAR的75项测试及
  冷/热/跨MCP复用再次通过；未用工作区的editable安装代替发布包验证。
  独立安装后的本轮过滤/模块选择/schema刷新用例6 passed、1 xfailed，后者就是下述
  尚未修复的Reactor子模块入口问题，不计作通过。

入口：[过滤与模块选择真实MCP](../tests/e2e/test_maven_source_filters.py)、
[匹配与恢复单测](../tests/unit/test_source_selection.py)、
[公开项目真实MCP](../tests/e2e/test_fast_test_public_resources.py)。
公开WAR用例通过`JOLINK_TEST_WAR_PETCLINIC`指定本地checkout；不把第三方源码放入仓库。

上一轮额外发现（子模块入口已在2026-10-07后续修复）：

1. **显式Reactor子模块入口遗漏上游**：从聚合根选择测试能够导出上游，但直接把
   `project_path`指到子模块时，Maven session可能只有该子模块；未安装到本地仓库的
   sibling依赖随即解析失败。保留真实MCP预期失败用例，仅对已确认的缺少上游依赖
   错误标记xfail，其他错误仍失败。后续应分开“聚合build root”和“目标module”，
   不是要求用户先`mvn install`，也不是WAR编译器问题。另用`eec9429`原代码/Probe24
   的jar Reactor复现同样现象：根入口通过，子模块入口缺少`example:lib:jar:1`；确认
   不是本轮移除jar限制引入的回归。
2. **启动/Test共享资源准备的mtime**：冷启动重新准备资源后，已缓存的Fast Test可能
   因处理后资源时间戳变化而再次Probe。实测预热到同一资源状态后，仅改排除Java文件
   不再Probe/编译。此为已有资源缓存协调问题，不把它归因于源码过滤。

测试运行配置中的环境变量、工作目录和assertions已在2026-10-09接入。后续m2e对齐
仍待讨论：延迟argLine及更多测试运行策略、
生命周期准备策略（与U4/U6相交）、Toolchains/自动JDK选择、JPMS/preview/multi-release及
多个compile execution、插件增量输入，以及独立工程之间的依赖与显式刷新。没有将这些
项目作为本轮新增拦截，也不把m2e的IDE功能列表全部当成joLink必须实现的待办。

### 0.1.0a8基线（2026-09-29）

此前 `main` 的 `4dc7a70` 已包含U11与U10，且已推送。本轮提交补齐
启动/Fast Test的执行环境选择及原生资源准备，已完成review，详见下节。
没有重新跑完整开源项目矩阵。
“已提交”不自动等同于用户已经安装到该修复或公司原项目已经完成验收。

继续沿用原 U 编号，区分：仍阻断使用、用户暂缓的兼容项、已实现但待专项回归、
尚未取证的反馈。常见项目被拒绝仍是产品缺口，不能以“安全拒绝”代替支持。
U11和本轮选定的U10分别记录在下方，不改变其他事项的暂缓决定。

### 本轮：启动/Fast Test执行环境与测试资源（已修复）

公司Agent已经主动调用joLink，但Petclinic被JDK/Maven/镜像选择挡住；
java-diff-utils要先手工准备target/test-classes，才能通过读取磁盘资源的测试。
这两项属于产品接线缺口，不是继续加重Agent提示词，也不是要求业务项目改测试。

本轮新增`java_home`、`maven_home`、`maven_settings`，选择贯穿执行和现有缓存。
启动入口也接入`maven_home`、`maven_settings`与独立的`build_java_home`，restart继承；
启动的`java_home`仍仅选择应用JVM，不改变原语义。
Maven/Gradle执行实际资源处理，保留过滤、目录映射及原生文件路径，Runner读取
处理后的资源；Java-only继续JDT增量，不重新准备。实现、回归入口与剩余边界见
[执行环境与资源准备](fast-test-environment-resources.zh-CN.md)。

目前公开项目证据：原版java-diff-utils 4.12所选41项通过，原版Petclinic
`818c413`所选14项通过，Spring gs-testing-web的Gradle9.3.1所选2项通过。
均通过真实stdio MCP；本机中央仓库403，使用临时镜像配置后完成，没有升级项目依赖。
不是公司修改后的51/17项测试，也不代表完整项目所有任务均已验证。

### 当前待办

| 编号 | 当前状态 / 问题 | 已有证据与边界 | 后续落点 |
|---|---|---|---|
| JPMS | 基础闭环及已复现的重开FULL已修 | 修复JDT State空限集及多AddReads读写；模块描述符不再误入HotSwap。单/双模块多次重开严格增量已验证 | 高级模块组合、版本元数据及完整平台矩阵仍未宣称支持；升级旧Worker状态正常重建一次 |
| U2 | 已定位、用户暂缓：Guava泛型兼容 | 原生Maven4274项通过；独立ECJ复现与MCP相同的14条诊断，分四类并有不依赖Guava的最小样例。ECJ3.25仍报13条，3.46.100仍报14条 | 不是Probe/源码映射接线；需处理ECJ类型推断/捕获转换。先保存最小复现及strict XFAIL，不改产品或引入javac回退 |
| U4 | 已接线、已review：Error Prone检查跳过 | Maven/Gradle共用参数分类，保留真正APT，启动/测试明确说明检查未执行；TestNG asserts的70项所选测试通过。Mockito/TestNG core已越过参数拦截，后续问题见U13/U14 | 不执行javac检查本身；正式构建/CI继续负责。其他未知插件未一概忽略 |
| U5 | 用户暂缓：Checkstyle注解位置差异 | 新ECJ的5条错误已在独立ECJ、原生Eclipse Java Builder复现，涉及泛型方法类型参数后的注解归属；不是已修复的源码目录映射问题 | 保留最小样例与原诊断，详见[升级记录](jdt-346-upgrade.zh-CN.md)；本轮不改源码、不屏蔽错误 |
| U6 | 已修复、已review：MyBatis准备阶段阻塞 | 默认配置下依执行映射跳过检查/重写步骤，main8/test17、1316源码FULL及87项所选测试通过，增量/错误恢复/重开通过；没有关闭profile | whitespace明确execute仍会使Java变化额外Probe；仅保留为准备开销优化，不把它混成原阻塞未解决 |
| U8 | 用户暂缓：Lombok1.18.20兼容 | `@Builder(toBuilder=true)`等部分用法依赖旧ECJ内部接口；不代表所有Lombok注解都失败 | 后续单独研究旧版本支持；不自动升级业务依赖、不增加整版本拦截 |
| U9 | 已实现：已加载/未加载类分开应用 | 普通及上游类可HotSwap/首次加载；全未加载返回class_output。命名模块新增包按真实JVM约束重启 | 已覆盖Fast Test隔离、加载/初始化观察、错误恢复及重开；不等同于框架重新扫描或任意自定义加载器支持 |
| U12 | 已接入已知及原生冷发现的常规本地配置 | Maven保留rawModel对照；Gradle脚本/descriptor与buildLogic实际生产任务记录消费基线；四路径共用校验 | 不是任意扩展/远端I/O/整段模型构造的原子事务；旧模型缓存重新Probe一次，不清编译产物，详见顶部续篇 |
| U13 | 已修复已复现的两类问题：额外输出、原地改写 class | Mockito 所选 23 项与原生相同；上游/main/test 定制的编译动作通过 Fast Test 和应用实际行为验收 | 不承诺未声明输入与每次都需要执行的外部副作用 |
| U14 | 普通 Gradle JVM 混编已接入 | 纯 Java 保留 JDT；混编任务归 Gradle、测试和应用使用隔离产物。TestNG 原阻塞选择冷/暖均 16/16 | 平台、混编 JPMS、自定义任务/变体与隐藏输入仍有边界；不等于已实现 U13 |
| U15 | 已修：原始源码Lombok配置来源 | 通过Lombok原生解析器按原路径读取，配置变化驱动增量；芋道原639诊断消失，所选测试冷/暖1/1 | 已覆盖目录/导入/多根/main-test/模块/重开，并交叉验证应用启动及restart；APT新生成源码另列U19 |
| U16 | 已修：旧Maven显式APT路径解析 | 避免调用旧插件API realm不可见的Aether工具类，保留原runtime范围语义；3.3.3/3.3.9/3.9.11双链路通过 | 原生Maven继续解析仓库/依赖/exclusions；未泛化到所有Maven/JDK组合 |
| U17 | 已修：单个绝对文件参数变化跟踪 | 共用CompileSession按工程跟踪-A文件状态；修改/缺失/恢复/重开及参数删除已交叉验证 | 输出型参数额外编译经用户确认暂留为性能优化；未覆盖任意隐式I/O及相对路径/目录/路径列表 |
| U18 | 已修：目录及归档资源读取 | 目录/JAR/ZIP资源按原始sourcepath读取，查询路径及外层归档进入共享跟踪；双链路验证 | 保留main/test、顺序、编码及显式空值；APT模块路径组合、任意I/O及归档隐式Java编译未宣称支持；基础JPMS见独立条目 |
| U19 | 已修：APT新生成Lombok源码的配置来源 | 按原生main/test生成目录映射，使用Lombok原生目录解析并跟踪同轮新增配置作用域 | Fast Test与HTTP启动/restart交叉验证配置变化、失败恢复及重开；不包含U17/U18 |

U11、U10、U4、U6均已提交，不再作为待实现项。
后续可讨论 U14 普通 JVM 范围以外的组合，以及已缩小复现的 U2 编译器问题。
必要源码生成（如ANTLR）与可留给正式构建的质量检查不能混为一类。用户已明确暂缓的
事项继续保留，不因这次更新文档就自动开展实现。

U13历史复现（已声明输出部分已于 2026-11-20 修复）：Mockito的`copyMockMethodDispatcher`依赖`compileJava`，把编译后的
`MockMethodDispatcher.class`复制/重命名为`.raw`，写入额外SourceSet输出目录。
当时Probe准备`processResources`，不会执行这条编译后资源链；新副本因此缺少目录，
JDT test工程报告build path错误。不能简单把所有额外输出当普通资源忽略；这个文件是
Mockito inline mock的实际运行输入。本轮只定位记录，不扩展编译后任务调度。

### U10：本地Gradle引用脚本跟踪（2026-09-28，已修复）

修复前通过真实MCP再次复现：根build文件、Java源码和测试均不修改，只改嵌套引用
脚本的资源目录、测试属性与`-parameters`设置，Fast Test仍使用旧模型，独立预期为B
的测试失败。原因是这些实际应用的脚本没有进入Probe导出的配置文件清单。

本轮在Gradle Probe中监听`ApplyScriptPluginBuildOperationType`事件，读取Gradle已经
解析出的本地文件路径，合并到现有`configurationFiles`。不解析`apply from`字符串，
不靠扩展名或全仓库扫描找脚本，不增加MCP参数。使用的是Gradle内部构建事件接口，
已实际验证7.4.2、8.10、8.14；后续Gradle升级要继续跑这些回归，不能据此保证所有版本。
对应[上游事件实现](https://github.com/gradle/gradle/blob/v8.14.0/subprojects/core/src/main/java/org/gradle/configuration/BuildOperationScriptPlugin.java)。

- Groovy/Kotlin DSL、变量拼接、嵌套引用、项目外文件、空脚本和非标准扩展名均有回归。
  空Groovy脚本不会产生普通脚本执行监听事件，实测确认选用的“应用脚本”事件能记录它。
- 清单随现有Build World保存，launch、运行中restart和Fast Test共用原配置比较。
  配置不变不启动Gradle；也不新增源码、class或依赖JAR扫描。
- 新增/切换脚本引用后重新记录清单；旧引用移除后不继续影响缓存。测试中的未应用脚本
  位于既有固定配置目录之外，不被新增跟踪机制纳入；原有固定配置目录跟踪保持不变。
- 排除joLink自己的临时init脚本，构建结束移除监听器；成功、脚本删除失败及恢复路径
  均经过真实Gradle，避免临时文件或上一轮监听数据导致反复重新Probe。
- `buildSrc`和included build的构建逻辑脚本也有行为验证。这里不代表已经支持
  composite业务依赖产物映射，也不代表U13的编译后处理已经接入。

旧Gradle模型已跟踪Probe lock文件；分发产物更新后会按原机制重新Probe，补齐实际脚本
清单。不删除缓存目录、不升级缓存格式；JDT workspace是否需要FULL仍由原身份决定。

本轮macOS验收：

- 新增5类真实MCP用例，在Gradle7.4.2、8.10、8.14分别通过，共15组，包含HTTP内容、
  Java反射编译参数、Fast Test结果、文件删除/恢复、引用切换、跨MCP重开与不变复用。
- 既有Gradle构建逻辑和多模块回归5组通过；另外2组构建逻辑引用外部脚本的用例通过。
- 单元测试覆盖启动/Test缓存的内容修改、同mtime/size修改、删除、恢复和活跃模型基线；
  常规回归912 passed，132项需显式开启的MCP/JVM用例未混入此结果。
- wheel/sdist构建成功；独立安装wheel后，真实MCP的嵌套脚本修改/重启/Test用例通过，
  确认实际使用的是site-packages内的新版Probe产物，而非源码目录。
- 当前客户端连接的joLink MCP也完成A→B与无改动复用：仅修改被引用脚本后，测试
  读到新的资源/系统属性；无改动再跑约150ms，freshness约1.4ms。仅为本机小样例，
  不作为企业项目性能保证。新增/修改测试lint、Python编译及diff检查通过。

回归文件：[真实MCP脚本用例](../tests/e2e/test_gradle_script_inputs.py)、
[构建逻辑用例](../tests/e2e/test_gradle_build_logic.py)、
[缓存单测](../tests/unit/test_gradle_script_input_cache.py)。

仍未覆盖：远端URL内容变化、脚本通过普通文件读取/目录条件间接依赖的其他输入，
以及首次未执行某个`apply`分支、之后仅新增条件文件的情况。它们继续属于“隐藏/远端
配置输入”边界；本轮没有把任意Gradle配置依赖宣称为完整跟踪。U12的Probe中途编辑
窗口、U13的`compileJava.doLast`均未处理，也未改变它们的原有验收结论。

### U11：已修复（2026-09-27）

`3102b49`已经修了应用JDK、启动参数和主类/模块变化。本轮补齐的是构建选择的
缓存与运行路径，不重新实现启动流程。

修复前用真实stdio MCP再次确认了两层问题：

1. settings-A/B、POM和Java源码内容全部不变，只改IDEA选项：启动仍返回A，
   Fast Test仍使用A的系统属性/资源，独立预期为B的测试失败。
2. 补上Probe缓存比较后，只切Profile，资源已经变B，但新的`-parameters`编译设置
   没有使旧JDT workspace失效。HTTP反射返回`B|false`，预期为`B|true`。

本轮实现：

- 启动与Fast Test共用`build_preferences_key()`，比较Maven/settings/local repository/
  Profile选择和实际影响构建的SDK引用、对应目录。忽略应用启动JRE/参数、无关SDK及警告。
  Gradle不因无关Maven settings/Profile变化而重新准备。
- 如果Maven/Gradle构建本身选用了IDEA项目SDK，改变该SDK也是构建变化，应重新Probe；
  单纯修改`java_home`、启动配置的JRE或启动参数不因此使编译缓存失效。
- 启动缓存命中前比较选择；重新Probe时，把同一构建选择纳入已有workspace身份，避免
  新Profile模型继续使用旧编译选项。配置不变仍走原缓存，不增加源码/class扫描。
- Fast Test把Probe所用选择随模型快照保存；活跃模型与磁盘模型分别比较自己的基线，
  不借另一个会话写入的新磁盘记录为旧Worker背书。
- 活跃应用的restart也复用现有配置变化检查，构建选择变了就走已有重新启动/Probe路径；
  不继续在旧模型上编译。`jdwp_adapter.py`只多传一份快照字段，未增加构建编排逻辑。

缓存升级：启动缓存继续读取已有选择字段，不全量作废。旧Fast Test v5没有保存这份
基线，升为v6后首次重新Probe；JDT workspace和下载缓存不删除，是否重新编译由现有
workspace身份/持久状态决定，不承诺任意模型变化都无需FULL。

回归入口：[单元测试](../tests/unit/test_build_preferences.py)、
[settings/Profile真实MCP](../tests/e2e/test_build_preferences_mcp.py)、
[应用JDK回归](../tests/e2e/test_project_launch_jdk_mcp.py)。已覆盖单模块/Reactor、
launch/restart/Fast Test、A→B→A、跨MCP切换与不变重开，以及真实HTTP/测试结果和
编译参数反射；不是仅断言`probe_cache_reused`标志。

本轮提交前本机验收（macOS）：

- 常规测试899 passed；125项需显式开启的MCP/JVM测试未混入此结果。
- 最终定向真实MCP：12组U11场景＋3组既有Maven/Gradle应用JDK场景，15 passed。
  另有既有settings内容刷新、Profile模块父POM、活跃模型隔离回归通过。
- 20轮Fast Test开发循环通过，包含增量、错误恢复、混合JUnit、取消及进程隔离。
- wheel/sdist构建成功；独立安装wheel后的实际MCP启动、HotSwap、restart、Fast Test、
  调试及清理验证通过。新增测试文件lint、Python编译检查及diff检查通过。

U11提交当时未包含U10，后续的U10修复见上节。U12的Probe中途编辑窗口、任意
环境变量或远端配置输入不在U11范围内。Gradle既有启动/JDK/Fast Test回归通过；
公司原项目仍待实测。

### 最近已修复：不再作为待实现项

| 事项 | 提交 / 实际变化 | 验收范围与保留边界 |
|---|---|---|
| 配置缓存Review第1/2/3/6项 | `068ec6d`：模块/父POM输入、Fast Test settings来源、活跃模型独立快照、同步等待后的状态指导 | 已有真实MCP及生产接线单测；不是U10、U11剩余部分或U12全部解决 |
| 应用JDK与无IDEA启动 | `3102b49`：当前应用JDK及参数不被旧缓存覆盖；默认按项目目标平台选应用JDK，显式选择仍可覆盖 | Maven/Gradle相关单测、真实MCP；仅改应用JDK/参数仍可复用编译产物。U11剩余构建选择由上节本轮改动修复 |
| restart接口与未就绪提示 | `607ba14`：移除`java_application`的`source_files`，自动扫描变化；保留同步等待最终结果的readiness指导 | 未配置`ready_port`仍可启动，但`unverified`不等于HTTP服务已就绪；没有因此解决所有“请求返回旧内容”的反馈 |
| Fast Test直接返回编译错误 | `7d97321`：`run`返回前已发生编译错误时，直接带诊断；状态查询保持精简 | 超过同步等待后才完成的后台错误仍通过`result(test_run_id)`读取；不是让单次MCP无限等待 |
| Spring/JUnit框架误判 | `467e182`：不把`@SpringBootTest`包含的Jupiter辅助扩展算成JUnit5测试入口；使用`@Testable`及嵌套测试容器识别 | 真实MCP的JUnit4 Spring随机端口/MockBean/HTTP用例在JDK8、17通过；类/方法选择、缓存重开、混合JUnit以及独立安装wheel通过。公司原项目仍待回归 |

Spring回归已沉淀在[test_fast_test_spring.py](../tests/e2e/test_fast_test_spring.py)。
当时865项常规测试与3组既有JUnit4/5、TestNG完整流程通过；其后的规则文档提交
`36cd3c6`对应870项常规测试通过。这些是已有验收记录，不是本次重新执行的结果，
也不覆盖下表中所有高级测试配置。

### 待取证的现场反馈：restart之后仍看到旧内容

用户曾报告修改少量业务代码后，restart返回`applied=true`、`apply_method=restart`、
`startup_state=unverified`，之后请求仍见旧内容。当时没有带回完整MCP日志及端口PID
证据；请求目标已确认是本机`127.0.0.1`。

本机已有对照中，旧受管进程退出、新JVM从JDT输出运行、就绪后HTTP读取新内容均正常。
目前只能确认未就绪指导曾被丢失，相关提示已修；**不能把“旧JVM仍在服务”或“JDT产物
没落盘”写成已确认根因，也不能把它们写成已修复**。此项不与U9的未加载类优化合并。
无readiness配置时几秒的启动观察值不能证明需要更长初始化的业务服务已就绪。

若再出现，优先带回同一轮请求/返回、joLink版本、MCP/应用日志和时间点对应的端口PID，
再判断停旧进程、运行classpath、编译产物或验证时机哪一段出了问题；无需提供公司源码。

### 历史修复记录：2026-09-16 Review第1/2/3/6项（已提交068ec6d）

以下记录描述当时的实现与验收；U11此后的修复以上方最新汇总为准。

本地已核对Review包的两份完整源码哈希及9个方法AST。6项问题均复现，其中1/2/4/6
补了真实MCP验证；3/5当时为完整生产Python方法的受控验证，不混称完整JVM验收。

本轮实现：

1. 启动配置输入合并`load_module_worlds()`实际导出的模块POM，再交给现有父链收集。
   旧启动缓存若已有这些模块却漏了其输入，会未命中一次；普通完整缓存不因此全部失效。
2. Maven Fast Test在Probe→World转换处只登记持久原始配置，包括实际settings/default候选路径、
   入口及导出模块POM、.mvn配置；不将临时effective POM或资源内容放入配置快照。
   Fast Test磁盘格式升至v5，缺失settings来源的旧缓存重新Probe；不清空JDK/JDT资产。
3. 活跃`_FastTestProject`持有自己的配置快照，复用它时不读取磁盘模型为它背书。
   文件、环境及生成输入均按该对象的基线比较；过期后才尝试磁盘恢复或Probe。
   磁盘与活跃模型共用比较函数，不添加跨窗口调度或新锁机制。
4. direct JAR/classpath同步等待结束后，ready/unverified清除旧status/starting提示和等待超时标记；
   失败给出logs建议，真正仍starting时保留等待提示。不改原有初始JDWP握手例外。

纠正上一轮验收表述：Profile单测曾手工给plan补上模块POM，只证明收集函数能追父链，
没有证明生产入口会提供路径。旧direct测试也只看ready，未检查残留提示。本轮测试通过
实际_prepare_maven_probe与_finish_build_world接线，并检查最终返回状态与指导一致。
不以测试数量代替未覆盖场景的证据。

新增真实MCP已验证：

- Profile才激活的lib具有独立本地父POM，改父POM的参数名生成开关后，重新launch的HTTP
  反射结果由false变true；不能再继续用旧编译配置。
- 同一MCP中只改settings，Test实际读到新系统属性和资源；不变时及重开后继续复用。
- 两个实际MCP先后测试不同模块，共享根项目磁盘模型，但各自保留Worker：B更新配置后，
  A会刷新自己的旧模型；A替换磁盘模型后，仍有效的B无需重新建模。测试没有并发执行用例。
  此证据不等于所有同目录多Worker并发场景都已验收。
- 延迟开放端口的直接启动最终ready后，不再残留要求继续查status的提示。

该轮验收记录（macOS，已随068ec6d提交；以下数字为当时结果）：

- 新增18项单元用例/参数组合，重点经过实际生产转换和发布方法，而非由测试提前补齐输入。
  普通回归867 passed / 13 skipped，另外89项需显式开启的MCP/JVM测试未混入普通结果。
- 4组定向MCP通过：Profile父POM、settings刷新与重开、两个活跃MCP的模型隔离、直接启动最终提示。
  双MCP测试额外断言同一磁盘文件先被B、再被A覆盖，A旧Worker在比较前仍ready，避免场景未成立也绿。
- 7组已有MCP回归通过：Maven单/多模块和Gradle配置缓存、Gradle Kotlin多模块、模板生成、
  ANTLR单模块/Reactor。ANTLR初次因缺少JDK11测试变量跳过，补齐本机JDK11后两项实际通过。
- 定向lint、compileall、git diff --check、离线wheel/sdist构建通过。

该轮U11/U12只记录，U10亦未处理；U11后来已有部分修复，见最新汇总。
该轮没有修改jdwp_adapter、Worker/JDK交付或增加新工具。
旧Fast Test v4缓存首次会重新Probe以补齐配置来源，编译状态是否复用仍走原有规则；不清空
JDK/JDT下载缓存。本轮不宣称完整Windows验证，也不将同一Eclipse workspace的任意并发使用
算作已覆盖。

### 历史修复记录：构建配置缓存感知（2026-09-15，已提交eea26fe）

修复前的真实MCP对照只改资源目录配置，Java源码保持不变：

| 修改位置 | stop后launch | Fast Test | 原因 |
|---|---|---|---|
| Maven pom.xml：resourcesA→resourcesB | 仍命中Probe缓存，HTTP返回A | 新资源B与新的测试参数生效，测试通过 | Maven启动缓存没有比较POM配置 |
| Gradle build.gradle：同样修改 | 重新Probe，HTTP返回B | 新配置生效，测试通过 | 当前Probe记录的常规构建文件有比较 |
| Gradle config/resources.gradle（apply from引用） | 仍命中缓存，HTTP返回A | 缓存仍是resourcesA及-Dexpected=A，按旧配置通过 | 引用脚本未进入配置输入清单，U10继续保留 |

两种构建系统在配置修改后，对未改Java执行reload都曾返回`no_changes/applied=true`；
restart也继续返回旧内容A。restart复用现有编译产物是既有语义，缺的是配置过期提示。
另有缓存级复现：Profile导出的额外模块只记录了自身POM，未继续追踪其独立本地父POM。

历史原因已追到`91ab10e`：移除重扫描时把整个旧is_fresh调用移除了，轻量POM检查
也一起丢失；旧单测甚至要求“改了POM仍命中”。这不是JDT3.46或同步等待造成的。
测试必须约束用户需要的行为，不能只固定当前实现的返回值。

本轮改动范围：

- 启动与Fast Test共用小范围Maven配置输入收集；入口/Probe模块/本地父链都参与，
  包含Profile额外模块的父链；不扫描业务源码、class和依赖JAR。
- 启动的settings输入按实际选择登记：显式自定义文件不再额外跟踪未使用的
  `~/.m2/settings.xml`；使用默认路径时，即使文件不存在也记录，之后新增能触发重新Probe。
- 配置快照随构建模型保存；启动时配置变化重新Probe。旧启动缓存没有快照时只重取
  模型，不删整个.cache，也不重新下载Worker/JDK。
- reload/restart按当前运行模型的快照检查，变化时返回`BUILD_CONFIGURATION_CHANGED`，
  提示显式stop后launch；不停止当前JVM，不悄悄重编整个项目，不假报no_changes。
- 快照在JDT编译前固定，不能在漫长FULL之后把中途改过的POM记成旧模型的新基线。
- U10不在本轮实现范围；生成器隐藏/远端输入、未导出的仓库父POM等仍不能据此宣称
  全部覆盖。只按配置文件内容比较，包括注释变化；不新增POM语义差异引擎。

测试已覆盖：配置不变复用、只改源码/产物不重新Probe、POM增删改/无效XML、
同mtime/size不同内容、父链/子模块/Profile模块、缺失文件随后出现、旧缓存、
编译前快照及运行模型与后来磁盘缓存隔离。真实MCP验证新配置实际生效，而不只检查
命令行或缓存标志。

当轮macOS验收（只代表当时已覆盖用例，不替代上面的Review结论）：

- 新增49项配置边界单测；与原有缓存测试合计58项通过。后续又补4项settings选择回归，
  覆盖显式/默认及默认文件存在/不存在，并经过Probe参数生成、模型整理及缓存读取。
  测试直接经过cache.save/load，
  不只断言输入函数；明确禁止扫描/读取业务源码、class及依赖JAR来判断POM新旧。
- settings调整后普通回归849 passed / 13 skipped；跳过项为未启用的其他E2E及平台条件，不是代码失败。
- 新增3组真实MCP：Maven单模块、Maven父/子模块、Gradle常规配置。改配置后Test读到新值；
  旧Runtime的reload/restart被明确提示且PID/HTTP旧行为保留；stop后launch实际读到新值。
  配置不变跨MCP重开仍复用Probe，随后只改Java也复用Probe并实际运行新代码。
  后续真实MCP还验证了IDEA指定自定义settings：缓存重开正常，单独修改该文件后重新Probe，
  应用仍正确启动并返回预期HTTP内容。
- 已有4组MCP回归通过：JDT持久化/reload、Maven三模块（标准/自定义测试根）、Gradle
  Kotlin DSL多模块（包括增量、测试、取消、重开与Runtime-only依赖隔离）。
- compileall、定向lint、git diff --check及离线wheel/sdist构建通过。

新版旧缓存首次可能需要重新Probe；JDT是否重新FULL仍由模型身份和现有复用流程决定。
没有为了通过测试手工删除用户缓存。本轮真实运行不等同于Windows公司项目已验收。

### 下载体验与平台验证

固定资产、国内镜像选择与现有Worker JDK覆盖均已实现。`bb5ae70`进一步修复了
JAR逐文件留存、有限网络重试、底层错误日志、Windows新目录权限，并加入MCP启动后的
后台准备与临时进度。不能再把这些当作尚未实现；详见[下载与镜像](runtime-download-mirror.zh-CN.md)。

仍需区分网络条件与产品故障：清华部分环境异常请求/403、自建源公网带宽较低，
不能保证所有国内网络都快。公司Windows曾在重置目录后恢复，但不等于新版所有
Windows/Linux组合已验收；历史异常ACL不会由新建目录修复逻辑自动递归重置。

### Gradle compileJava.doLast：额外回归发现（2026-09-17）

`tests/e2e/test_gradle_runtime_product.py` 的 Gradle 8.14 / Java11 路径已通过
启动、缓存重开、增量、HotSwap、结构变化自动重启、资源读取；末尾附加用例
给 `compileJava` 增加 `doLast`，预期 `GRADLE_BYTECODE_TRANSFORM_UNMODELED`，
实际却到达 `runtime_active/ready`，旧脚本因此等待失败状态超时。

另外提取未修改的 `e5bad1d` 源码，以独立真实MCP和Gradle 8.14重新执行同类
`compileJava.doLast { target << (byte)0 }` 项目，仍为 `runtime_active/ready`。
因此不是本轮restart造成的回归。本轮没有改Gradle Probe及模型转换，也没有为了
消除失败而删除该断言或新增白名单。仍需定位原生Probe实际导出的任务action信息，
并区分“快速路径不执行正式编译任务”与“项目依赖的字节码变换已经被忠实执行”。
它与U4的构建步骤取舍相关，不能把这轮启动成功写成任意doLast语义受支持。

2026-09-21 主分支整理前的完整 E2E 又在 Gradle 8.10 / target 8 和
Gradle 8.14 / target 11 两组复现相同问题：前面的启动、增量、HotSwap、
结构变化重启等步骤通过，末尾 `doLast` 用例等待预期拒绝而超时。
本轮仅迁移测试辅助代码，Probe 的 Java 源码及分发 JAR 均保持原样；
仍保留失败断言，没有改成跳过或放宽断言来获得全绿。

#### 产品边界确认（2026-09-21，用户决定先记录）

- **分类**：尚未支持的Gradle编译后处理能力，不是本轮目录整理导致的编译或启动回归。
- **实际差别**：Gradle正式执行`compileJava`时会执行其`doLast`动作；joLink由JDT
  编译并直接使用输出，没有执行这段动作，也没有按旧测试约定返回未建模错误。
- **失败含义**：测试一直等待“应拒绝启动”的结果，而应用已经ready，因此测试超时。
  Gradle 8.10和8.14的两项失败是同一边界的两组验证，不是两个独立故障。
- **影响范围**：真正依赖编译后字节码增强等处理的项目，快速路径产物可能与正式构建
  不同；不能用普通启动、增量、HotSwap通过来宣称这些处理已受支持。
- **后续原则**：`doLast`只是通用回调，也可能只打印日志，不能见到它就一律拒绝。
  后续结合实际项目区分是否影响产物，再讨论通用接入方式，不按项目或插件名字特判。
- **本次决定**：仅登记为产品边界推进项；不改实现、不增加拒绝策略，也不删除或放宽
  现有失败断言来获得全绿。

### Reload待办：未加载类（2026-09-13，用户决定先记录、不修改）

2026-11-14更新：U9已按用户授权实现，当前行为及验证见本文顶部。下文保留原始问题
和当时暂缓的决定，不再作为当前未实现状态。

2026-09-17 更新：公开reload已合入restart，默认先增量编译并尝试HotSwap；
遇到未加载类会直接用本轮产物重启，不再要求LLM另发stop/launch。以下是原问题
及仍暂缓的“部分HotSwap”优化背景，不代表新入口还会停在相同拒绝上。

真实MCP测试中，`Foo.java`同时产生`Foo.class`和`Foo$Nested.class`。只修改外部类
方法体时，JDT输出变更也包含内部类；若`Foo`已加载而`Foo$Nested`未加载，当前
JdtReloadService在发送RedefineClasses**之前**返回
`RELOAD_REQUIRES_RELAUNCH / CLASS_NOT_LOADED`，连外部类也不更新。
测试让应用正常加载内部类后，再次reload可成功。

这是joLink把所有变更class都要求为“唯一已加载定义”的策略，不是JVM规定未加载
内部类必须重启。后续可讨论：对从当前JDT输出目录加载的应用，已加载类HotSwap，
未加载类保留新磁盘产物待正常加载；规则应通用于所有类，不按内部类或仓库特判。
本轮不放开这项判断，也不强制加载类。它与等待确认超时的HOT_SWAP_OUTCOME_UNKNOWN
不同，后者命令已经开始发送，不能断言JVM未更新。

### Reload确认等待：独立30秒（2026-09-13）

本机真实MCP/JVM复现：只改一行return值，测试Agent在类重定义回调中延迟6秒；
旧5秒socket读取超时返回HOT_SWAP_OUTCOME_UNKNOWN，之后HTTP却返回新值。
这证明该等待策略可以造成同类现象，不等于已经证明公司当次也是超时。

本轮仅给VirtualMachine/RedefineClasses设置30秒的回复等待，普通连接/命令仍沿用
原超时。等待从命令发送完成后计算一个deadline，穿插事件/其他回复不重置预算，
收到确认立即返回；不固定等待30秒，也不自动重发更新。每次读包沿用已有机制恢复
socket超时，不让后续普通命令继承30秒。真正超时/失联仍保留unknown语义。
没有修改未加载内部类策略、编译流程、Worker或增加环境变量。

回归沉淀在tests/e2e/test_reload_reply_timeout.py：正常更新、测试Agent延迟6秒仍
确认成功、延迟31秒仍报unknown且之后真实HTTP可能已更新。单元测试覆盖回复成功、
明确拒绝、超时、断连之后原socket超时恢复，以及多包共享一次等待预算。
本机验收：3项真实MCP超时回归通过；2项源码布局/启动/reload MCP回归通过，包含
未加载内部类仍被原策略拒绝的断言。普通测试738 passed / 7 skipped，compileall、
新测试lint和diff检查通过。

### 已知能力边界（不冒充本轮新发现的失败）

| 类别 | 仍未完成的部分 | 当前边界 |
|---|---|---|
| 生成任务 | Gradle生成任务、依赖其他生命周期/fork的Maven生成链、具体protobuf/OpenAPI项目验收 | Maven显式准备阶段及ANTLR/模板生成已支持，不应再统称“生成源码不支持”；APT生成也已经支持 |
| 生成输入缓存 | 远端、插件隐含输入、仅以整个项目根寻找输入等情况 | 现有本地配置路径跟踪不能保证覆盖这些变化，存在缓存过时风险；需补输入表达，不能当作已完整支持 |
| 测试运行配置 | 自定义provider/classloader、suite XML、完整CI矩阵和服务编排仍未完成 | tags/engines/groups与执行项环境已接通；Maven调度策略改为开发Runner并明确说明，不再因parallel/threadCount拒绝所有测试。不是复现完整并发/重试语义 |
| 其他编译/模块配置 | 未映射编译参数、processor-module-path等未覆盖组合 | 名称选择、-A参数和-Xpkginfo:always已解决，不再混在此项；其他组合需实际验证 |
| 平台与JDK矩阵 | 新版Windows/Linux、更多JDK/Processor组合、完整JPMS | 已实测Java8/11/17/21；不能把Worker运行于21等同于所有目标版本已测，macOS证据不替代其他平台 |
| 进程保活 | Worker跨MCP常驻、Test Runner保活 | 尚未实现，属于后续能力；已有磁盘缓存和Worker重开恢复不是跨MCP常驻 |
| 源码变化发现的工程取舍 | 外部操作保持文件大小和mtime不变 | 当前元数据扫描可能不发现该编辑，见[JDT-first启动](jdt-first-launch.zh-CN.md)；不是已经复现的日常git切分支必然失效，也不在本轮恢复每次全量哈希 |

### 已解决，不再作为待办

- 旧Petclinic启动中的direct-javac遗留路径；已有启动、HTTP、reload/restart和测试证据。
- Maven真实源码根/模块定位、Gradle build-logic加载与ArgumentProvider求值。
- main/test各自的语言级别、依赖、Processor与参数表达；Java17语言能力也已在新引擎实测。
  main8/test17、main11/test21的Maven/Gradle回归，以及新版Petclinic所选测试、启动和HTTP
  已通过；不代表所有更高Java版本或所有JDK/Processor组合都已验证。
- Processor加载路径、显式名称、-A参数、Lombok/MapStruct初始化，以及无值flag适配。
- Surefire字母排序、MyBatis的useIncrementalCompilation拦截、Checkstyle的-Xpkginfo:always。
- Checkstyle所需ANTLR生成及Maven源码准备已随`24df38e`接入；U1包路径适配由`05ea849`
  实现。旧candidate下真实MCP完成4079份源码FULL、0 errors和132项所选测试；无改动
  重开不编译，修改一个默认包样本后增量编译1个文件、15项相关测试通过。详见
  [源码布局适配](jdt-source-layout.zh-CN.md)。后来JDT3.46的U5注解差异仍单独保留，
  不能把旧candidate的通过结果当作当前Checkstyle全量编译已通过。
- U3：新引擎已支持Java17编译；旧JDT3.25的限制留在下方历史记录。Java25/26等未实测组合不宣称已验证。
- U7：APT旧首选项节点导致偶发漏跑/假成功，已随`a168058`修复并回归，不再列为未解决。
- 已复现的HotSwap确认5秒超时已由`45beb4f`改为独立30秒等待；真正失联或超过30秒仍可unknown，不能混为同一个已修问题。
- 配置缓存的生产接线修复、当前应用JDK/参数刷新、readiness提示、Fast Test编译错误
  直接返回和Spring/JUnit误判，分别见上方“最近已修复”表；U11剩余构建选择已在本轮
  修复并提交，见上方专项记录。

已有项目通过证据包括旧Petclinic的22项、Commons Lang的12项所选测试、MapStruct
示例的所选测试。它们不是每个项目全部测试套件的验收，也不是本次重新全量跑分。

### U1 初步定位证据（修复前，保留原因链）

Checkstyle通过build-helper把src/test/resources等目录加入test source roots，这是
项目真实配置。相关样本和测试用例明确覆盖“没有package声明”的情况，不能给文件
补package来让编译通过，否则改变了被测输入。

本机对照使用原6个文件，并补入原项目的InputRedundantImportCheckClearState.java
满足其中一个文件的通配符导入。没有补假类、没有修改这些源码：

| 路径 | 结果 |
|---|---|
| javac11，显式文件输入，--release11 | 成功；6个顶层class均位于默认包 |
| 产品中相同JDT3.25的ECJ batch，-11 | 成功；6个顶层class均位于默认包 |
| 真实MCP：一个原样文件放在临时工程src/main/java/fixtures/deep下 | JDT_TEST_FULL_COMPILE_FAILED，声明包与fixtures.deep不符 |
| 仅将临时文件移至src/main/java根，字节内容不变 | 1项反射加载测试通过，类名为原默认包类名 |
| 移回深层目录 | 增量编译再次返回相同包名诊断（JDT_TEST_COMPILE_FAILED） |

产品接线位置：jdt_modules.py的_materialize_sources和_private_path_for_workspace_source
保留相对物理目录，Worker通过JavaCore.newSourceEntry建立JDT源目录。JDT的
[SourceFile](https://github.com/eclipse-jdt/eclipse.jdt.core/blob/R4_19/org.eclipse.jdt.core/model/org/eclipse/jdt/internal/core/builder/SourceFile.java)
据此推导expected package；
[CompilationUnitScope](https://github.com/eclipse-jdt/eclipse.jdt.core/blob/R4_19/org.eclipse.jdt.core/compiler/org/eclipse/jdt/internal/compiler/lookup/CompilationUnitScope.java)
发现不一致后报错，错误恢复还会采用expected package。因此不是把错误降级就能
保证语义正确。

当时的初步方向：保留用户文件/资源路径，在私有JDT视图中按实际声明包安排源码或调整
source entries，复用现有source map。真正实施时需验证文件增删、package变更、
同名映射冲突与重开恢复；当时尚未实施。后续实现及验收见本节顶部更新。

原始诊断JSON和MCP调用记录只留在本机。此次javac仅作诊断对照，没有恢复产品
direct-javac路线。

---

## 历史记录（以下保留当时状态，不作为当前待办清单）

后续更新：用户已确认移除产品 direct-javac 路线。下面保留第一轮状态；旧 Petclinic
启动阻断现已消除，真实 MCP 启动、HTTP、reload、restart 已通过，见
[移除记录](direct-javac-retirement.zh-CN.md)。其他待讨论项不因此视为已解决。

2026-09-10，基于 `5d4877b` 后的工作区。原报告固定基线为 `e5b139e`；本轮不改写
原报告，也不把越过一个入口检查算作项目全流程通过。原始请求/响应和诊断留在本地。

第二项 Processor 后续进展：显式 Maven Processor 加载路径已接入，普通 MapStruct
样本真实 MCP 测试通过；后续接入初始化前置后，原样 MapStruct/Lombok binding 组合
也通过了真实 MCP FULL、测试及增量恢复。详见
[本轮实现、通用回归和剩余兼容问题](maven-processor-path.zh-CN.md)。

### 2026-09-11：MyBatis 的 Maven 增量参数拦截

已移除 `testCompile.useIncrementalCompilation` 对 JDT Fast Test 的拦截。
该字段是 Maven Compiler Plugin 自己的源码选择策略，不控制 JDT 的依赖分析；
保留 Probe 原始信息，产品继续按自己的持久源码索引与 JDT 状态复用/增量编译。
没有修改 MyBatis POM、语言级别、Processor、Worker 或其他参数规则。

真实 stdio MCP 使用 MyBatis 3.5.19 原 SHA `ee0d4f4831ffdd311b0183c202f4ad6492a3f404`
的独立副本、JDK17，执行 MetaObjectTest / SqlSessionTest。两次均越过旧配置拒绝，
Worker ready 后实际发起 FULL，随后返回 `JDT_BUILD_ABORTED`。保留的 Worker stderr
显示 `ResourceException` 包含 `AbortIncrementalBuildException`，发生在
`NameEnvironment.findClass` / 类型解析阶段。后续只读 jdb 定位到 record_type.Property，
源码是 Java record，而实际 JDT source/compliance/target 全为1.8；MyBatis 要求
testRelease17。这属于已知 main/test 编译级别未分开及 Java17 支持缺口，本轮未继续修。
不能把异常类名当作本次请求了 INCREMENTAL；外部请求明确为 FULL。
JUnit 尚未执行，不能写成 MyBatis 已完整通过。

新增 true/false 两组真实 MCP 回归均通过：冷编译、无改动复用、修改后预期断言失败、
恢复及新 MCP 无改动复用；普通测试 707 passed / 52 skipped。原始回归报告保持不变，
新的 MCP JSONL、mcp.log 和异常栈仅保留在本地。

## 本轮处理

### 2026-09-12：Maven 源码准备

上一轮名称/参数改动已提交为 `53ba2f4`。本轮接入 Maven 声明在源码/资源准备阶段
的执行项，沿用原插件和Maven执行顺序，不运行compile/test阶段。配置及准备输入
未变化时复用；变化后生成结果交给已有JDT workspace增量编译。

Checkstyle原SHA的ANTLR生成和main编译已通过，原Parser/Lexer缺失消失。新增实际
阻断是6个无package声明、却位于深层目录的测试资源样本。未修改样本或屏蔽错误，
Checkstyle整体测试仍未通过。该问题与源码目录/编译器环境映射有关，留待下一轮。
实现范围、缓存规则与真实回归见[源码准备记录](maven-source-preparation.zh-CN.md)。

### 2026-09-12 后续：Processor 名称/参数与 Checkstyle 参数

前一轮已提交为 `21c8fe7`；本轮按用户指定的两项继续，不接入外部生成任务、
不升级 JDT，也不静默关闭 Error Prone。

- Processor 名称和 `-A` 已接入启动及 Fast Test，复用 Eclipse 加载和 APT配置。
  显式名称不依赖服务声明，未选中处理器不初始化；main/test 配置各自保存与复用。
  详情、JDT3.25 无值 flag 的实际 NPE 及适配见[Processor 记录](maven-processor-path.zh-CN.md)。
- Checkstyle 的 `-Xpkginfo:always` 经实际输出验证，当前 JDT 默认已实现相同行为，
  因此只补共享参数分类，不加编译器补丁、不统一放开其他参数。Maven/javac 对照与
  真实 MCP 均验证空说明、SOURCE/RUNTIME 包注解、增量修改/删除/恢复、跨 MCP复用。
- Checkstyle 原 SHA `b54819d1f783a10ca8df13c5987ec0ac28052b3a`、JDK17运行环境、
  Java11源码，原样执行 CommonUtilTest，已经越过参数拦截并发起 JDT FULL。
  本次实际错误为缺少 grammar.java / grammar.javadoc 下 ANTLR 生成类（如
  JavaLanguageParserBaseVisitor、JavaLanguageParser、JavadocParser），不是原参数拒绝。
  生成任务按约定未执行，所以不能写成 Checkstyle 测试通过。源码/POM未修改。

本机收尾：普通测试711 passed / 7 skipped；相关真实 JVM/MCP 回归40项通过，
Fast Test专项6项通过；wheel/sdist、compileall、diff检查通过。新增场景包括没有服务
声明的指定处理器、未选中处理器哨兵、无值/空字符串/Unicode参数、缺失名称与恢复、
配置缓存重开，以及参数同时用于应用启动。临时MapStruct配置已恢复。

### 2026-09-12：测试排序与 main/test 编译配置分离

本轮只处理已确认的排序与配置表达，不升级 JDT，不接入 javac 专属质量检查。

- Surefire alphabetical/reversealphabetical 排序交给 Runner 实际按类执行；
  JUnit4/5、TestNG 均有正序、逆序和跨 MCP 回归，TestNG suite 生命周期保留。
- Maven 与 Gradle 均使用同一个 Worker 内的独立 main/test JDT 工程。配置分别保存
  在原有模块模型中；test 依赖 main，持久化、增量和上游传播复用现有多工程机制。
- 已实测 main Java8 / test Java11、不同参数元数据，以及 test-only Processor、
  main/test 各自不同 Processor（两个 JAR 可含相同处理器类名），生成物实际运行、
  main/test 增量、编译错误恢复和跨 MCP 无改动复用。main 看不到 test 生成的类型。
- Commons Lang 原固定版本、JDK8、未修改源码/POM，通过真实 MCP 完成 JDT编译，
  StringUtilsEmptyBlankTest 12/12通过。原 test-only JMH Processor 路径阻断已消除；
  新 MCP 重开后仍12/12，编译文件数0，总耗时约1.8秒。
- Guava 原双类选择器已越过 runOrder 阻断，仍在 JDT FULL 返回13项泛型错误；
  这是之前已观察到的编译兼容问题，不能计为 Guava 测试通过。
- Java17 本机直接执行打包的 JDT3.25：`--release 17 -version` 返回
  `release version 17 is not supported`。不是仅有产品限制；不放开校验伪装支持。
  MyBatis 原 SHA 真实 MCP 已识别 test Java17，返回 `JDT_TARGET_PLATFORM_UNSUPPORTED`，
  不再套用 main Java8 编译 record，也不把编译器限制误报成未安装 JDK17。
- javac 专属检查决定先不支持并记录。后续可明确把这类质量检查留给正式构建/CI；
  本轮没有修改 Error Prone 参数处理，TestNG/Mockito 仍需后续处理这个入口。

旧 main/test 共用配置缓存不能表达新布局，Test缓存schema更新一次。新workspace
建立后按原流程保存与复用，不增加每次构建的全量检查。

本轮收尾：普通测试709 passed / 7 skipped（另60项显式E2E未在普通命令执行）；
单独开启的相关真实 JVM/MCP 用例35项通过，其中新增排序、配置分离和处理器隔离12项；
Fast Test专项6项全部通过。既有Lombok/MapStruct“main/test路径顺序不同时应拒绝”
断言已更新为实际执行成功及无改动复用。wheel/sdist、compileall、diff检查通过。
Guava13项泛型错误、Java17及javac专属检查仍不计为支持。

### 2026-09-11 后续：真实源码目录与 Gradle 构建逻辑

- Maven 冷测试入口移除 Python 静态选模块和固定 `src/test/java` 查找。现有 aggregator
  Probe 在 Maven 已解析的项目中按真实 test source roots 选模块，只解析目标及所需
  上游依赖，并一起输出 effective model；选模块和导出共用一次 Probe 调用，不增加
  第二次 Maven 模型加载，不执行业务编译。
  同名测试无法唯一定位时保留明确错误，不按目录顺序随意挑选。旧静态选模块测试由
  真实 MCP 的标准目录/父 POM 属性继承自定义目录、同名冲突回归替代。
- Gradle 的启动和 Fast Test 两处 buildSrc/build-logic 目录拦截均移除。沿用 Wrapper＋
  原生 Probe，不新增 Buildship/JDT LS 服务；读取的是 Gradle 配置后的对象。
  单项目也使用现有模块模型，真实源码/资源目录不再落到旧单项目固定布局检查。
- 各实际加载的 Gradle build 输出配置输入，包含任意名称、嵌套 included build 的
  原生 SourceSet 源码/资源目录。现有启动/Test 缓存共用文件/目录输入处理，覆盖新增、
  修改、删除。业务源码不列为构建配置输入。修正脚本 glob 会匹配 `.gradle` 目录的
  情况，避免把瞬时缓存写入误当成配置变化。
- compilerArgumentProviders 由 Gradle 求值并导出实际参数，与直接 compilerArgs 合并。
  没有按 Provider 类名分支，也没有静默删除 Error Prone 等参数。

Maven Probe 为 `0.1.0-fasttest16`，Gradle Probe 为 `0.1.0-modules2`；Worker、Runner
和 jdwp_adapter 未修改。没有新增用户配置目录、MCP action 或独立缓存服务。

真实 MCP 回归：Maven 标准/自定义继承目录、多模块上游修改、启动/reload、测试和
跨 MCP；Gradle Groovy/Kotlin 多模块，以及 buildSrc、任意命名 included build 加
嵌套构建逻辑。后者验证：构建插件改变源码目录会刷新配置并改变测试结果；普通源码
修改不重新运行 Probe；动态 `-parameters` 通过反射确认生效；启动和测试跨 MCP 复用。
测试的业务 Gradle compile/test task 带失败哨兵，确认产品没有执行它们。

真实开源项目仍按实际可达阶段报告：

| 项目 | 本轮已确认 | 后续仍未解决 |
|---|---|---|
| Guava / JDK8 / 原 SHA | Probe 选中 guava-tests，真实 test root 为 guava-tests/test，并导出 guava、guava-testlib 所需源码根；原模块定位错误消失 | 原双类选择器仍被 Surefire runOrder 阻断。补充单方法选择通过既有单方法路径进入 JDT 后，报告 TypeTokenSubtypeTest 和 ClassToInstanceMap 的泛型类型错误；未修改源码或宣称全套测试通过 |
| TestNG asserts、core / JDK17 / 原 SHA | build-logic、build-logic-commons 正常加载、原生模型导出成功；目录拒绝与“Provider 尚未求值”不再阻断 | main/test 的 compilerArgs 不同：都含 Error Prone，test 多 XepCompilingTestOnlyCode；当前停在 GRADLE_TEST_COMPILER_CONFIGURATION_UNMODELED。两边 release 均为11，不是 Java17 源码问题 |

TestNG 首先遇到官方仓库 TLS/离线缓存缺失；沿用上轮记录的本机仓库 URL 标识后离线
完成模型导出，没有启动新转发器或跳过远端证书校验。仅在独立测试副本调整仓库配置，
并通过 --no-scan 禁止 Build Scan 发布；测试结束恢复这些修改。原始报告不改写，
本轮 MCP JSONL、原生模型及环境记录仅保留本地。后续错误不在本轮继续修复。

本机收尾：普通测试 706 passed / 55 skipped；相关真实 JVM/MCP 用例去重23项通过，
Fast Test 专项6项通过；wheel/sdist 构建和 diff 检查通过。未验证的平台不计入通过。

以下为前一轮历史记录，不覆盖上述最新状态。

1. **显式选类不再被测试发现过滤拦住。** Fast Test 总是明确提供 Class/Class#method，
   按 Maven `-Dtest` 的语义覆盖 Surefire `includes/excludes`；不只对单方法处理。
   Failsafe 的发现过滤也不用于这一显式 Surefire/Fast Test 选择。
   其他尚未实现的排序、并行、工具链及 Failsafe 运行配置没有统一放开。
2. **不执行的配置不再作为已执行配置检查。** Maven Probe 不收集没有 goal 的
   Surefire/Failsafe execution 配置。Commons Lang 的 `plain` 配置就是这种情况；
   原生基线实际运行的是 `default-test`，不能因为 `plain` 写了随机排序就拒绝它。
3. **额外运行 classpath 正式接入。** 从 effective POM 读取
   `additionalClasspathElements`，相对路径以目标模块为基准，追加到 Runner
   classpath。单模块、Reactor 和缓存复用共用；不会把这些路径加到编译 classpath。
   共用 Surefire 配置读取，保留未被 execution 覆盖的 plugin 字段。
4. **允许未选中的 Gradle Test 任务存在。** Probe 仍导出默认 `test` 任务，
   但不再要求它是唯一 Test 任务。`retryTest` 等额外任务既不阻断，也不会被执行。
   本轮没有增加任意自定义 Test 任务选择或额外 SourceSet 支持。
5. **启动错误不再丢失。** 单模块 JDT-first 启动不再要求 IDEA Make 提供正式
   Maven 编译基线。构造 JDT Plan 的实际异常直接返回，不再吞掉后只报
   `JDT_BUILD_WORLD_UNAVAILABLE`。隐式插件 goal 无法建模时附带 plugin/goals/reason。
   Gradle 模块转换异常同样保留自身错误码；main/test Processor 差异列出 artifact 名称。

过滤语义依据：[Surefire test 参数](https://maven.apache.org/surefire/maven-surefire-plugin/test-mojo.html#test)。
Maven Probe 已重新构建为 `0.1.0-fasttest12`，避免同一坐标覆盖旧内容；Gradle Probe
同步重新打包。没有修改 Worker、升级 JDT、删除项目插件或改业务源码绕过限制。

## 同版本开源项目实测

使用原报告对应 SHA 的独立 clone、真实 stdio MCP 和独立缓存，保留原生依赖/语言级别。

| 样本 | 本轮结果 | 仍未完成 |
|---|---|---|
| Petclinic 旧版 / Java 8 | 冷 JDT + Fast Test 22/22；无改动复用；改 Controller 重定向后出现预期 2 项失败，恢复 22/22；编译错误及恢复；跨 MCP 重开通过 | project launch 仍被旧插件检查阻断，未验证 HTTP/reload |
| Commons Lang 3.12.0 / Java 8 | 已越过 Surefire 拒绝；未删除 `plain` 配置 | test-only `jmh-generator-annprocess-1.27.jar` 与 main Processor 路径不同，尚未进入 JDT |
| Mockito 5.14.2 / Java 17 | 已越过额外 `retryTest` 拒绝，实际到达 Gradle→JDT 模块转换 | `GRADLE_COMPILE_CONFIGURATION_UNMODELED`，仍未编译/运行所选测试 |
| Checkstyle 固定快照 / Java 17 | 已越过 Surefire 额外 classpath/过滤和 Failsafe 发现过滤拒绝 | `FAST_TEST_COMPILER_ARGUMENT_UNSUPPORTED`，4 处 compiler_extension 参数，未进入 JDT |
| Petclinic 新版固定快照 / Java 17 | 启动明确报告只支持 Java 8/11 source/target，不再混成 Plan 缺失 | Java17 源码级别仍不支持 |

Mockito 首次离线尝试因原仓库 URL 对应缓存不全失败；复用了上次报告的本机镜像
仓库 URL 后，在离线模式下到达产品模块转换。没有启动新的下载转发器或降低远端 TLS
校验，执行前关闭了 Build Scan 发布。这个环境调整不是产品修复。

## 先记录，单独讨论

### 启动仍保留旧的单模块路线

Petclinic 旧版真实诊断定位到 `consume_jdt_build_world_plan()` 调用的旧
`_ensure_no_unverified_build_transforms()`。实际触发点是
`org.codehaus.mojo:cobertura-maven-plugin` 的 `clean/check` 隐式 goal。
本地官方插件 2.7 的 descriptor 显示 `check` 默认在 verify，且会 fork 到
Cobertura 的 test lifecycle；不能只根据名称断言它没有编译副作用。

需要讨论的是：单模块启动是否统一复用已有 Maven-native Probe/模块 Build World 路线，
从 JDT 启动路径移除为旧 direct-javac 编写的前置模型，而不是继续逐插件加白名单。
这会涉及启动输入、缓存和生成资源的边界，本轮没有顺带替换整条流程。

### Processor 不能仅靠删除拒绝条件放开

- 原报告 C02 的显式 processor path/name/options 需要准确传入 JDT APT。
- 本轮又实际遇到 Commons Lang 的 test-only JMH Processor。当前一个 JDT 工程共用
  main/test Processor 配置；不能不加区分地取并集，然后声称忠实复现了两套编译。
- 下一轮应一起讨论 main/test 的处理器配置如何表达与执行，不能仅加一个允许的枚举值。

### 非标准测试目录与模块选择（原报告 C04）

Guava 测试位于 `guava-tests/test`。当前冷启动选择模块早于 Probe，还按
`src/test/java` 查找。应以 Maven 导出的实际 test source roots 选择模块，而非按仓库名
或追加一个固定 `test/` 目录特例。本轮未改变 Probe/模块选择时序，也未宣称 Guava 通过。
后续还需处理它实际启用的 Surefire alphabetical 排序及可能的其他编译边界。

### Java17、编译扩展和 build-logic

- Java17 需要升级/验证 JDT candidate 及对应 Worker JDK/Lombok/APT 组合，
  不是安装一个新 JDK 就结束。
- Mockito 配置了 Error Prone，当前拒绝发生在 compiler args/argument provider
  映射处。不能直接丢弃编译扩展；需要进一步明确实际导出信息与 JDT 支持方式。
- Checkstyle 的编译扩展及 ANTLR 生成源码应分别验证；本轮尚未到生成源码编译阶段，
  不把预期的生成器问题写成已观察到的错误。
- TestNG 的 buildSrc/build-logic 支持涉及构建模型获取，不在本轮放开目录检查。

## 回归入口

- `tests/e2e/test_maven_surefire_compatibility.py`：原生 Maven 与 MCP 同一选择器对照；
  显式选类覆盖发现过滤、未绑定 execution 不生效、额外资源 classpath、修改/恢复、缓存重开。
- `tests/e2e/test_maven_modules.py`：额外 Surefire 运行路径在 Reactor 转换后仍可见。
- `tests/e2e/test_gradle_modules.py`：Groovy/Kotlin 均声明额外 retryTest，默认流程正常，
  retryTest 的失败哨兵不执行。
- `tests/e2e/test_stdio_mcp_java.py`：Make disabled 下仍有冷编译、增量启动、reload、
  restart 和跨 MCP 恢复；不复活旧 class 输出复用策略。
- 既有完整 Fast Test 和普通测试继续回归，不能用以上局部通过代替全部项目验收。

本机本轮结果：普通测试 `801 passed, 47 skipped`；对应开关开启的真实 MCP/启动/
Maven、Gradle 模块及新 Surefire 对照 `15 passed`；完整 Fast Test 回归 `6 passed`。
skip 不作为通过。wheel/sdist、compileall、git diff --check 通过。
原报告未修改；独立 clone 中的临时业务改动、启动配置及仓库/Build Scan 配置均已恢复。
