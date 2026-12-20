# Gradle 多模块：启动、reload 和 Fast Test

## 冷准备与故障定位

Fast Test、启动和原生编译使用相同的阶段记录。设 `JOLINK_LOG_LEVEL=INFO` 后看
`mcp.log` 中的 `gradle.phase`、`gradle.task` 和 `gradle.backend.select`。每次调用按
`operation` 区分测试准备、启动准备和原生编译；完成时的 `timing_ms` 是各阶段耗时，
不是互相独立的任务 CPU 时间。未改动复用时可以没有 Gradle 调用。

- `wrapper_startup` 包括 Wrapper、进程启动和初始化；观察到下载时记作 `wrapper_download`，
  并非纯网络耗时。设置脚本、构建逻辑和插件下载可以交错，需结合异常和最后观察到的任务。
- `target_selection` 选择入口与 Test 任务；`dependency_resolution` 构造所选依赖图。
  同次导出复用这张图，在准备任务完成后读取实际文件。子构建不能覆盖主构建的阶段记录。
- 失败时查看 `gradle_stage`、`gradle_reason` 及可用的 `gradle_dependency`、
  `gradle_plugin`、`gradle_task`。外层回归等待超时与 joLink 自己的构建超时分别记录。
- Probe 需要跨项目访问，故仅在其 Gradle 命令里一起关闭配置缓存和项目隔离；
  使用 `--no-scan`，不改项目设置。项目自己的嵌套命令不一定继承这些选项。
- 嵌套构建的 `.kotlin` 与 `.gradle`、`build` 一样，不作为整个 `gradle/` 的配置输入；
  真实脚本、源码和显式输入仍然跟踪。

## 依赖、插件与仓库

Gradle 仍负责解析依赖。joLink 沿用项目 settings、Gradle 用户目录中的
`gradle.properties`、`init.gradle(.kts)` 和 `init.d`，不自动加公共镜像、移除私服、
修改 TLS 或替换版本。若原生构建依赖额外的初始化脚本，在启动 MCP 的环境里设置
`GRADLE_ARGS`，例如：

```sh
export GRADLE_ARGS='-I "/opt/team/gradle init/repos.gradle" --init-script=/opt/team/plugins.gradle.kts'
```

- 只使用可信的本地脚本。脚本会执行代码。路径相对 Gradle 的实际构建根目录；
  跨项目使用时建议绝对路径。支持重复的 `-I` / `--init-script`，按指定顺序在
  joLink 的脚本前加载；支持 `--offline` / `-o`。不是任意任务或 JVM 参数入口。
- Fast Test、启动及其原生编译使用相同的配置。发布回归集也给原生对照传入相同脚本。
  修改 MCP 进程的环境后要重连；脚本内容变化在下次构建时检测。别把凭据写进参数。
- 插件解析失败先看 `pluginManagement.repositories`，普通依赖看
  `dependencyResolutionManagement.repositories` 或项目 repositories。仅在项目里
  添加依赖仓库不能补齐插件的传递依赖。需要归档镜像时，用 Gradle 的 content 过滤
  限定允许访问该镜像的模块，不要将私有坐标发往未经授权的仓库。
- `GRADLE_REPOSITORY_CREDENTIALS_MISSING` 表示 Gradle 报缺少凭据；按照构建脚本
  在本机配置对应的属性或环境变量。若已返回 401/403，另查账号授权。
  Wrapper 自身的发行包下载早于 init 脚本执行，不受这个仓库配置控制。

已声明的额外输出可能依赖编译后才能读取的 Provider。此时 Gradle 原生任务完成后
才采集该任务的文件和目录过滤规则，仍与同任务声明的其他输入一起参与后续复用；
不需要为读取 Provider 提前跑一遍编译。

## 模块选择与编译

项目入口使用最近的 `settings.gradle` / `settings.gradle.kts` 确认构建根目录；
Wrapper 另外向上查找。独立构建可以借用父目录的 Wrapper，不会因此加载父构建的
settings。普通子模块仍使用所属构建的 settings。这一入口解析由 Fast Test、
应用启动及原生编译共同使用，实际 Wrapper 的脚本、properties 和 JAR 纳入配置缓存。

Probe 沿目标的真实任务依赖读取生产者，并在任务所属 Project 的模型锁内读取依赖与
文件集合；不遍历无关任务的所有输出 Provider。这样既保留跨模块／included build
的生产关系，也不为一个普通启动触发无关文档、发布或其他工具链任务的惰性输出查询。

Gradle 6.9.4 使用 `org.gradle.jvmargs` 启动一次性 daemon 时，初始化脚本优先从
`StartParameter` 读取本轮 Probe 的参数。无需用户删除 JVM 参数或手工指定 JAR。
此场景在 JDK 11 的多模块 Fast Test、应用启动、restart 及重开缓存上有真实 MCP 回归。

JDT 镜像同时遵循已声明的 SourceSet 和 JavaCompile 字符串过滤：两层 includes 必须
各自命中，任一层 exclude 命中就排除。RoaringBitmap 1.0.0 用 Gradle 6.9.4
将 module-info.java 排除在普通 Java 8 编译之外。对 `org.roaringbitmap.TestUtil`
实测冷、暖均为 18/18，暖跑无编译；改源码后一个断言变红、更新预期后全绿，
重开也复用。这是所选测试结果，不代表其多版本 JAR 的发布流程已经验收。

Gradle 项目通过同一个 Probe 和同一套 MCP 工具使用两条编译路径。普通 Java 使用
持久 JDT；选定范围需要混编、通过 `SourceSet.output.dir(...)` 声明额外输出，或有无法映射的 Java 编译动作时，
Gradle 执行自己的任务。无需指定后端。

如果项目传了当前 JDT 模型不能表达的 javac 参数，也由项目自己的 Gradle 执行原编译任务，
而不默默删除参数。对于从声明的文件输入动态计算参数的 Gradle Provider，不能把一次读到的
参数认作永久配置；沿用原生后端及文件变化跟踪。只在 test 配置的参数不会改动应用 main 的编译后端。
原生编译失败时保留 Gradle 诊断，不发布部分输出。此路径不表示所有 JPMS、隐藏环境输入都已支持。

## 混合源码：编译交给谁

- 看目标及依赖模块的源码集和输出，不看仓库名，也不把 `build.gradle.kts` 当成 Kotlin 业务源码。
  应用只看 main，Fast Test 还看目标的 test。仅测试使用 Groovy/Kotlin 的项目，应用可以继续用 JDT。
  配了额外语言输出但没有对应源码时，保留 Java 快路径；新增首份语言源码后重新选择。
- 混编范围里，Probe 导出源根、classes 任务路径、各个 class/资源输出目录；由项目 Wrapper
  调用该目标及必要依赖的 classes/testClasses 任务。执行次序、工具链、APT、编译器插件和
  增量判断归 Gradle。不会另让 JDT 重编这批 Java，也不运行 clean、Gradle test 或完整 build。
  自定义任务若是 classes 的依赖，依然会被执行。
- Gradle 写项目原有 build 目录，复用自己的编译缓存。**应用 JVM 和 joLink Test Runner 使用
  两份独立的持久输出**：仅在各自请求的构建成功后同步变更（包括删除），不直接从对方
  正在编译的 class 目录加载。失败不发布部分编译结果。外部依赖 JAR 仍用原路径。
- 无源码/资源变化时直接复用，不为测试另外启动 Gradle。发生修改时由 Gradle 判断各任务
  是否 up-to-date、是否全编。返回 `compile_backend=gradle_native`；实际执行 Gradle 时
  没有精确计数就不返回 `compiled_source_count`，确认跳过编译时返回 0。
  可在运行结果详情中查看 `native_compile_log`，编译失败时查看诊断及 `compile_log`。
- 应用仍使用原有 HotSwap / restart 判断；测试仍通过独立 Runner 只运行请求的选择器。
  `gradle_native` 不是完整 CI 的替代。对命名模块，原生编译保留 Gradle 的参数（如
  `--module-version`），应用和测试仍分别遵循 module path / classpath 策略。
  已验证普通单/双模块、显式测试 patch 和上游多版本 JAR，不代表任意 JPMS / 混编、
  Android、自定义变体和隐式生成输入均适用。文件变更检测沿用本地
  mtime/size 约定，不承诺跨进程同时编辑/构建的原子快照。

回归入口：[联合编译与测试隔离](../tests/e2e/test_gradle_joint_compile.py)。

### Java SourceSet 与额外输出

Fast Test 按选中的 Test 任务定位测试源码集；应用按入口类定位源码集，入口也可以
不在 `main`。Probe 从 Gradle 解析的项目制品和 classpath 的生产任务追踪依赖，
例如 `testFixtures(project(":lib"))`、`project(':lib').sourceSets.test.output`、
`compileClasspath += sourceSets.codec.output`，以及只加在 Test 或 JavaExec 上的运行依赖。
不需要先构建出 class，也不会因为存在一个源码集就选跑其中的测试。

直接启动 Java 主类默认使用入口 SourceSet 的 `runtimeClasspath`，不执行 JavaExec。
只有启用的任务明确配置了同一个主类、且运行路径包含入口源码集的 classes 或 JAR 时，
才采用任务的 classpath 和模块配置。优先匹配 Application 插件的 `run`；否则要求
只有一个明确匹配的自定义任务。任务名、数量或依赖了 main 输出都不能单独证明关联。
未知或冲突时保持默认，不为识别主类执行生成任务或求值动态 Provider。
Fast Test 独立使用选中 Test 任务的配置。
见[入口选择与 HTTP 重启回归](../tests/e2e/test_gradle_launch_selection.py)。

普通 Java 源码集复用多模块编译：一个 Worker，额外源码集各自对应一个持久 JDT 工程，
分别使用自己的源码筛选、编译参数、处理器、依赖和资源。源码集可共用物理目录并按各自
规则筛选；如果同一个文件需要编译到多个输出，仍由 Gradle 编译。依赖普通源码集 JAR 时，
按生产者的 class 目录和已处理资源运行。JAR 含额外文件、自定义打包动作或需要
保留自动模块身份时，仍交给 Gradle 构建真实制品。仅测试使用的依赖不影响应用侧选择。

回归入口：[自定义源码集、跨模块依赖与增量重启](../tests/e2e/test_gradle_source_sets.py)。

有些项目需要在编译之后再复制或生成文件供类加载器读取。Probe 读取 Gradle
登记的输出目录和任务依赖；既支持显式 `builtBy`，也支持任务挂在 `classes.dependsOn`
且实际写入注册目录的子目录。下游依赖上游的普通项目 JAR 时，运行路径也保留这些输出。
只有 test 声明时，应用 main 仍使用原来的后端。

重跑时检查已声明的文件输入，包括原本为空的文件树和注册目录中不归生成任务所有的文件。
文件树沿用 Gradle 导出的 includes、excludes 与大小写设置，而不是从一次构建中列出已有文件。
无变化不启动 Gradle；有变化则由 Gradle 决定哪些任务实际重做。
回归入口：[Fast Test 与真实 HTTP 启动 / restart](../tests/e2e/test_gradle_declared_outputs.py)。

### 编译前要读取的文件

Fast Test 和应用启动都从所选 `JavaCompile` 的任务依赖里查找生产者，按声明的输出
匹配编译 classpath、处理器路径、sourcepath 和编译参数提供器的文件输入。
能独立生成的文件在导出模型前就准备好，跟踪生产任务的输入和输出；不把它们推迟到
生成 Java 源码的阶段，也不因为缺少一个文件就把整个编译交给 Gradle。

普通编译 classpath 中由已选 SourceSet 管理的 classes 目录不是独立的准备任务。
例如另一种语言的编译器即使读取 Java 源码，编辑 Java 也不应因此重跑 Probe。
资源复制与原生编译共用输出目录时，仍跟踪原始资源，但不把编译器自己写出的文件
当成准备输入。显式的处理器路径、sourcepath 和参数文件仍单独解析。

如果处理器本身来自同一构建的独立上游项目，先按原生任务构建其制品，再从缓存的 JAR
识别和加载处理器。无改动时测试和启动共享这份制品。没有声明任务依赖、输出或实际读取的
隐藏文件，不能靠路径猜出生产任务。
回归：[处理器 JAR、文件依赖、sourcepath 和上游模块](../tests/e2e/test_gradle_compiler_inputs.py)。

### 生成器需要先读 class 时

Gradle 6.1 起，对同一构建内、已声明源码输出和 JavaCompile 依赖的生成器，Probe 按
任务关系划分批次，不匹配插件名或任务名。例如 Spring AOT、自定义 JavaExec：

1. 一个 Worker 先编译生产者需要的项目。普通项目依赖仍由 JavaBuilder 排序。
2. Gradle 执行原生成任务和资源处理，已编译的任务跳过，改用本次工作区的 class。
3. 把生成的 Java、资源和二进制目录分别同步到私有工作区，按内容更新、删除消失的文件。
   JDT 编译消费方；整轮只保存一次工作区，按配置请求一次 GC。

Fast Test 与应用各自持久化。没有变化时不再启动 Gradle；上游 class（包括方法体）、
资源或生成器声明的文件输入发生变化时，才重新请求对应任务，Gradle 仍可命中自己的缓存。
这不保证非文件输入、未声明的副作用、任意打包或编译器内字节码变换也能拆分。
回归：[独立工具源码集、二进制、资源、失败恢复和重开](../tests/e2e/test_gradle_stages.py)。

### 首次编译与后端选择

按任务、模块、所选构建图依次处理，Fast Test 与应用都使用这套选择逻辑：

1. 生成任务可以独立运行时，让 Gradle 生成。直接追加给 JavaCompile 的生成源码，
   按任务实际选中的 Java 文件进入各自的 JDT 工程；共享同一份生成源码时各自维护副本。
2. 上游模块需要原生加工时，由 Gradle 构建该模块及它依赖的上游。下游 JDT 读取缓存的
   class、资源或 JAR。输入相同的测试与启动复用同一份上游产物，测试构建的新产物不替换
   正在运行的 JVM 所引用的旧文件。上游输入变化时重新准备，可能重建下游 JDT 工程。
3. 目标模块自身无法拆开、跨构建依赖、上游依赖回到目标或输入只能到执行阶段确定时，
   保留 Gradle 的所选任务图。无改动直接复用私有输出，不把 Gradle 的 UP-TO-DATE 当作没调用。

普通应用的 Gradle 资源输出在准备时保存到私有目录。测试 JVM 的 `-javaagent:` 和
`@参数文件` 如指向构建目录内已存在的临时文件，准备时保留其内容和参数，避免被后续
`clean` 删除。并不推断任意 JVM 属性中的文件名或插件未声明的外部依赖。

Fast Test 与应用启动使用同一套选择规则，但分别保存测试和生产编译模型。
只判断本次选中的模块图；目标位于 included build 不代表它需要跨 build 取产物。
跨构建依赖、混合语言、特殊 JAR/变体、未映射的编译参数和未知任务动作仍由 Gradle 执行其必要部分。
如果 Probe 已运行生成任务，且记录了准备输入、生成输出属于 Java 源根，就可以用 JDT
编译生成的源码；不能简单丢弃生成任务。

1. 能交给 JDT 的模型首次先编一次。成功就直接用，**没有第二次 Gradle 对照编译**。
2. 首次 JDT 编译报告错误时，复用同一次 Probe 的事实，按原生输出与 classpath 重新构造
   模型，尝试 Gradle 编译一次。只接受成功编译的模型。两边都失败时保留 JDT 诊断和
   Gradle 错误码、日志，不记住失败的后端。取消、超时、Worker 故障、断言失败、
   应用未就绪都不触发切换。
3. 沿用现有的 `build-world.json`。重开 MCP、普通编辑、已建立工作区的增量编译错误
   都不会重新比选。资源变化需要重新准备时，若编译配置不变则沿用原选择；
   目标模块、测试任务、构建配置、编译器或依赖路径变化后重新判断。

`mcp.log` 的 INFO 级别可看 `gradle.backend.select` 与 `gradle.backend.retry`。
`JDT_INITIAL_COMPILE_FAILED` 表示原生路线来自首次 JDT 失败，不等于本轮又试了一次 JDT。
普通 JDT 项目原有的 Lombok 版本不兼容诊断不变；原来因额外配置动作使用 Gradle 的项目
遇到该兼容错误，可以继续使用原生编译，不修改依赖。

回归入口：[Gradle 主／测隔离](../tests/e2e/test_gradle_backend_selection.py)、
[两种构建工具的首次选择、双失败、跨进程复用与配置切换](../tests/e2e/test_compiler_backend.py)。

### 编译配置动作与原地改写 class

项目或插件可以给 `compileJava` / `compileTestJava` 追加 `doFirst`、`doLast`。
Probe 比较配置完成后的任务类型和动作列表，与**当前 Gradle 发行版**给标准 JavaCompile
安装的动作类型和顺序。只有标准编译动作完整保留、前面仅有已识别的配置动作时，才按其效果继续选择后端。

- Spring Boot 两代已核对的元数据动作由项目安装的插件计算参数。没有处理器时不会凭空添加
  `-A`。普通参数、动作按顺序追加的参数、Gradle 求值的 Provider 参数进入同一套分类逻辑。
  对多个附加元数据目录，跟踪各目录的 `META-INF/additional-spring-configuration-metadata.json`，
  包括新建、变化和删除。
- 对其他具名 JVM 动作，Probe 只读取当前 Gradle 可解析的类文件，不试执行用户代码。
  仅识别标准 `Action<Task>` 转发到的直线代码：将任务转为 `JavaCompile`，通过
  `getOptions().getCompilerArgs().add("常量")` 逐项追加。遇到分支、额外方法调用、
  无法读取的实现或未知闭包，整个动作留给 Gradle。提取到的参数仍需满足编译器策略。
- 声明文件或文件树输入的 `CommandLineArgumentProvider` 可使用 JDT。相关文件变化后
  重新准备并求值，参数不变可复用原编译工作区。能独立生成的输入先准备再求值；
  未映射的 javac 参数仍保留原生执行。只属于 test 的参数不会改变应用编译配置。
- 对指向任务临时目录内、且已注册为任务输出的 `-A` 文件参数，JDT 在每个工程的私有
  工作区保存独立副本，例如 Boot 的属性描述缓存。它不是外部输入，不会因处理器更新
  自身缓存而重复编译。普通外部文件仍按原路径传递和追踪。
- Error Prone 的进程配置动作本身不等于字节码变换。可识别的纯检查参数沿用开发策略，
  JDT 跳过并明确提示。`-Werror` 也按此策略处理，不会单独触发原生编译。
  改写源码的参数、未知扩展等仍交给 Gradle；原生编译仍执行项目的告警策略。
  能表达的配置动作与 Lombok 同时出现，不再单凭这个组合强制选择原生。
- 额外的未知动作、自定义编译任务、编译后处理交给相应的原生任务。即便任务动作列表没变，
  如果 JavaCompile 显式声明了 classes 目录内额外的文件或子目录，也保留生产它的任务。
  例如 `afterTask` 回调产出应用读取的资源：上游按输入复用私有制品，普通下游仍可走 JDT。
  只观察任务图不会触发回退。JDT 没执行某个 Gradle 任务时，也不模拟该任务的事件；
  未声明的外部副作用或原地改写无法仅从任务图识别。

回归入口：[真实 Spring Boot 元数据、独立插件与配置变化](../tests/e2e/test_gradle_configuration_actions.py)、
[直接依赖上游输出](../tests/e2e/test_gradle_task_queries.py)。

回调显式注册的本地文件、目录与文件树进入同一套变更检测。若某个直接依赖的任务声明
自己生产该输入，Probe 沿这条文件依赖链追溯原始输入；暖缓存比较原始文件，不把中间产物当成新改动。
没有改动依然跳过 Gradle，
所以这不适合依赖未声明的外部输入或要求每次调用都产生副作用的回调。
回归入口：[测试与应用实际读取改写后的字节码](../tests/e2e/test_gradle_compile_actions.py)。

## 纯 Java 流程

1. 从工程根目录或子项目目录找到 Wrapper。Probe 根据主类或测试选择器确定目标。
2. 首次由 Gradle 配置工程并解析依赖，只执行导出任务，不执行 Java 编译或打包。
   Probe 读取 Gradle 解析后的项目 artifact，而不是自己猜 `project()` 或版本。
   只收集目标需要的模块，含 runtimeOnly 模块；无关模块不交给 JDT。
3. 将模块的源码、依赖、Processor、Java level、编码与输出转换成公共 modules 模型。
   本地 jar/classes 依赖映射为 JDT project reference，外部依赖保留 Gradle 解析结果。
   `api`、`implementation` 和 `runtimeOnly` 的可见性跟随各个已解析的 classpath。
4. 打开本地持久 workspace：首次 FULL；已有状态则检测源码变化，没变化不编译，
   有变化交给 JavaBuilder 做增量及下游传播。一个 Worker JVM 管理多个工程。
5. 启动应用或 Test Runner 时使用当前 JDT 输出；资源直接从源码资源目录读取。
   reload 复用现有异步 Attempt 和 JDWP HotSwap。

Build World 存在本地 JSON 中。多模块构建脚本、settings、已有 init scripts、
Wrapper 配置和相关 Gradle 环境有变化时重新 Probe；普通 Java 修改不会触发 Probe。
这里只比较小配置文件，不重新扫描依赖 JAR、哈希整棵 class 树或复制整份输出。
关闭 MCP 后 workspace/源码索引保留，下次直接打开。

2026-09-27补充：Probe会记录Gradle实际应用的本地Groovy/Kotlin脚本，包括嵌套、
变量路径和项目外引用，并入上述配置清单。不是解析`apply from`文本，也不扫描整个
业务仓库；没有变化时不为检查脚本而重启Gradle。远端内容及未执行分支的隐藏输入尚未
完整覆盖，验收和范围见[U10跟进记录](java-compatibility-followup-2026-09.md)。

同时有 Maven 和 Gradle 构建的项目，launch 和 test 都可以显式指定
`"build_system": "gradle"`，避免猜测使用哪套构建。

## 代码职责

- `GradleModuleGraph.java`：从 resolved project artifacts 收集所需模块及产物归属。
- `JoLinkGradleInitPlugin.java`：目标选择、每模块导出；处理 Gradle 默认 JDK/
  Test executable，补齐独立 Runner 所需的同版本 JUnit Platform launcher。
- `GradleConfigurationInputs.java`：收集构建逻辑输入和实际应用的本地脚本；仍由
  公共配置快照完成后续缓存比较。
- `gradle_module_world.py`：Gradle facts 转换成公共 modules 数据。
- 现有 Runtime/Test 转换层及缓存：接线、保存配置；后续仍走原有 JDT 服务。
- `jdt_modules.py` / `ModuleWorkspace.java`：直接复用上一轮 Maven 多模块实现。

不再因为 Gradle 版本没有出现在旧实验枚举中而提前拒绝；版本兼容性以实际执行为准。
本轮实测版本是 7.4.2、8.10、8.14，不能据此宣称所有 Gradle 版本都已验证。

## 真实 MCP 验证

### Groovy / Kotlin DSL fixture

三层 `base → core → app`、独立 runtimeOnly 模块、一个故意含错误的无关模块。
覆盖：

- 冷目录无旧 classes/JAR，直接 JDT 编译并启动。
- 上游常量修改、编译错误及恢复，实际下游测试和 HotSwap 结果。
- `api` 改为 `implementation` 后，下游非法直接引用产生编译错误。
- runtimeOnly 模块运行时可加载，编译时不可见。
- 上游资源读取、测试系统属性和环境变量。
- 上游模块使用 Lombok，实际调用生成的 getter。
- 连续三个 MCP 进程之间的缓存/增量状态复用。
- 项目路径别名与旧缓存中的别名统一规范化；成功 HotSwap 后的记录错误不会
  再伪装成 `applied=false`，而是保留应用事实并返回 post-apply warning。
- 主动取消 Test Runner 返回 `TEST_CANCELLED`；未取消时异常退出仍返回 Runner failure。
- Groovy、Kotlin DSL，中文及空格路径，全程无模块 `build/classes` 输出。

测试入口：`tests/e2e/test_gradle_modules.py`。Fixture launcher 调用本机已安装的
真实 Gradle；下面两个公开项目使用仓库原有 Wrapper。

### JsonPath 2.9.0

[仓库版本](https://github.com/json-path/JsonPath/tree/af7e516c69df680a6584fca7180ef082eb67c96c)，
Gradle 7.4.2 / JDK 8。没有修改构建文件或依赖版本。

- 只编译 `json-path-assert` 和依赖的 `json-path`：116 个 main Java 源码、12 个 test 源码。
- 下游 9 个测试类：96 项中 85 passed、11 skipped、0 failed。
- 同一 MCP 中无修改重复测试约 0.40 秒；新 MCP 打开持久 workspace 后约 1.10 秒。
- 将上游 `JsonPath.parse(String)` 临时改为解析空对象，下游 20 项中 14 项实际失败；
  不是只看编译返回值。同一 MCP 中只重编这一个上游文件，编译约 46ms；
  恢复后增量约 38ms，20 项全部通过。测试后源码已恢复。

### Spring 多模块指南

[仓库版本](https://github.com/spring-guides/gs-multi-module/tree/ef45093909f4997d25c7a25ce0300745cef7b8c0)，
Spring Boot 2.7.1 / Gradle 7.4.2 / JDK 8。

- 原始 main 源码由 JDT 编译，应用 TCP ready，真实 HTTP 返回 `Hello, World`。
- 修改 library 的 `MyService.message()`，reload 后 HTTP 返回 `jolink-updated`；
  恢复源码再 reload，返回原值。新 MCP 复用 workspace，再次完成相同闭环。
- 实测 reload 总耗时约 40–212ms，单文件编译约 10–181ms；不是企业项目性能保证。
- 该历史版本测试源码用 JUnit 5，但 Gradle 未调用 `useJUnitPlatform()`。
  原配置测试失败已如实保留；通过本次测试专用 init script 显式补该配置后，
  Spring 上下文测试通过，warm 约 2.16 秒（主要是独立 Runner 中的 Spring 启动）。
  不把修正后的测试结果当作原配置无条件通过。

两个公开项目遇到本机 JVM HTTPS 下载失败，测试使用了临时本地下载转发器，远端
仍通过正常 HTTPS 获取依赖；没有关闭证书验证，也没有修改依赖版本。网络绕行代码
没有放进产品。上述耗时不包含第一次下载全部依赖的时间。

可重复执行已有项目：

```bash
uv run python scripts/validate_gradle_modules_project.py /path/to/project \
  example.SomeTest --java-home /path/to/jdk --report /tmp/gradle-test-report.json
```

## Composite / included build 的业务依赖

跨构建的 Java 库、运行依赖、Processor 和 test fixtures 已接入同一条编译模型。
模块按构建身份和项目路径定位，不把两个构建中的 `:lib` 混为同一模块。
纯聚合根（只 includeBuild、入口在参与构建内）也可以通过 main_class / tests 选择入口。

需要跨构建产物时沿用 Gradle 原生任务执行：Gradle 负责依赖替换、构建顺序和实际编译，
joLink 跟踪选中的输入，把成功产物放入各自的测试／应用工作区。普通源码变化触发编译，
无变化与重开会话复用已有产物；测试编译不发布到运行中的应用，restart 才应用更新。
这不是为每个 included build 启动一个 JDT Worker。

纳入回归的组合：

- 同名模块、includeBuild 重命名、嵌套传递依赖、聚合根入口。
- main 与 test-only 依赖、外部 Processor 及辅助模块、test fixtures JAR。
- 外部源码与资源修改、资源目录配置变化、编译失败与恢复、无改动及跨 MCP 复用。
- 同一构建同时提供构建插件和业务库：构建逻辑变化刷新模型，普通业务源码不冒充配置变化。
- 首次没有 JAR/class 的命名模块和 Automatic-Module-Name JAR；遵循原生 classpath / JPMS 启动策略。

实现参照 [Buildship 的 CompositeModelQuery](https://github.com/eclipse-buildship/buildship/blob/master/org.eclipse.buildship.compat/src/main/java/org/eclipse/buildship/core/internal/workspace/CompositeModelQuery.java)
按构建读取模型的思路；没有引入 Eclipse 服务。Probe 内的 Gradle 构建身份／模型访问适配
集中在 CompositeProjects，读取可变项目模型通过 Gradle 的项目状态访问入口完成。

## 当前尚未完成

- 无法从 SourceSet 输出或对应 Jar 任务识别的任意自定义 artifact 仍未宣称完整支持；
  不能把上述 Java/JVM 项目证据外推成 Android、Native 或所有自定义构建模型。
- 生成任务由 Gradle 执行，可分离的 Java 编译交给 JDT；未声明的外部输入与副作用仍需单独验证。
- main/test不同compiler/Processor配置已通过分工程接入，不再作为未支持项；
  其余Test filters等配置仍按[当前跟进清单](java-compatibility-followup-2026-09.md)推进。
- Gradle 单Project此前的部分限制仍在；这轮接的是多Project公共模型。
- 多模块真实 Windows 尚未执行；本轮是 macOS 实测，不声称 Windows 已验证。

这些是后续支持缺口，不作为“已经支持这些项目”的依据。
