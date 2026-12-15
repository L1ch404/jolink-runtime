# Maven 源码准备与生成（2026-09-12）

## 2026-12-15：插件生成的资源和描述符

Maven Probe `0.1.0-fasttest97`，Fast Test 模型 v42、启动模型 v35。没有新增 MCP 参数。
首次使用新版本会刷新旧 Maven 模型；Gradle 缓存版本不变。

- 标准资源目标仍由 Maven 过滤和复制。运行其他准备目标时，Probe 只在准备阶段
  对比构建目录内主、测试输出树的非 class 文件，吸收本轮写入和明确引用的资源，
  不把整个原生输出目录加入 classpath。后续仍使用已有的准备快照。未声明且保留原
  时间戳的原地改写，以及任意外部目录副作用，不保证都能捕获。
- Maven 启动时加载注入仓库的临时 settings。执行项目 Mojo 时，
  `session.request.userSettingsFile` 指向项目实际采用的用户配置位置；
  没有用户配置时遵循默认路径，不把临时文件复制到长期缓存。
- 按 Maven 执行计划识别 `maven-plugin-plugin:descriptor`，包括默认生命周期绑定。
  在私有目录用 JDT 编译结果执行真实 Mojo，发布 `META-INF/maven` 下的 XML。
  选测、启动和 restart 共用处理逻辑，各自复用自己的产物。主类结构、注解、相关
  Javadoc 或配置变化以及产物丢失时刷新。只改普通方法体或只改单测，不为主描述符
  重新运行 Maven。生成失败会返回错误并允许重试。这里不承诺任意自定义输出位置、
  自定义提取器或完整 Maven 打包生命周期。

见[真实 MCP 回归](../tests/e2e/test_maven_generated_resources.py)。

## 2026-12-14：同一个 Reactor 中的构建插件

Maven 在确定无显式 phase 的 goal 的默认阶段时就要读取插件描述符。因此先用当前会话中的
有效项目和依赖图，找出所选模块及上游构建步骤使用的本地插件和本地插件依赖。
只在 pluginManagement 声明、未被使用的插件不需要构建。Surefire/Failsafe 的测试
Provider 仍按所选执行项独立处理。

有这种依赖时，先在临时目录中按 Reactor 布局准备 POM、插件及上游源文件和资源，
再用项目 Maven、构建 JDK 和 profiles 对所需模块执行 `-pl … -am -DskipTests install`。
写入 joLink 的 `maven-plugins` 私有仓库，重新进入 Probe。不要用手动修改用户 POM 或
安装 SNAPSHOT 到默认仓库代替。Maven 3.9+ 通过 chained local repository 复用原仓库；
旧版本用临时 settings 加入本机文件源。离线时仍需本机已备妥外部依赖。

Fast Test、启动与重启共用插件产物。普通消费方 Java 编辑仍由 JDT 处理；输入变更或
私有制品丢失时再准备。插件构建失败返回 `MAVEN_PLUGIN_BOOTSTRAP_FAILED`，不运行旧测试。
这不是完整源码树副本；插件依赖未声明的外部文件、Git 元数据、特殊打包方式、
更早加载的 Maven Core Extension 等情形没有完整覆盖。见[真实 MCP 回归](../tests/e2e/test_maven_reactor_plugins.py)。

## 2026-12-14：开发时保留源码原样

Maven Probe `0.1.0-fasttest88`，Fast Test 模型 v36、启动模型 v31。两个入口各刷新一次
旧的 Maven 模型，不清除 JDT 编译产物；Gradle 缓存版本不变。

Fast Test、启动和 restart 的准备阶段默认不执行已识别的格式化、空白清理、import
排序、源码头整理及对应检查。这些目标在收集输入**之前**跳过，因而不会仅因格式化器
声明了整个 `src`，就为一次普通 Java 编辑重跑 Maven。正式 Maven 构建不变。

- [开发期规则](../java/maven-probe/src/main/resources/META-INF/jolink/development-mapping.xml)
  按插件坐标和目标精确匹配，包括 whitespace、Formatter、ImpSort、Spring Java Format、
  fmt、EditorConfig、Cleanthat、SortPom、Tidy 及部分历史坐标。不是按目标名称全局跳过。
- 项目或父 POM 显式声明的 m2e `execute` 仍优先，可能在开发时改写文件。仅由插件 JAR
  自带的 `execute` 不覆盖开发期规则。Fast Test 的 `skipped_build_steps` 和启动的
  `warnings` 会说明跳过的执行项。
- 仍跟踪实际生成器和资源处理的输入。例如 `org.codehaus.mojo:license-maven-plugin`
  的 `update-file-header` 默认跳过，但生成资源的 `add-third-party` 仍然执行。

见[真实 MCP 回归](../tests/e2e/test_maven_preparation_cache.py)和[MyBatis 复测](java-compatibility-followup-2026-12.md)。

## 2026-12-13：避免无关的 Maven 准备失效

Maven Probe `0.1.0-fasttest79`，Maven Fast Test 模型 v30、启动模型 v24。升级时
各重新导出一次模型；准备规则不进入 JDT 编译配置，不因本次升级主动删除编译产物。
Gradle 缓存版本不变。

- 开发流程默认跳过 Checkstyle 的 `check`、Apache RAT 的 `check`、Spotless 的
  `apply` 和 `check`。Fast Test 在 `skipped_build_steps` 列出执行项，启动在
  `warnings` 提示。这些检查仍可由正式 Maven 构建执行。项目可显式配置 m2e
  `execute` 恢复执行（包括可能修改源码的格式化任务）。
- Fast Test、启动和 restart 共用准备快照。只对已跟踪、位于模块实际构建目录下
  且属于主或测试源码根的 Java 文件按内容比较。只注册目录不会扩大扫描范围。
  文件状态没变不读内容；同内容重写只刷新状态。增删、内容变化、模型或模板变化
  仍触发准备。普通源码编辑由 JDT 处理，真实生成器声明的源码输入仍按原规则跟踪。

回归：[缓存边界](../tests/unit/test_preparation_resource_sets.py)、
[真实 MCP 与显式覆盖](../tests/e2e/test_maven_preparation_cache.py)。

## 2026-12-14：上游测试制品

消费方依赖 Reactor 内的 `test-jar` 或 `classifier=tests` 时：

- 普通 classpath 模块沿用多工程 JDT。已经需要主制品加工的模块及命名模块的二进制补丁，
  由 Maven 在 Probe 阶段按依赖顺序准备。主 JAR 与测试输出分开缓存，测试版本包含主制品、
  测试源码、准备好的资源、测试编译配置和依赖。测试编译使用空的私有目录，不复用旧的
  `target/test-classes`。无改动热跑不再加工。上游换版后，下游 JDT 可能需要一次 FULL。
- 目录依赖使用完整测试输出。若编译参数明确指向 Reactor 的测试 JAR，则让项目的
  `maven-jar-plugin:test-jar` 执行筛选。不要把该 JAR 和完整测试目录视为等价。
- JPMS 跨模块补丁：只给测试编译器使用合并目录；运行测试时保留项目的
  `--patch-module`，把原始路径映射到同一缓存版本。应用启动仍使用主产物，不因该补丁
  引入测试类。见[真实 MCP 回归](../tests/e2e/test_maven_reactor_test_outputs.py)。

## 2026-12-14：Maven 执行顺序和插件的依赖范围

Probe 按 Maven 的执行计划收集测试编译后的步骤，包括与 `testCompile` 同在
`test-compile` 阶段但排在它之后的任务。原生编译与 JDT 后处理使用同一份任务清单，
执行时仍按 Maven 顺序，不能按插件名称分组或仅按阶段名过滤。

- 复制到中间目录、输入/输出归档转换、再写回测试目录的链路，以及显式声明
  `testSources` 和测试输出目录的附加编译步骤，可在私有目录消费 JDT 输出。
  Runner 使用加工完成的测试目录，不修改 JDT 的 bin。主/测试字节码变化或附加输入
  失效时重新加工；无改动复用。输出无法映射的链路仍使用 Maven 原生编译。
- 上游生产插件声明需要 `test` 依赖时，按其描述符解析并计入制品缓存，不因此编译
  上游测试或把测试依赖加入应用 classpath。请求上游测试类时，不能只复用其主 JAR；
  其他只需主 JAR 的生产模块仍能共享缓存。Maven 扩展替换活动 POM 时，以原始模型
  记录的源 POM 做配置快照。

## 2026-12-13：Fast Test 的测试编译后处理

Maven Probe `0.1.0-fasttest77`，Maven 测试模型 v29。旧的测试模型重新导出一次。
应用启动与 restart 不执行测试后处理。Fast Test 按下面的顺序处理：

1. 首次或构建配置失效时，保存选中的 `process-test-classes` 执行项和输入输出。
2. JDT 编译成功后才处理测试产物。输入未变且产物仍在时直接运行测试，重开 MCP 也一样。
   首次没有组件时，保存成功的空结果。
3. 需要更新时，复用 Maven 执行上下文的构造方式，在一次短进程中按原顺序执行选中的
   Mojo。使用此次 JDT 的主/测试 class 和 Reactor 上游输出，不运行 Maven 编译目标、
   Surefire 或 Build World 导出。此时结果中的 `post_test_ms` 是独立耗时，不计入 JDT 编译。
4. 在私有目录重建，避免删除组件后带入旧索引。保留项目准备的同名测试资源，Runner
   只看到一份合并结果。按相对文件路径打开的 ZIP/JAR/WAR 还会写到项目声明的路径。
   后处理失败不调用 Runner，也不记为成功；不改源码重试时仍会执行失败的步骤。

| 任务 | 何时需要重新处理 |
| --- | --- |
| Sisu `test-index` | 类型名、修饰符、继承关系、类注解及相关输入变化 |
| Plexus `generate-test-metadata` | 另含成员元数据、测试源码 Javadoc 和手写描述文件 |
| AntRun 的简单文件集归档 | 测试输出字节、资源或打包输入变化；仅修改主方法体且测试输出不变时复用 |

判断以当前所选模块组为单位，失效时按依赖顺序执行该组的后处理。首次建立元数据基线，
后续只解析 JDT 的变化文件。复杂 Ant 流程、未知执行项、归档和元数据混合的任务组，以及
本来就有其他原生编译要求的项目仍由 Maven 编译。没有引入 Maven 常驻进程或 MCP 参数。

回归：[索引和描述符](../tests/e2e/test_maven_test_metadata.py)、
[归档和重试](../tests/e2e/test_maven_post_test_classes.py)。

当时 `versions` 的 Checkstyle 源码输入以及多个项目交替写入的 `checkstyle-cachefile`、
`rat.txt` 和 Modello 生成源码还会触发额外准备。后续处理见上节。

## 2026-12-11：参数默认值、附件与插件依赖上下文

读取 Mojo 配置时先用 Maven 的表达式求值器求参数值，结果为 `null` 才求 `default-value`。
空字符串、`false`、`0` 不按 `null` 处理。编译配置、准备输入、资源输出、执行映射和
Reactor 附件判断共用这一实现，不按参数名或项目名称各写一套。

消费普通 Reactor 主产物时，有实际 classifier 的附件不再被误判为主包变换。
Javadoc 2.0～2.9.x 在代码中固定返回文档 classifier，没有导出相应参数；这部分通过
既有执行映射声明 `jar/test-jar` 的默认 ignore，项目或插件映射仍可覆盖。
Shade、主产物增强、真正的资源打包仍执行，没有整体禁用 package 阶段。

Probe 用 Maven 自己的 ArtifactFactory 创建直接依赖，通过 RepositoryUtils 从已解析的
依赖图取得解析后依赖及依赖路径，关联文件、解析状态和版本；不补一个空集合掩盖错误，
也不再解析一遍相同依赖。Reactor 主包生成后，两套依赖视图都绑定到实际产物。
这修复的是已确认的依赖上下文缺口，不声称复制了 Maven 任意插件的全部生命周期语义。

当时 Maven Probe 为 `0.1.0-fasttest73`，Test／启动模型为 v28／v23。旧模型重导出一次；
实际编译配置未变时仍可复用工作区，默认值补全确实改变编译配置时按新配置重建。
后文版本号与阶段范围为历史记录。

## 2026-12-10：准备刷新与 Worker 生命周期分开

准备输入变化仍运行已有 Probe 的准备流程，不跳过生成器、不忽略 Java 输入。
Probe 导出的编译配置与当前 Worker 的实际配置相同时，Fast Test 和应用 restart
复用当前 Worker，刷新资源映射，再由 JDT 编译实际增量；不再先关 Worker 再比较模型。
编译选项、源码根、依赖等真实编译输入变化时才重新建立编译器。

应用 restart 的准备工作使用已有进程监督，不把正在运行的 JVM 状态改成启动中；
准备或编译失败时不更新应用。模型不变时继续按原策略 HotSwap／重启，模型变了则
走已有的完整项目重启路径。Fast Test 不更新运行中的应用，两个编译工作区仍保持隔离。

这里解决的是不必要的 Worker 重建，**没有实现逐 goal 的独立调度或 Maven 常驻**。
当时 MyBatis 的 whitespace 将 `src` 声明为输入，修改 Java 仍会重新 Probe；
这一项已由 2026-12-14 的开发期规则处理，不全局忽略 `src`。
`bootstrap_ms` 也可能只表示模型/准备刷新，不等于 Worker 重启或 JDT FULL。

Maven Probe 为 `0.1.0-fasttest71`，Test／启动模型为 v27／v22。旧模型重新导出一次；
编译配置没变时可继续复用已保存的 JDT workspace。没有新增 MCP 参数或 action。
下面的旧版本号、验收数字和阶段范围保留为历史记录。

2026-09-29更新：默认main/test资源处理已纳入准备阶段，见
[执行环境与资源准备](fast-test-environment-resources.zh-CN.md)。下方生成器实测为历史记录。

2026-10-10更新：准备阶段读取有效POM及插件JAR自带的m2e执行映射，明确ignore的
步骤不运行；未匹配的生成步骤保持原流程。MyBatis默认配置已通过，详见
[U6与实际边界](java-compatibility-followup-2026-09.md)。

## 流程

```text
启动 / Fast Test
  → 构建配置、准备步骤输入未变化：使用缓存
  → 没有缓存或输入变化：同一次 Maven Probe session 执行项目声明的准备 goal
  → 导出更新后的真实 source roots / classpath
  → 打开已有 JDT workspace，编译实际变化的 Java 文件
  → 仅 Fast Test：按需执行测试后处理
  → 启动应用或运行测试
```

这不是恢复 `mvn compile` / `mvn test`，也没有按 ANTLR、Checkstyle 仓库名添加特例。
生成工具使用项目的 Maven 构建 JDK；例如 ANTLR4.13.1 的 Tool 需要 Java11，即使
它生成的业务代码仍以 Java8 为目标。Worker 与目标平台继续沿用原来的选择机制。

## 执行哪些步骤

从 Maven 自己计算的执行计划取得 phase、goal、execution 配置，保持 Maven 顺序。
使用 Maven 保留的 POM 声明位置识别执行项（包含继承/合并后的信息），而不是把
执行计划里自动注入的 packaging 默认绑定当成用户声明。现在除默认资源处理外，
继续选择目标及所需上游模块**显式声明**在这些阶段的执行项，再应用执行映射：

- main：generate-sources、process-sources、generate-resources、process-resources；
- test：另加 generate-test-sources、process-test-sources、generate-test-resources、process-test-resources。

默认resources/testResources已经启用，compile、test、package、verify等阶段仍不执行。
这样既能运行生成器/资源处理，也能取得 build-helper 等目录注册的真实结果。
声明ignore的goal记录为`skipped_build_steps`，不执行其fork链路；仍需执行且要求
fork生命周期的goal继续明确报告失败，不把所有fork或未知生成器一律跳过。

映射优先级是项目和父 POM 的 m2e 指令与配置、[开发期规则](../java/maven-probe/src/main/resources/META-INF/jolink/development-mapping.xml)、
插件 JAR 自带的 m2e 元数据、[一般默认映射](../java/maven-probe/src/main/resources/META-INF/jolink/preparation-mapping.xml)。
支持插件坐标、版本范围、goal 和参数匹配；明确 execute 可以覆盖 ignore。不激活额外 profile，
不运行Eclipse configurator，不宣称已复刻m2e的全部映射来源。

生成器按项目配置输出文件，通常位于target下；实际写入范围仍由执行的插件决定，
明确execute的源码整理插件仍可能修改源码，并非所有插件都被限制在target内。
最终 Java 编译仍由 JDT 完成。生成产物如何清理由原插件负责，本轮不额外增加
文件删除、回滚或发布机制。

## 缓存

- 从已解析的 goal 配置中收集实际本地文件/目录路径，包含 XML 属性里的文件路径。
  只比较 mtime/size、文件集合和存在性，不对这些内容反复做 SHA，也不扫描整个仓库。
- 对只涉及新增源码根注册的步骤，记录目录存在性，目录内普通 Java 修改交给 JDT。
- 语法/模板输入或记录的生成产物变化时，重新执行准备步骤并导出模型；不属于准备输入
  的普通 Java 修改不重新跑 Maven，原有无改动复用路径保留。
- 准备步骤的路径/执行记录不参与 JDT 编译配置 identity，避免仅增加准备元数据就
  让已有编译状态退成 FULL。真正的 source roots、classpath或编译选项变化仍照常处理。
- 远端输入、插件内部未暴露在配置中的输入不在本轮自动变化检测范围内；项目根及
  父目录只作为上下文，不递归扫描。生成器若仅用整个项目根隐式寻找输入，目前还
  不能保证自动检测完整，需要单独补充输入表达，不能将其计为已完整支持。

当前Maven Probe为`0.1.0-fasttest28`，Test模型v10、启动模型v7。旧模型更新一次，
以应用执行映射并保存跳过说明；
编译配置未变化时仍可复用现有 JDT workspace。没有新增 MCP action 或独立缓存服务。
Gradle 生成任务不在本轮接入范围。

## 实测

真实 MCP 回归覆盖单模块、上游生成源码的两模块项目，以及 Ant 模板生成：

- 首次生成、JDT编译、测试和应用启动；
- 普通 main/test Java 修改不重新 Probe；
- 语法变更产生预期测试失败，恢复后通过，JDT继续增量而非FULL；
- 生成器语法错误不运行旧测试产物；
- 删除生成目录后重建；
- 新 MCP 无改动复用；
- compile/test阶段放置失败哨兵，确认没有执行业务 Maven 编译/测试。

### Checkstyle 生成步骤结果及后续

2026-09-13后续：以下生成阶段遇到的6项包路径错误，现已由私有JDT源码布局适配
解决；真实MCP编译4079份源码无错误，6个相关测试类132项通过，无变更重开不编译。
原项目源码/POM保持不变。详见[源码布局适配](jdt-source-layout.zh-CN.md)。
下面保留生成阶段首次暴露问题时的记录，不再作为当前未解决项。

固定 SHA：`b54819d1f783a10ca8df13c5987ec0ac28052b3a`。
JDK17构建环境，Java11源码。没有修改源码或POM。

ANTLR生成已执行，Parser/Lexer缺失错误消失，main编译通过；本次还取得了项目
在process-resources注册的真实测试源码根。最终剩6个测试资源样本的包路径错误：
它们放在深层目录，但没有package声明，JDT Java Builder认为声明包与目录不一致。

这是现在实际可见的新兼容问题，不是生成器失败。没有改测试样本、没有压掉错误，
也没有宣称Checkstyle测试已经通过；包路径适配留待单独讨论。

2026-09-13补充定位：原6个文件在javac11及产品同版本ECJ batch下都能编译成默认包
class（补齐原有同包导入依赖）；真实MCP中只移动临时副本、不改内容，就可使其中
一个样本由失败变为通过，移回后再次失败。问题已收敛到JDT工程的目录/包名映射，
不是ANTLR生成失败，也不需要先靠升级JDT判断。详细证据和统一待办见
[最新兼容性汇总](java-compatibility-followup-2026-09.md#最新汇总2026-09-13优先于下方历史记录)。

旧Petclinic原样MCP回归22/22通过。原始MCP JSONL只留本机，不写进公共仓库。

收尾验证：普通测试714 passed / 7 skipped；新增3项真实MCP生成用例通过；
既有启动、Maven多模块、Processor、Lombok、Surefire和package-info回归通过，
Fast Test专项6/6通过。compileall、wheel/sdist和diff检查通过。
