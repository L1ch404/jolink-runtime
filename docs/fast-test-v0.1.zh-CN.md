# joLink Fast Test

Fast Test不是`mvn test`或`gradle test`的包装。构建系统通过Probe导出测试
Build World。普通 Java 使用持久 JDT；需要原生编译语义时使用项目选定的 Maven
编译执行或 Gradle 任务。无论哪条路径，测试均由独立 Runner JVM 执行。

## 开发编译配置策略

只提供 JUnit 3.x 的项目可直接用自己的 TestSuite / TestResult 运行 TestCase 类、
公开静态 suite() 或单个 test 方法，保留实际执行数、断言失败和异常。不会下载或
替换成 JUnit 4；已有 JUnitCore 时仍由 JUnit 4 的兼容路径执行。

### 监听器按执行范围注册

Maven Surefire/Failsafe 的 `properties.listener` 和 Gradle 所选 `Test` 任务的
`useTestNG { listeners ... }` 复用现有测试配置缓存。只缓存声明，不缓存实例或上一次回调结果。
每次选测在独立 JVM 中按接口注册：JUnit 4 交给 `JUnitCore`，TestNG 把监听器类列表交给
`setListenerClasses`，joLink 单独统计结果。JUnit Platform 的 SPI、TestNG 的注解和 SPI 仍由框架发现。
同一显式列表内重复类名只注册一次；监听器类缺失或类型错误会报运行错误，不切换编译器。

这不等于回放 Maven/Gradle 整个生命周期。Gradle 构建进程里的 `beforeTest`、`afterTest`
闭包不是 TestNG 监听器，独立 Runner 不执行这些闭包。见[实际回调及跨进程复用测试](../tests/e2e/test_listener_lifecycle.py)。

### 编译流程

- Maven main/test编译配置由Probe根据实际生命周期执行计划选择，而非固定读取
  `default-compile/default-testCompile`或按POM顺序合并全部execution。
  禁用项及不在当前编译阶段内的项不参与；自定义ID和配置等价的重复执行可用。
  使用 Maven 自身 javac 时，重复执行仅差 `-Xlint:all` 等已识别的可选告警，不会被拒绝。
  告警会导致失败、fork/toolchain 或无法解释的参数仍严格比较，不覆盖第一轮或最后一轮的配置。
  真正不同的有效编译配置返回`MAVEN_COMPILER_EXECUTION_AMBIGUOUS`，不静默覆盖。
- 启动与Fast Test共用所选配置的语言级别、编码、参数、源码过滤和Processor信息。
  JDT 路径只查询模型和准备必要的输入；旧 Java 目标、需要 javac 平台符号或测试
  依赖编译后生成物时，Maven 路径执行选定的 compiler 及必要的后置目标，不跑整个 test 生命周期。
- JDT开发编译固定保留源文件、行号和局部变量调试属性；Maven的`debug/debuglevel`
  及`-g`系列参数不关闭它们。这是开发调试策略，不保证与正式Maven产物逐字节一致。
  反射用的`MethodParameters`仍按项目的`parameters/-parameters`设置处理。
- 沿用只收集错误的诊断策略，`showWarnings/showDeprecation`及等价诊断参数不再
  因true/false写法被拒绝。JDT 开发编译不把告警升级成错误：跳过的 `-Werror`
  和 Maven `failOnWarning=true` 会列在 `skipped_compiler_checks` 中。编译错误仍返回，
  正式构建及原生编译仍按项目配置执行。

旧模型首次重新 Probe；不要求删除缓存。
后续仍按实际编译配置复用JDT状态，诊断/debug偏好变化不单独触发Java重编。

冷Probe期间已知构建配置发生变化，会返回`BUILD_CONFIGURATION_CHANGED`并提示重试，
不继续JDT或将旧模型记成新配置；同样适用于启动和restart。warm复用不新增检查。
原生Probe现已覆盖常规冷发现的子工程/profile POM/父POM/本地外部脚本，构建逻辑
SourceSet采用实际生产任务开始前的消费基线。详见兼容性跟进U12续篇；自定义缓存脚本、
远端或隐式I/O及更早模型构造交错，不宣称都具备原子快照。

### Lombok目录配置

实际 JAR 的 Lombok 类／配置 API 无法由 JDT 加载时，返回 `LOMBOK_JDT_INCOMPATIBLE`
及 `lombok_artifacts`，包含路径、内部版本及来源；不根据文件名猜版本，不自动升级或
替换依赖。此轮对已实测不兼容的 1.18.12 只完善诊断，不新增兼容回退。成功／缓存
复用路径不额外读取版本元数据；普通配置 I/O 错误不误分类为版本不兼容。

已镜像的Java源码使用原始路径交给Lombok自身配置解析器，保留父目录/子目录覆盖、
import及main/test和模块作用域。配置输入及有效值指纹随source-index保存；仅配置
变化也会让受影响源码重新编译，未变化则复用。没有重新运行Maven来解析Lombok配置。
APT运行期间新生成的Java也按生成目录映射解析Lombok配置：使用Maven/Gradle实际的
main/test生成输出目录，而不是触发生成的手写源码目录。文件仍只写入私有workspace。
生成子目录的配置输入同样持久化；仅配置变化会重新编译所属工程，不要求修改Java。
Processor的-A参数值为单个绝对文件路径时，共用编译层会单独跟踪其mtime/size及
缺失状态，文件变化后重新编译所属工程。参数从POM/Gradle生效配置删除后也退出跟踪。
不扫描目录、不猜相对路径或任意隐式读取；输出型文件参数若每次编译都被改写，可能
触发额外编译，目前作为已知性能边界保留。见兼容性跟进U17。

### Processor源码路径资源

支持通过Filer.getResource(SOURCE_PATH, package, relativeName)读取目录或JAR/ZIP中的资源。
使用所属main/test工程的原始源码根，Gradle显式sourcepath则按实际配置及顺序读取，
显式空列表不会回退。文件无需复制进私有workspace；字符读取使用该工程的源码编码。
实际查询的路径（包括优先级更高但尚不存在的文件）参与现有持久化增量跟踪，模板
增删改后能重新执行Processor。其他Filer输出接口仍由Eclipse处理。见兼容性跟进U18；
这不是对任意处理器文件I/O或全部JavaFileManager位置的支持声明。
归档按搜索顺序读取具体条目，不整包解压；跟踪外层文件，替换/删除或新增优先条目后
可增量更新。Maven保留原生注册的完整source roots给Processor，Java镜像仍只扫描目录；
本能力不等于自动编译source archive中的任意Java源码，也不改变JPMS支持范围。

Gradle 联合编译项目仍用相同测试入口和独立 Runner，只更换编译后端。运行结果、
产物隔离及范围见[Gradle 多模块](gradle-modules.zh-CN.md)。

## 测试进程的运行配置

### 显式选测与 Gradle 任务选择

首次从工程根目录选模块时，Fast Test 和应用启动共用 Java 源文件查找逻辑。
在 Maven Reactor 或 Gradle SourceSet 声明的源码根中，先验证常规路径下的包声明。
常规路径没有完整匹配时，再按请求的类名寻找对应的 `.java`，核对文件中的
`package`。例如，声明根为 `src/test`，文件实际在 `src/test/java/other/CaseTest.java`，
但声明 `package checks;` 时，仍可以直接选 `checks.CaseTest#value`。
同一轮选出的测试必须属于同一个候选；多个模块都匹配时需消除歧义。
已有 JDT 工程使用内存映射或持久化源码索引复用，不为路径错位重复运行 Probe。
这一步只查找选模块时已经存在的源码，不会先运行所有模块的生成任务。

Maven 测试插件依赖先按现有执行选择规则确定 Surefire／Failsafe 环境，只准备选中
环境的生产模块。仅这类项目的首次准备额外查询一次执行配置，缓存复用不会重复查询。
普通插件库不直接混入测试或应用 classpath，标准 Provider 与 JUnit Engine 分别处理。
上游需要 Shade 等后置产物时使用实际 JAR，编译／产物生产复用原生 Maven 和持久会话，
应用与 Fast Test 仍读各自的稳定输出。额外文件输入及生成文件复用同一失效跟踪机制。

Fast Test 的 `tests` 表示调用者确实要执行这些测试。Maven 准备及原生编译调用统一传
`-Dmaven.test.skip=false -DskipTests=false`，并在实际需要的 `testCompile/testResources`
Mojo 上关闭其 `skip`，包括 POM 硬编码值。不修改项目 POM，不开启无关模块的测试，
也不执行 Surefire/Failsafe 整个生命周期；测试仍由独立 Runner 执行。

Gradle 以实际 `Test.testClassesDirs`、SourceSet 源码根和显式测试选择器关联任务：
可用的默认 `test` 优先，否则唯一匹配自动选择；多个匹配返回 `test_task_candidates`。
可用可选参数 `test_task` 指定任务名或完整路径，例如 `:app:integrationTest`。
不按 `testJava17` 等名称猜 JDK，也不为枚举候选解析整个 JDK 矩阵。
所选任务的源码集、框架、classpath、JavaLauncher 和运行配置随模型保存，结果返回
实际 `test_task`；切换任务会刷新运行模型，不把任务名加入 Java 编译身份。

测试 JVM 的 `jvmArgumentProviders` 与普通 `jvmArgs` 一起由 Gradle 求值后导出；
Provider 的声明文件／目录输入复用现有缓存失效跟踪。没有为某个插件硬编码
`--add-opens`。这不表示任意未声明 I/O、Test 自定义 actions 和整条任务依赖链均已复现。

### JPMS基础支持

普通命名模块沿用同一个编译/测试入口，无需新增工具参数。编译模块路径和测试JVM策略
独立表达：Maven白盒测试使用JDT原生patch-module；Surefire/Failsafe实际支持并开启
useModulePath时按模块运行，明确关闭或旧插件不支持时保留classpath运行。Gradle默认
classpath测试不被强行模块化，显式模块参数会映射到当前JDT产物。main/test仍分别编译。
已通过真实模块身份、包内访问、未导出包负例及模块资源读取检查，不是只看测试通过。

当测试源码有独立的 `module-info.java` 且启用模块运行时，Fast Test 同时解析测试模块及其运行期依赖。
测试模块与主模块异名时，两个模块独立加载；同名时，测试 JVM 使用测试描述符及主、测试两份输出组成的私有目录，
同路径的测试类和资源优先。该目录在会话内按编译增量更新，不覆盖应用输出；应用启动、重启仍使用主模块。

已修复命名模块重开后首次方法体修改无故退为FULL的问题：Worker修正JDT State的
两处读写不对称，单/双模块多次重开后的方法和测试编辑均已验证实际增量。升级时旧
Worker/状态格式按正常规则重建一次，不需要手动清缓存。详见兼容性跟进中的JPMS条目，
不代表所有自动模块、多重外部补丁、processor-module-path等已完整覆盖。

不需要新增MCP参数，直接沿用项目自己的配置：

- Maven Surefire/Failsafe的`environmentVariables`、`excludedEnvironmentVariables`、
  `workingDirectory`、`enableAssertions`由Probe读取Maven合并后的goal配置，并通过
  Maven表达式求值器解析。父POM、Profile、execution配置使用同一条路径。
- Gradle直接使用Probe已经导出的Test任务环境、工作目录和断言开关；不解析DSL文本，
  不按项目名或JUnit/TestNG类型分支。
- Runner继承当前进程环境，再应用配置的覆盖/删除；空字符串与删除是两回事。
  Maven同名变量同时出现在排除列表和显式配置中时，显式配置优先。
- 工作目录不存在时Runner会创建；路径是普通文件或无法创建时，返回
  `TEST_WORKING_DIRECTORY_UNAVAILABLE`。Maven无法解析配置中的目录表达式时同样报告
  配置错误，不创建名为`null`的目录，也不因此阻止不使用该测试配置的应用启动。
- 默认启用Java断言；显式关闭和已有JVM断言参数可以生效，不再被Runner末尾的`-ea`
  覆盖。这只影响Java的`assert`，不禁用JUnit/TestNG的断言方法。

只持久化明确的环境覆盖与删除，不缓存整个宿主环境。重开MCP后，普通继承变量来自
新进程；Maven已知POM/父POM/settings等配置中的`${env.NAME}`引用纳入现有缓存输入。
运行配置变化会刷新模型，但不加入JDT编译身份；编译配置和源码未变则复用class。
Maven Fast Test 模型升级后首次重新 Probe，不删除 JDT workspace。

Gradle仍沿用已有配置输入追踪；任意脚本隐式读取其他环境变量/外部文件的完整失效追踪
未因此解决。当前测试执行配置与开发调度策略如下，不等同于完整Maven CI生命周期。
实际验收见[兼容性跟进](java-compatibility-followup-2026-09.md)。

### 按所选测试使用对应运行环境

Probe保存Surefire `test`、Failsafe `integration-test`执行项的有效配置，不把两者
所有字段合在一起作为项目拒绝条件。选择器按导出的include/exclude规则匹配首个执行项；
没有匹配时使用首个配置作为显式开发测试的默认环境，不因此丢弃调用者点名的测试。
目前支持常见Ant、类/方法模式和普通`%regex`，不是完整移植Surefire/Java正则引擎。

同一次请求中需要不同执行配置的测试按组顺序启动Runner，计数/失败结果合并；所有组
共用一次JDT编译和现有执行时间预算。换测试选择不重建编译模型，跨MCP仍可从缓存恢复。
结果的`test_execution_ids`说明使用了哪些配置，不返回完整环境或JVM参数。

支持常见`argLine`与`@{...}`迟绑定、系统属性（含properties文件）、额外运行classpath、
测试JVM和已有运行字段；properties/include/exclude文件纳入配置输入。JUnit4 category、
JUnit5 tag/engine/configurationParameters及TestNG group通过框架API执行；过滤后完全
没有匹配测试仍报告失败。Gradle已导出的JUnit Platform tags/engines复用同一Runner接线。

Maven Probe `0.1.0-fasttest103`（Fast Test 模型 v46）按同一份
[参数分类](../src/jolink_runtime/launch/maven_test_parameters.py)处理 Surefire 与 Failsafe：

- 每个执行项单独决定测试 JVM：本次调用的 `java_home` 优先，其次为插件 `jvm`、
  `jdkToolchain`、Maven 当前工具链和项目默认测试 JVM。`build_java_home` 仍只指定构建 JDK。
  显式工具链缺失只影响选中它的测试，可以传 `java_home` 运行，不改变缓存的项目配置。
- `useManifestOnlyJar=false` 通过普通 `-cp` 启动；默认使用路径 JAR。Runner 仍使用系统类加载器，
  不复刻 Surefire 的隔离加载器。显式普通 classpath 在 Windows JDK 8 上可能达到系统命令行上限。
- `additionalClasspathDependencies` 由 Maven 解析外部依赖及传递运行依赖，不套用项目 BOM，
  和 `additionalClasspathElements` 一起追加在测试 classpath 末尾，不进入编译或应用 classpath。
- Maven 用户属性优先于测试配置中的同名系统属性；支持该开关的插件可用
  `promoteUserPropertiesToSystemProperties=false` 关闭。Probe 内部参数不会传入测试。
- 显式选测使用开发模式的调度和输出，不重现 CI 重试、上次失败列表或自定义报表。
  `not_applied_test_settings` 提示有差异的执行参数。显式输出目录与项目标准路径一致时仍映射到私有产物。
  TestNG 套件 XML、自定义工厂、扫描依赖中测试、非默认输出布局等仍需原生流程；
  不自动启动整条 Maven 生命周期。

[参数审计](../tests/unit/test_maven_test_parameter_coverage.py)检查离线清单和本机 Maven 仓库的插件描述符；
可用 `JOLINK_TEST_MAVEN_REPO` 指向其他缓存。分类覆盖不代表所有选项都能等价执行。
参见[原生 Maven 与真实 MCP 对照](../tests/e2e/test_maven_test_parameters.py)。

Maven Probe `0.1.0-fasttest97`（Maven Fast Test 模型 v42）按 Surefire/Failsafe 各自的
执行配置解析 `classpathDependencyExcludes` 和 `classpathDependencyScopeExclude`。
精确的 `groupId:artifactId` 与 scope 直接交给 Maven 核心匹配，通配符、类型或版本等
复杂模式使用测试插件自己的匹配器，离线时需要已缓存相应插件依赖。运行每组选测时，
只从项目依赖中移除匹配项（含 Reactor 模块对应的私有输出和资源），不连带删除其
传递依赖，不影响编译、应用 JVM 或其他执行组。旧测试模型会重新探测一次。

Runner 不再按 JVM 参数个数拒绝启动。Windows 上按实际命令行长度判断，JDK 9 及以上
可以通过参数文件传递长命令，JDK 8 默认使用路径 JAR，受操作系统命令行长度限制。
见[真实 MCP 与原生 Maven 对照](../tests/e2e/test_maven_test_classpath_filters.py)。

2026-12-10：Maven Probe 从当前 Surefire/Failsafe 版本的参数描述读取项目／用户属性绑定。
因此只在 POM properties 中声明 `argLine`、`groups/excludedGroups` 或其他已有运行参数，
也会进入实际 Runner；不再要求另写一份插件 configuration。显式插件／execution 配置
仍按 Maven 合并顺序生效。该配置不传给应用 JVM。
准备输入刷新后若编译配置不变，复用当前 Worker；详情见[准备与复用](maven-source-preparation.zh-CN.md)。

Maven 和 Gradle 的测试 Runner 共用 Mockito 预加载逻辑，避免在禁止动态挂载的环境中
等待或初始化失败。启动每组测试前，优先沿用 JVM 参数或环境变量中已配置的 Mockito /
Byte Buddy Agent。否则从该组测试 classpath 中选择带有 Mockito 启动入口的
`mockito-core-*.jar`；早期 Mockito 5 没有该入口时，使用项目已解析的
`byte-buddy-agent-*.jar`。没有匹配的 Agent 时保持原行为，不额外下载或修改项目配置。
自动添加的 `-javaagent` 只用于这组测试，不影响应用启动、restart 或 JDT Worker。

Maven层的parallel/threadCount/fork/retry等不再阻断显式测试。每个配置组使用一个临时
Runner，未复现的策略返回`not_applied_test_settings`；这不代表并发/重试行为已经验证。
不关闭测试框架自身的配置或注解行为，例如JUnit5配置参数仍可启用框架并行。
报告格式使用joLink自己的输出。不同测试数量不再触发“单方法放行、多类拒绝”的分支。

没有执行Maven pre/post-integration-test服务编排，也没有遍历同一个测试的全部CI执行
矩阵。复杂suite XML、自定义provider/classloader、未映射运行字段仍按所选执行项报告，
不会因另一份无关Failsafe配置有问题而拒绝所有普通单测。

## 状态摘要与结果详情

`java_fast_test` 支持 `run`（默认）、`cancel` 和 `result`。
`java_status(status).fast_test` 始终是摘要：任务 ID、阶段、结果、计数和耗时。
`run` 通常也返回摘要；如果本次回复时已经编译失败，会直接返回编译诊断（文件、行号、
错误信息、错误总数和截断标记），无需再调用 `result`。覆盖首次全量编译、增量编译，
以及尚未修复的已有编译错误，不输出完整编译文件清单。

若调用已因 `timeout` 返回后台任务，之后才发生的错误仍通过 `result` 读取；不会补发
或改写已经返回的响应。其他失败摘要提供可直接调用的 `next_action`。读取详情用
`java_fast_test(action="result", test_run_id=...)`，不编译、不启动 Runner、不消费结果。
活动任务尚未结束时返回当前观察；完成后返回已有诊断和失败详情。
只复用当前 MCP 进程已有的活动/最近完成任务，不增加历史数据库或对话已读状态；
已不保留的 ID 返回 `TEST_RUN_NOT_FOUND`，不会误读另一次测试。
所有测试输出保留 `compiled_source_count`，不再默认输出完整编译文件清单。

### 测试控制台输出

测试执行开始后，`result`另外返回`output`、`output_truncated`和`log_files`，内容来自该次
Runner已经捕获的stdout/stderr合并日志。成功、断言失败、异常退出、超时和取消均可
读取已写出的部分；尚未运行测试的编译/准备失败不带这些字段，继续返回原有诊断。
`run`和`java_status`不附带控制台输出。

```json
{"action":"result","test_run_id":"test_..."}
```

不增加日志读取参数：固定返回最后50行，总文本最多16 KiB，优先保留最新输出。多个执行组
共用行数/字节预算，按执行顺序附上组名，不把每组上限相加。截断明确返回
`output_truncated=true`。没有输出时是空字符串；文件不可读时保留测试结果并附
`output_unavailable=true`。读取是限量的文件尾部快照，不重跑测试、不追随持续写入，
也不维护对话游标；重复读取可以看到相同文本，运行中的后续读取可看到新输出。

`log_files`始终是本次测试控制台日志的本地绝对路径数组：单执行组一项，多执行组
按执行顺序多项，即使某组输出未进入尾部摘要也返回其路径。需要更多信息时直接通过
文件工具或终端读取，不需要再次调整MCP参数。测试刚开始时文件可能尚未创建；日志
沿用既有保留/清理策略，不是永久归档，也不新增历史记录数据库。

测试输出不脱敏、不替换内容，仅去掉摘要中的ANSI颜色控制符；本地文件保留原始字节。
只读取控制台，不读取应用另行写出的日志文件，也不把mcp.log塞进结果。
已有构建日志的脱敏处理和`java_status`日志参数不受本次调整影响。
Runner通过既有握手报告控制台编码，不修改测试JVM的字符集设置；自定义替换输出流或
stdout/stderr使用不同编码造成的混合字节流，不在本轮保证范围。

底层原有“每个Runner输出超过4 MiB终止测试”规则保持不变，它与16 KiB返回上限
是两回事。本轮不增加新的输出采集线程、缓存格式、历史库或公开action。

## 流程

编译配置、工作区身份、编译器创建和恢复/增量流程与launch共用
`jdt_compilation.py`；Fast Test只适配main/test输入并继续自己的Runner与任务生命周期。
身份直接来自实际编译器构造参数，包含独立test配置，不混入测试选择、排序、运行参数
或资源映射。配置随本地JSON持久化，正常复用不重新扫描依赖或目标平台。
两个入口仍各用独立工作区。旧格式缓存升级后首次重建一次，不影响后续复用。

```text
读取本地Test Build World缓存
├─ POM/父POM链或Gradle构建文件未变化 → 直接使用
└─ 没有缓存、配置或生成输入变化 → Probe执行已声明的源码准备步骤并保存结果
                ↓
打开持久Test JDT workspace
├─ 没有编译结果 → FULL编译main/test
├─ 源码没有变化 → 不编译
└─ main/test源码有变化 → INCREMENTAL编译实际变化文件
                ↓
实际编译完成 → 保存JDT构建状态和源码索引（无改动时跳过）
                ↓
启动一次Test Runner JVM
                ↓
返回结构化结果
```

这条路径不执行Maven`test-compile`、Gradle`classes/testClasses`，不创建源码或
resource快照，不比较Maven/JDT class输出，也不在测试前后全量哈希Build World。
main/test资源由原生资源步骤处理，Runner读取处理后的资源；同名时test优先。
Maven同时保留原生资源输出路径，支持通过文件路径读取测试资源。资源未变则复用，
普通Java修改不重新运行资源准备。详见[执行环境与资源准备](fast-test-environment-resources.zh-CN.md)。

Maven 项目声明了源码/资源准备执行项时，Probe 使用 Maven 的实际执行计划运行
这些 goal，并包含默认main/test资源处理，再导出 source roots；不进入 compile/test 生命周期。语法/模板输入变化
会更新生成结果，普通 Java 变更仍直接增量，见[源码准备实测](maven-source-preparation.zh-CN.md)。

同一个 Worker 内，每个参与测试的模块分别使用 main / test 两个持久 JDT 工程。
test 工程依赖 main；语言级别、编码、`-parameters` 和 Processor 路径各自配置，
不再要求两边相同。依赖构建顺序与增量传播仍交给 Eclipse Java Builder，一轮
workspace build 后保存一次，不为每个工程启动 Worker。

Maven Surefire 的 `runOrder=alphabetical/reversealphabetical` 已映射到 Runner 的
实际测试类执行顺序，不只排列发现列表。JUnit4/5 和 TestNG 均有真实 MCP 回归；
TestNG 保持同一次 suite 执行，不因排序重复运行 BeforeSuite/AfterSuite。
其他随机、历史耗时等排序模式本轮不扩展。

Maven 冷入口由 Probe 在同一次 Maven session 中，按各模块解析后的真实测试源码根
定位测试类，再导出目标及所需上游模块；不再先按 `src/test/java` 猜模块，也不额外
调用 help:effective-pom。普通项目与自定义目录、父 POM 继承的目录使用同一条路径。

直接给出Reactor子模块的`project_path`时，joLink沿模块声明找到外层聚合根，使用根的
Wrapper/POM运行Probe；用户选定的子模块仍是测试目标，Runner工作目录不变。所需上游
继续走已有JDT依赖工程，不要求先`mvn install`。根POM和`.mvn`配置也纳入缓存，
根配置未变、源码未变则继续复用。Profile仍需由Maven的实际配置激活，不自动开Profile。

Maven的main `includes/excludes`与test `testIncludes/testExcludes`分别作用于各自的
原始源码根，使用Ant风格的相对路径规则；先筛选、再归一化package目录。FULL、增量和
显式`source_files`使用相同规则；被排除源码变化不触发编译，过滤规则本身改变则更新模型。
普通WAR项目里的Java测试也走同一条JDT/Runner流程，不要求packaging为jar；这不包含
WAR部署或外部Servlet容器管理。当前验收与剩余边界见
[m2e对齐记录](java-compatibility-followup-2026-09.md#m2e对齐第一批源码过滤与war测试)。

Gradle 正常加载 buildSrc 和 included builds 后，Probe 读取配置完成的 SourceSet/
JavaCompile/Test 对象。单项目与多项目共用现有模块转换；构建逻辑目录不再触发拒绝。
编译 ArgumentProvider 通过其 asArguments() 导出实际参数，不因 Provider 的存在而
笼统拒绝；具体 javac 专用参数仍按实际能力处理。

Gradle 加载配置时可能编译构建插件本身，这不等于执行业务 compileJava/test 任务。
构建文件、构建逻辑实际源码/资源目录参与现有缓存；业务源码改动仍只走 JDT。
目录中的新增、修改、删除会刷新模型；`.gradle` 临时缓存不作为脚本目录纳入。

Maven 的 `useIncrementalCompilation` 只控制 Maven Compiler Plugin 的源码选择策略，
不配置 JDT。无论它是 `true` 还是 `false`，Fast Test 都继续使用持久 JDT workspace
和实际源码变化进行复用/增量编译，不因该参数拒绝项目。

Test Build World和JDT workspace都保存在joLink本地缓存。MCP关闭后，下一个MCP
进程可以直接打开；配置未变且状态可复用时不需要重新Probe或主动FULL。
JDT自身仍可能要求FULL，实际build kind和原因以日志为准。构建配置缓存只检查小型配置文件：Maven
的当前POM、本地父POM链和`.mvn`配置，或Gradle的build/settings/properties和Wrapper
配置。依赖目录和源码树不做内容哈希。

FULL/增量完成时立即请求Worker保存完整构建状态，而不是只写joLink自己的
`state.json`、等Worker退出才保存JDT状态。实现和暂缓处理项见
[JDT状态持久化记录](jdt-workspace-persistence.zh-CN.md)。

可选设置 `JOLINK_JDT_GC_AFTER_BUILD=1`：每轮实际 FULL/增量保存完成后，向编译
Worker 请求一次 GC，再启动 Runner。正常返回编译错误也请求，无改动复用不请求；
默认关闭。GC 耗时包含在相应编译总耗时中，细节见
[Worker 内存与 GC](jdt-worker-memory.zh-CN.md#可选的编译后-gc2026-09-10)。

## 调用

调用独立工具`java_fast_test`，不需要先启动业务应用或配置IDEA启动项。
省略`action`默认执行`run`；显式写`"action":"run"`也可以。旧的
`java_application(action="test"/"cancel_test")`公开入口已移除，不保留双入口。

```json
{
  "action": "run",
  "project_path": "/workspace/project",
  "source_files": [
    "src/main/java/example/Service.java",
    "src/test/java/example/ServiceTest.java"
  ],
  "tests": ["example.ServiceTest#works"],
  "timeout": 60
}
```

`source_files`可以省略。joLink会用持久源码mtime/size索引自动发现main/test变化，
调用方显式提供的文件与实际变化文件合并后一次增量编译。

可选`build_java_home`指定运行Maven/Gradle、Probe和必要准备步骤的JDK；
`java_home`指定本次运行测试的JDK，显式传入时优先于项目测试JVM配置，
不传则遵循项目配置。省略`build_java_home`时，准备阶段沿用`java_home`，
两者都不传则沿用项目/环境设置。`maven_home`指定Maven安装，
`maven_settings`指定用户settings文件。无需修改全局环境或重连MCP。
这些参数不会改写编译source/target。

例如构建工具需要JDK17、测试需要JDK8时，同时传入两个对应目录即可。
固定`build_java_home`后，只切换`java_home`会复用原编译模型和产物，不触发重新Probe或FULL；
改变构建JDK仍按现有构建配置变更流程刷新模型。测试JDK选择仅作用于本次调用，
不会覆盖缓存中项目原本的测试JVM设置，下次省略便恢复项目选择。

`timeout`现在与启动统一表示本次工具调用的同步等待时间，默认30秒；大于30按30秒等，
不报错；0表示提交后立即返回。该时间包含下载、准备和编译，不是每阶段各等一次。
旧的启动等待参数已删除，不再兼容接收。

短测试直接返回结果；仍未完成的测试返回当前状态和原`test_run_id`，使用`java_status`观察，
或用`java_fast_test(action="cancel", test_run_id="...")`取消。断言失败仍是`ok=true, passed=false`；编译、Runner基础设施、
超时等失败返回`ok=false`。

同步等待到期不停止测试，Runner使用独立的内部300秒执行上限（Bootstrap上限不变）。
下一步建议提示LLM自行评估等待间隔，可用sleep或PowerShell的Start-Sleep等待后查询，
不固定建议秒数，也不生成终端命令。取消MCP等待本身不取消后台任务；要取消任务仍使用
`java_fast_test(action="cancel")`并传入原test_run_id。MCP退出依然通过原有生命周期清理任务。

状态继续由`java_status(action="status")`返回，不新增测试状态系统。新入口复用原Manager、
JDT Worker、Probe模型及编译缓存；工具改名不改变缓存身份。重连MCP才能获取更新后的工具列表。
首次准备可能需要数分钟，Fast指重复开发验证时的增量复用，不承诺完整替代原生构建生命周期。

### 2026-09-16 独立工具入口验收

- 产品代码只改工具Schema、分发和MCP接线；沿用原FastTestManager、Worker、缓存、Runner和结果结构。
  `java_application`、`java_debugger`不再暴露测试参数，公开测试入口只有`java_fast_test`。
- 普通回归879 passed / 13 skipped；另行开启原有Fast Test产品回归6组全部通过，包含
  JUnit4/5、Lombok、Reactor、TestNG、Gradle以及增量/失败恢复等路径。
- 27组真实stdio MCP用例通过，覆盖无IDEA/无业务应用的JUnit4与TestNG、编译错误、断言失败、
  缓存重开、32秒测试超过30秒回复预算后继续完成、等待期间取消、下载进度和后台恢复、
  Profile/settings/双MCP模型回归、Gradle Groovy/Kotlin多模块、排序和main/test跨JDK编译级别。
  测试已经改为调用新工具，不依赖旧公开入口的兼容转发。
- 实际开源项目通过新入口复测：MapStruct＋Lombok所选1项、现代Petclinic所选3项均通过；
  两者重复运行编译数量均为0。未修改这些项目源码。双构建配置的项目显式选择Maven。
- 初次Gradle产品脚本缺JUnit依赖变量，补变量时曾误配JUnit4；改为该样本实际要求的
  JUnit5.11.4/Platform1.11.4后通过。Java17矩阵的缺失环境变量也已补齐重跑，不把跳过当通过。

本轮验证工具可发现、可调用及原有行为保持，不等于已量化GLM/CodeBuddy的自主选择率。
后续应重连MCP确认新工具列表，再用不提示joLink的新会话观察模型是否主动获取说明和调用。

每次测试仍启动独立Runner JVM，避免测试之间共享静态状态。当前时间字段：

- `bootstrap_ms`：缓存读取/Probe、Worker 启动，以及初始化或恢复工作区时发生的编译；
- `source_scan_ms`：通过mtime/size查找变化源码；
- `compile_ms`：本次所有 JDT 编译耗时之和，包含 bootstrap 内的 FULL/增量编译；
- `runner_ms`：Runner JVM启动和测试执行；
- `total_ms`：完整调用。

`compile_ms` 中发生在初始化阶段的部分也包含在 `bootstrap_ms` 内，不能将这些字段
直接相加作为总耗时。`compiled_source_count` 汇总本次各阶段实际编译的源码，按编译单元
去重；初始化之后的无改动扫描或显式文件提示不会把已有计数覆盖成 0。
`source_file_count` 仍表示调用者传入的 `source_files` 数量，不代表自动检测到的变化数量。

### 查看本次编译用了哪套 Java

Fast Test 用 `java_fast_test(action="result", test_run_id=...)` 查看 `compile_details`；
应用启动及 restart 用 `java_status(action="status", details=true)`。启动编译失败时看
`launch_error.compile_details`。常规轮询不展开这些信息。

- `environment.build_jdk` 是 joLink 选择的构建 JDK，`source` 表示显式参数、IDEA、`JAVA_HOME` 或 `PATH`。
  `build_jvm` 是生成当前模型时 Maven Probe 或 Gradle daemon 实际报告的 JVM；复用模型不等于再次运行 Probe。
- `main` / `test` 分列编译器、系统库所在的 JDK 和 `source` / `target` / `release`。
  多模块见 `modules`。例如 `target=8`、`target_jdk=17`、`release=null` 表示生成 Java 8 字节码，
  但使用 JDK 17 的系统库。指定 `release` 时还要结合它判断可见的 API。
- `worker_java` 只用于运行 JDT；测试 Runner 通过握手报告 `test_jvm`，应用进程使用
  `application_jvm`。编译失败、没进测试时 `test_jvm.started=false`；应用是否就绪仍看 `startup_state`。
- `cache_reason` 为 `memory` 或 `disk` 时模型来自缓存；`build_jdk_changed` 可对照
  `previous_build_java_home`。工作区另看 `workspace_reused` 与 `workspace_reason`。
  同一 JDK 换来源不会单独触发重建，构建文件明确引用的环境变量仍按配置输入跟踪。
- `timing_ms` 只记录本次进入的步骤：`workspace_cleanup`、`source_prepare`、`worker_start`、
  `jdt_compile`、`native_compile` 和 `native_fallback`。每项为本次累计的墙钟毫秒数，
  失败也计时。回退包含其中的原生编译，不要与 `native_compile` 或 `bootstrap_ms` 相加。

Maven 资源缓存按 Probe 导出的目录、includes/excludes 跟踪匹配文件。源码目录只声明
`**/*.xml` 为资源时，Java 或无关临时文件变化不会使资源准备失效；匹配资源的增删改
仍会刷新准备结果。旧版缓存会重新导出一次模型以取得筛选条件，不主动清除 JDT 输出。

### 失败诊断与本地证据

Probe、Worker、原生编译、Runner 或应用启动失败时，先看返回中的 `diagnostic`（项目启动在
`launch_error` 下）。后台任务在 `java_status(action="status")` 的 `fast_test`、`launch_error`
或 `last_reload` 中保留简短摘要，结合原有操作 ID 判断属于哪次请求。重复读取不会消费诊断。
继续调查用上面的 result 或详细状态查询；`logs(source="build")` 只对应当前应用启动的
`build.log`，并非 Fast Test 或原生回退的日志。

- JDT 和原生编译都失败时，原有 `diagnostics` 保留 JDT 源码定位，
  `diagnostic.native_failure` 提供原生退出码和日志摘录。仅有 `last_output` 时，
  它是最后的控制台输出，不一定是根因。归档不可写时，仍返回内存中的诊断。
- `diagnostic_file` 指向编译工作区之外的本地 `summary.json`。本轮实际回退并成功时，
  归档标记为 `recovered`，详版的 `compile_details.fallback_file` 给出位置。
  命中历史后端选择、普通源码错误、测试断言失败、主动取消不会因此新建归档。
- 归档目录为 joLink 缓存下的 `diagnostics/`，按最近 50 份、总计 100 MiB 轮换；
  每份日志副本最多 1 MiB，截断时标记 `truncated`。本地证据会过滤常见凭据，
  但可能仍含业务信息或本机路径。不会自动上传，公开分享前请检查内容。

## 已验证

- Maven JUnit4/5、TestNG、Lombok和Spring Configuration Processor；
- Gradle 8.10/8.14 JUnit5；Gradle 7.4.2真实多模块，JUnit4/Vintage/5，
  上游源码修改、失败恢复及持久workspace，见[Gradle多模块实测](gradle-modules.zh-CN.md)；
- 编译失败、断言失败、恢复、超时、取消和进程隔离；
- MCP进程退出后复用Test Build World与JDT workspace；
- 本地业务服务样本（项目标识已脱敏）：423个main源码、34个test源码，首次约10.3秒；同MCP后续约
  1.52秒；新MCP复用约2.33秒；单main源码增量编译约36～43ms。

## 当前边界

- Maven 显式 `annotationProcessorPaths` 已接入：Maven 解析完整加载路径（含传递依赖、
  辅助类和资源 JAR），缓存后交给 Eclipse Factory Path。main/test 不同路径、显式
  Processor 名称和 `-A` 参数均已接入。指定名称时只加载所选处理器，不要求服务声明；
  Maven 未指定 Processor 路径时使用其编译 classpath。普通 MapStruct、MapStruct＋Lombok binding
  样本均通过；Worker 先完成处理器初始化再按原顺序执行，见[路径接入与实测](maven-processor-path.zh-CN.md)。
- Maven 配置低于 Java 8 的源码或字节码级别时，交给项目自己的 Maven 编译器，
  不把 `1.6` 改写为 `1.8`。在 JDK 8 上实测 NanoHTTPD 2.3.1（12 项测试）
  和 main 8/test 6；Java 6 class 的 major 为 50，lambda 仍是编译错误。仅测试目标较老时，
  普通 main 的应用启动仍用 JDT。不自动更换项目 JDK；它的编译器不支持旧目标时会报错。
- JDT 3.46 路径支持Java8～26的source/target；已实测8/11/17/21，
  包括main8/test17和main11/test21。目标系统库、Runner JDK仍按项目配置选择。
  Worker默认使用joLink管理的Temurin21，旧Lombok1.18.20问题暂不处理。
  详见[升级与实际结果](jdt-346-upgrade.zh-CN.md)，不将编译器支持范围等同于所有项目通过；
- 标准 Error Prone 检查模式不在JDT中执行：Fast Test继续编译和运行测试，结果显式
  返回`skipped_compiler_checks: ["Error Prone"]`，这些检查仍需原生构建/CI执行。
  真正的APT、Processor选择和`-A`参数保持原样；不是删除整个Processor Path。
  自动改源码的patch模式、argfile和未知javac插件没有因此获得支持。详见
  [U4接线与实测](java-compatibility-followup-2026-09.md)。
- Maven准备阶段支持有效POM/插件JAR的m2e执行映射，被忽略的步骤返回
  `skipped_build_steps`；必要生成器和资源处理保留。MyBatis默认profile的87项所选
  测试已通过，未要求关闭format/license；见[执行映射与准备边界](maven-source-preparation.zh-CN.md)。
- Runner支持显式Class或Class#method选择；
- `-Xpkginfo:always` 已映射为 JDT 默认输出行为：空包说明、SOURCE/RUNTIME 注解均有
  package-info.class，并验证了增量修改、删除、恢复；没有统一忽略其他 javac 参数；
- Maven Reactor已将目标和上游模块接入持久JDT工程，支持上游main源码变化，
  也支持上游 test-jar。普通模块保留 JDT 工程；需要加工的上游可分别复用主 JAR 和测试产物，
  详见[多模块 JDT](jdt-modules.zh-CN.md)和[上游测试制品](maven-source-preparation.zh-CN.md)；
- Gradle多Project使用相同的JDT模块工程；读取解析后的api/implementation/runtimeOnly
  依赖，只构建所需模块。构建配置改变时重新Probe，普通源码修改只走增量；
- 已接入 Maven 显式声明的源码准备阶段，验证了 ANTLR 与模板生成；protobuf/OpenAPI
  等具体项目仍需实测，依赖额外生命周期或未导出输入的生成链没有因此宣称支持；
- Runner JVM尚未保活，Spring测试的大部分后续耗时通常在Runner启动和框架初始化。

此前拆分 main/test 工程时，旧 Test Build World 需重新导出并建立一次新 workspace；
新布局建立后继续复用。不是每次 test 都重建，也不是每次模型重新Probe都会FULL。

2026-09-12 后续的名称/参数接入同时更新启动与 Test 缓存模型；旧缓存需要重新导出一次，
避免复用之前未保存显式名称的模型。实现及真实结果见[Processor 配置](maven-processor-path.zh-CN.md)。
