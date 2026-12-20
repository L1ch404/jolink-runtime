# joLink Java 构建兼容性：从构建事实到可复用的编译结果

2026-12-16 制定，2026-12-20 更新 · 推进方案，不是已支持版本清单。具体问题、版本与复现证据见[兼容性跟进](java-compatibility-followup-2026-12.md)。

## 核心原则：joLink 优先，原生补足，按变化复用

**joLink 能完成的任务由 joLink 完成，不能或暂时不支持的部分交给原生构建工具。可复用的产物持久化，相关输入未变、产物仍有效就直接复用，只重做受影响的部分。**

- **谁来做，和本轮要不要做，是两个决定。** 先用已有构建模型、工作区和制品缓存。即使上次由原生工具生成，本次也不为确认可复用而重新启动它。
- **保留最小必要执行范围。** 能拆任务就不退整个模块，能拆模块就不退整张构建图。编译、产物加工、测试执行、应用启动分别判断。测试框架少一个注册步骤，不是切换编译器的理由。
- **适配注册入口，不适配每个实现。** 事件仍由原框架触发，就保留它的 classpath、资源和参数，让它自行发现扩展。joLink 接管入口时，把声明转交实际框架；只有必须由原任务触发的行为才留在原任务，不能模拟一个未发生的事件。
- **缓存构建结果，不缓存运行行为。** 可保存监听器配置和字节码，不跨 JVM 保存监听器实例，不用上次测试结果替代本次测试。HotSwap 不重放启动事件；要验证启动逻辑就真正重启。未知外部输入和副作用见下文的项目自定义逻辑。

目标：一个没见过的 Maven 或 Gradle 项目，开发者能直接选测、启动，改完代码能验证新行为。能运行和走 JDT 是两项独立指标。拒绝、跑了零个测试、返回旧产物都不算通过；原生后端跑通也不等于实现了增量加速。

## 准则：每解决一类兼容性问题，都要证明有一定的通用性

修复要解释**哪种构建行为导致差异、改动依据什么通用事实、还有哪些场景不在结论内**。不能只靠触发问题的项目变绿就关闭整类问题，也不按仓库名、业务包名或某个样本的目录布局写分支。

- **原始复现**：固定提交、工具链和同一入口，保留原生对照和 joLink 修复前后的可观察结果。
- **独立变体**：至少换一个同机制但不同结构的项目或最小工程，主动改变会影响判断的变量，例如构建版本、模块关系、配置来源、任务顺序或输入增删。仅换项目名或重复跑原样本不算。
- **相邻反例**：用能揭露过宽适配的场景证明没有误伤。例如无改动应复用，而新增匹配文件应刷新；只补参数与改写 class 不能一概处理。按实际风险选例，不做全版本全组合穷举。
- **交叉验证**：用真实 MCP 覆盖 Fast Test、启动和 restart，核对实际后端及测试、HTTP 或产物行为。库项目没有主类时，使用隔离的最小调用方，并区分原项目与补充入口。把变体沉淀为可重复执行的测试，未验证的边界单列。

这条规则约束开发验收，不给用户的热路径添加检查。

## 先区分三个问题

| 层面 | 要回答的问题 | 例子 | 工作落点 |
|---|---|---|---|
| 构建工具 API | 相同信息在不同版本里怎么读？ | Gradle 4.10.2 的构建事件类型换过包；Maven 的执行计划来自内部接口 | 两个 Probe 各自处理 API 差异，导出相同含义的字段 |
| 构建插件行为 | 读到的是配置值，还是编译时真正使用的值？插件还产生什么？ | Spring Boot 在编译前补参数，Maven 先编处理器再编业务，编译后生成描述符 | 按作用、时机、输入、输出和消费者决定执行哪些步骤 |
| 项目自定义逻辑 | 用户脚本在本轮具体改变了什么？下一轮还能复用吗？ | buildSrc、引用脚本、动态参数、doLast 原地改 class | 能观察结果就消费结果；不能拆分的动作交还构建工具，并限定重新执行范围 |

这三层可能同时出现。升级 Gradle 不能自动解决插件换实现，识别插件也不能证明项目没有额外改写产物。第三方插件与项目代码做了同样的事，就应采取相同处理方式。

## 共同路径与性能约束

1. **定范围**：从请求定位构建入口、模块、目标测试任务或主类，只取需要的上游依赖。入口选择所需的真实目录优先取自构建模型。
2. **读事实**：缓存未命中时，让项目的 Maven/Gradle 在实际 profile、属性与工具链下解析。保留有序的源码、依赖、资源与生成目录，main/test 及其他 SourceSet 的编译和运行配置分别记录。不要以约定目录、插件存在或文件名代替实际选择。
3. **按依赖执行**：准备必要输入 → 编译 → 必要的产物加工 → 交给测试 Runner 或应用 JVM。Fast Test 与启动共享前面的实现和可共享的上游制品，不把测试专有配置、输出或运行状态带进应用。
4. **热路径只处理变化**：无改动复用；普通 Java 编辑优先 JDT 增量。构建模型没变化，不为查版本、验证后端或重复导出模型而重跑 Probe。已知的生成器读取了 Java 源码时，只在相关输入变化后做必要的准备。
5. **用行为验收**：编译成功不能替代结果验证。测试断言、HTTP 返回或实际加载的资源要能区分 A/B；改动标记要落到本轮使用的 class。HotSwap 和换 PID 都是更新方式，不是行为已生效的证明。

下文的能力分类是开发和排查方法，不要求新建一套状态机、持久化协议或对每次调用增加额外扫描。

## 一、构建工具 API：只维护我们真正依赖的差异

### 命令行也属于版本兼容范围

除了扫描 Probe 的 Java API，还要用真实发行版验证 joLink 自己传入的启动参数。运行器解析选项早于
Probe 加载；名称没变，值的类型也可能改变。按变更前、过渡版、变更后取样，检查 test、runtime 和原生任务。

- Gradle 从实际使用的 Wrapper 分发地址读版本，6.5.x 的 `org.gradle.unsafe.configuration-cache`
  使用枚举 `OFF`，6.6 起用布尔值 `false`。不增加 Gradle 进程，不改项目配置。见[命令回归](../tests/unit/test_gradle_build_root.py)。
- Maven 共用[基础参数](../src/jolink_runtime/launch/maven_cli.py)和[Reactor 命令](../src/jolink_runtime/launch/maven_probe.py)，
  只按范围加测试选择器、主类或编译模式。Maven 原生读取自己的项目配置和环境参数，joLink 不重复转发用户目标。
  两条链路均比较构建环境摘要；换参数只要求重新获取模型，不要求重编未变的 Java。见[跨会话回归](../tests/e2e/test_maven_build_arguments.py)。

### Probe API 的检查方式

- 从产品实际携带的两个 Probe JAR 开始。提取字节码中的外部类型、字段、方法和 JVM 描述符，在本地发行包里核对声明和继承链。对 Probe 实现的接口，补查新增的必实现方法。把反射、字符串类名、动态代理、插件自身类加载器另外列出，静态扫描不能判定这些行为。
- 先看公开 API。内部接口不可避免时，把变化隔离在读取这一项能力的地方。优先按运行时可用方法选择；只有接口相同而语义不同才按版本分支。不同代际的类型延迟加载，避免未使用的新类型拖垮整个旧版 Probe。
- 报告按“同一能力、同一差异”合并版本。缺类只是线索：例如旧文件集合接口已有适配，而构建事件监听的直接类型引用可能导致加载失败。类型齐全也不代表方法签名、执行时机或导出值正确。
- 若追踪 buildSrc 或引用脚本的接口不可用，先寻找等价来源；不能用空列表冒充已追踪。确实拿不全时只缩小相关缓存的复用范围，保留可运行的构建路径。
- 首批取 Gradle 4.10、5.x、6.x、7.x、8.x、9.x 和 Maven 3.3、3.5、3.6、3.8、3.9、后续 3.x 与 4.x 的代表版本；按本地发行包和各自能运行的 JDK 执行。缺环境单列，不能当作已覆盖。发现变化再补相邻版本，不做所有补丁版与 JDK 的笛卡尔积。

现有入口：[Gradle Java 任务](../java/gradle-probe/src/main/java/io/jolink/gradle/JavaTaskCompatibility.java)、[文件集合](../java/gradle-probe/src/main/java/io/jolink/gradle/FileCollectionInputs.java)、[配置输入](../java/gradle-probe/src/main/java/io/jolink/gradle/GradleConfigurationInputs.java)、[Maven 编译执行选择](../java/maven-probe/src/main/java/io/jolink/maven/CompilerExecutions.java)。
参考：[Gradle API 生命周期](https://docs.gradle.org/current/userguide/feature_lifecycle.html)、[Gradle 跨版本测试](https://docs.gradle.org/current/userguide/test_kit.html)、[Maven 执行计划接口](https://maven.apache.org/ref/3.9.9/maven-core/apidocs/org/apache/maven/lifecycle/internal/LifecycleExecutionPlanCalculator.html)。

## 二、构建插件：先区分配置、生成、编译和加工

以构建工具实际选中的 execution 或 task 为单位。Maven 读激活后的执行计划、参数绑定与工具链，不把 pluginManagement、禁用执行或未选中的 profile 当成实际任务。Gradle 读选中的 SourceSet、任务依赖、参数提供者和输出；[配置阶段和执行阶段](https://docs.gradle.org/current/userguide/build_lifecycle_intermediate.html)不同，配置结束时的值可能还不是最终值。

| 动作 | 优先做法 | 必须观察的证据 |
|---|---|---|
| 改目录、依赖、编码、编译级别或处理器参数 | 读生效值，直接传给共享模型；保留执行顺序和 main/test 隔离 | 选中了正确的类、JDK、处理器与参数；区分 source/target 和 release 对 API 的约束 |
| 编译前补参数 | 优先消费声明的参数提供者。已确认只补参数的动作，按其输入取最终参数，避免重复施加 | 对照真实编译任务，验证有/无处理器、可选配置文件、缓存路径和生成元数据。类名仅用于定位实现 |
| 生成源码、过滤资源、拷贝测试数据 | 由构建工具执行需要的生产任务，复用其输出，保留相对路径、覆盖顺序和内容编码 | 改输入、删文件、撤掉配置、再重开，运行结果都更新；同内容重写不应导致下游无谓重编 |
| 分次编译、处理器自举、上游特殊制品 | 让原生工具处理确实无法分开的部分；有稳定制品边界时复用上游缓存，普通下游仍争取走 JDT | 改上游 API 或处理器后下游看到新制品；未改上游时不重新编它，不误用本地仓库旧包 |
| 编译后写描述符、打包、织入或覆盖 class | 能单独执行的步骤接在 JDT 后，只在相关输入变化时执行；绑定编译器的变换保留原生任务 | 消费的是加工后的文件，包括同名、同大小但内容不同的 class |
| 仅检查或格式化 | 与生成、代码变换分开。按已有快速流程政策说明跳过项，正式构建负责完整检查 | 不修改用户源码；不能把会产出业务文件的任务当纯检查 |

例：Spring Boot 新旧配置动作除了名称，还可能改变描述缓存参数。先测处理器不存在、存在、元数据改变三种情况；再决定哪些处理可以共享。Light-4j 的处理器自举则属于编译顺序问题，不能靠多读一个参数解决。

## 三、项目自定义逻辑：让构建工具保留执行权

判断一个自定义动作时，先问：谁消费结果？结果能否在不重跑原始编译的前提下取得？下次怎么知道它变了？

1. **声明完整**。buildSrc、included build、外部脚本和自定义插件只是配置的来源。先让构建工具加载。若最终只增加源码目录、依赖或参数，就走普通模型；若声明了生产者，则跟踪真实输入与产物。输入可能是目录模式、未创建的可选文件、属性和环境变量，不只是一份构建脚本。
2. **有可观察的产物**。自定义任务生成 Java、资源或 JAR，尽量将原生步骤保留在产物边界之前。输入与结果可判断时复用；输入不透明但产物可比较时，必要时重新运行该生产者，结果不变不扩散到下游。
3. **只能在执行时知道**。例如 `doFirst` 动态改编译器选项、`doLast` 原地重写 class、Maven 自定义 Mojo 动态改项目。不能因为配置阶段看不到额外输出，就认定它没有副作用。优先使用构建工具提供的执行期事实或已验证的专门接口；不在 Probe 里试执行任意用户闭包。无法忠实分离时，保留受影响的原生任务和它的依赖顺序。
4. **隐藏输入或副作用**。网络响应、时钟、未声明的外部文件不能仅凭脚本哈希证明未变。没有可靠复用条件时，明确哪些步骤仍需原生执行或不能复用。缺凭据、私服不可达、Docker/数据库未启动等单列；不得偷偷修改业务项目或跳过必要步骤换取通过。

### 如何选择编译后端

- 直接建模的普通 Java 走 JDT。上游要原生加工时，优先寻找最小可复用边界，不让一个任务无条件拖走全工程。今天仍会整链原生的场景保持记录，不能当作已经实现混合编译。
- **编译器能否接受源码**与**是否必须执行某个构建动作**分开判断。对于仅有编译器兼容性疑问且输入完整的项目，复用[首次编译与后端记忆](../src/jolink_runtime/launch/compiler_backend.py)。JDT 成功不再附加一次原生对照。普通编辑报错不换后端掩盖错误。首次编译成功不能证明漏掉的织入、资源和处理器也正确。
- 后端选择跟随现有构建配置与编译环境失效。区分 test 与应用、不同的目标任务和工具链。只因换会话或普通 Java 编辑，不重复做首次验证。原生路径必须暴露选择原因，区分“必须原生”“可优化回退”和“尚无证据”。
- 若原生也不能完成，定位最早的真实错误，记录失败任务、后端、必要的日志和环境条件。只有同一提交、模块、工具链与选测下的原生对照，才能判断是否为 joLink 差异。

## 执行顺序与验收

1. **建立基线**：从已打包的 Gradle Probe 扫描，再扫 Maven。按差异分组，结合调用点与对应版本源码，区分已适配、确认缺口、待运行。同步跑一组真实插件和一组自定义行为，作为后续防回退基线。
2. **先解决模型拿不到**：旧 Gradle 监听接口、配置输入和普通项目启动；覆盖 buildSrc、引用脚本及无改动重开。Maven 复查生命周期计划、参数绑定、工具链与主/测试作用域。
3. **再解决可运行但绕远路**：按上表分别处理动态参数、Spring Boot 配置动作、平台 API 选择、上游多次编译。每类至少保留一个应当走 JDT 的例子和一个不能丢弃原生步骤的反例。
4. **扩大覆盖**：小工程固定行为跨版本运行，真实项目固定版本验证实际结果。大改或发版才手动执行[开源回归集](../tests/regression/java/README.md)，不把批量构建塞进普通 pytest 或产品启动。

每项修复用真实 MCP 交叉走 Fast Test、launch、restart，按影响验证冷启动、无改动、编辑、删除/撤参、进程重开。记录实际后端、原因、重建范围、耗时与目标行为。对快速路径看“是否多跑 Probe、是否变成 FULL、是否得到新产物”；对原生路径看“执行是否必要、是否可缩小范围”。原生对照是开发验收手段，不是用户每次使用时的额外步骤。

## 首批执行记录（2026-12-16）

基线 `88e494f`，只检查本机已有发行包和实际携带的 Probe。运行[离线审计脚本](../scripts/audit_probe_api.py)时传发行版的根目录（包含 `lib/`），不传可执行文件。以下从仓库根目录执行，`JAVA_HOME` 指向带 jmods 的分析用 JDK，本轮用 JDK 17，不改变项目的构建 JDK。

```sh
uv run --locked python -m scripts.audit_probe_api gradle "$GRADLE_HOME"
uv run --locked python -m scripts.audit_probe_api maven "$MAVEN_HOME"
```

可以一次传入同一工具的多个目录。脚本只读本地文件，不下载、不执行发行包；按相同差异分组，输出调用方。缺符号是待查线索，不以数量决定是否拒绝项目。检查 Gradle、Maven/Aether/Plexus 命名空间的直接引用和继承的抽象方法，借助 java.base 查继承方法。未模拟完整的 JVM 链接、插件类加载顺序、访问权限、反射和任务执行。

| 样本 | 静态候选差异 | 真实行为 |
|---|---|---|
| Gradle 4.10.2 | 26 | 原生通过；Fast Test 和 launch 在 settings 阶段均报 `ExecuteTaskBuildOperationType$Details` 缺失，未能 restart。与 Brigadier 相同，是首个待修点 |
| Gradle 5.2.1 / 6.0.1 | 20 / 18 | 两版均通过，不能把已有旧版分支的差异算成失败 |
| Gradle 6.7.1～8.14.4 的 15 个样本 | 0 | 抽测 6.9.4、7.6、8.14 通过 |
| Gradle 9.x 的 13 个样本 | 各 1 | `BuildIdentifier.isCurrentBuild()` 在旧分支；9.9.2 普通工程通过，未据此宣称复合构建通过 |
| Maven 3.1.1 | 2 | `getGlobalToolchainsFile`、`getToolchains`，仅静态线索，低于本次优先范围 |
| Maven 3.3.3～3.10.2 的 15 个样本 | 0 | 未逐版运行。Maven 4 尚未纳入本轮扫描 |

Gradle 小工程用同一 Java 8 目标、JUnit 4 资源断言和本机 HTTP 应用。4.x～6.x 用 JDK 8，7.x～9.x 用 JDK 17。通过指原生选测、真实 MCP Fast Test、launch 返回 A、改方法体后强制 restart 返回 B。不是跨版本全功能认证。

### 插件与自定义逻辑：首批正反例

- [Spring Boot 3.5.0](../tests/e2e/test_gradle_configuration_actions.py)：真实配置处理器、额外参数与元数据修改走 JDT；增加改变产物的动作后验证原生执行。Fast Test 与启动、restart 的 HTTP 结果均通过。没有据此宣称新版 Boot 动作已适配。
- [自定义 JavaCompile](../tests/e2e/test_gradle_compile_actions.py) 的 `upstream-plugin`、`project-test`：上游插件与仅测试阶段的 class 改写分别验证，原生对照、Fast Test、应用与重启通过。测试专有行为不能改变应用行为。
- [Maven 资源与描述符](../tests/e2e/test_maven_generated_resources.py)：Fast Test、应用、重启及错误恢复通过。[AntRun 模板](../tests/e2e/test_maven_source_preparation.py) 单独验证 Fast Test：无关编辑不重复生成，模板变化能让原断言失败，恢复后重新通过，重开可复用。该模板用例未覆盖启动。

以上是修复前的定向基线，不是对全部开源回归集的重新验收。

## Gradle 内部 API 首轮收敛（2026-12-16）

针对实际分发的 `modules29` Probe 复扫同一批 31 个 Gradle 版本。归类如下：

- **加载与配置追踪**：从当前发行版解析构建任务事件接口，继续用构建身份和任务路径追踪 buildSrc。Gradle 4 的任务动作由无参工厂创建；归档路径和测试过滤分别使用当前版本可用的 API。旧版没有排除模式 API，不影响读取已有的包含模式。
- **文件集合**：按运行时实际提供的 `visitRootElements`、`visitLeafCollections` 或 `visitStructure` 取输入，保留目录与匹配规则。4/5 的归档要记录原始压缩包，不能只记录上次展开的文件；6.0.1 的两个文件树回调没有 mirror 参数。原先 6.0.1 普通工程通过，但使用 `zipTree` 时实际抛出 `AbstractMethodError`，说明简单工程覆盖不足。
- **复合构建**：读取生产工程复用已有项目状态适配。选测位于外部构建与依赖外部构建是两种情况。命令行直接指定外部任务在 6.7.1 失败、6.8.3 通过。6.8 之前仅原生编译阶段将外部任务交给 Gradle 的 `IncludedBuild.task()`，本工程任务仍按原请求执行；不增加第二次 Probe。
- **保留的静态候选**：4.10.2 / 5.2.1 / 6.0.1 分别为 24 / 20 / 16 项，主要是现代 API 的分支引用；已扫 6.7.1～8.14.4 样本为 0。9.x 的 1 项为旧版归档 API，调用仅在 5.1 之前。静态结果不包含反射方法是否可用，也不证明每个分支都已覆盖。

### 本轮通用性证据

| 场景 | 原始问题与变体 | 实际结果 |
|---|---|---|
| 普通 Java 和真实库 | Brigadier `9ba4f13c` 的 `StringReaderTest` + 独立资源读取应用 | 原项目原生、MCP 均 65/65，暖跑编译 0，编辑后实际增量编译 1，字节码标记可见。库无原生 main，隔离副本另加调用 StringReader 的 HTTP 入口，启动 A、修改后 restart B |
| 工程与任务身份 | 普通子模块、外部构建内选测、依赖外部构建三种结构 | 4.10.2、8.14、9.9.2 的定向对照通过。前两类可用 JDT，跨构建依赖由 Gradle 原生编译。跨构建调用另测 5.2.1、6.7.1 与 6.8.3 |
| 配置与失效 | 只改 buildSrc 切换 Java 源根；单独修改外部脚本；给原为空的文件树添加不匹配文件、匹配文件、删除匹配文件 | 无关文件不重编，相关改动刷新；Java 变体在 Fast Test 看到 B 后，旧进程仍返回 A，restart 后返回 B |
| 归档输入 | 6.0.1 的 Java 源 ZIP 触发缺回调；4.10.2 的编译动作读取 ZIP 中的配置，原先启动正常但只换 ZIP 后误用旧输出 | 源 ZIP 的 6.0.1 用例通过；配置 ZIP 的 4.10.2、5.2.1、6.0.1、9.9.2 均验证无变化复用、只改 ZIP、Fast Test、应用和 restart。没有据此宣称全部归档源码可增量更新 |

复测入口：[工程边界](../tests/e2e/test_gradle_build_boundaries.py)、[任务动作](../tests/e2e/test_gradle_compile_actions.py)、[发版脚本](../tests/regression/java/README.md)。前两者使用现有真实 MCP 测试开关，分别指定 Gradle 可执行文件、版本与适配的 JDK。已确认的共享资源提前可见与旧 Gradle 参数缓存问题见[未解决项](java-compatibility-followup-2026-12.md)，不计入通过项。

## Gradle 编译配置动作（2026-12-17）

按[动作与输入语义](gradle-modules.zh-CN.md#编译配置动作与原地改写-class)判断是否可以复用 JDT，分开验证：

| 场景 | 可观察结果 |
|---|---|
| Spring Boot 3.5.0、4.2.0 有处理器 | 原生对照与 JDT 合并附加元数据，修改后 Fast Test 和 HTTP 均更新。4.2.0 只适配动作时曾在无改动下多编 2 个文件；隔离临时描述缓存后，复跑和重开均编 0 个文件 |
| Boot 4.0.10、4.1.1、4.2.0 无处理器 | 即使存在配置动作，也不为它单独启动原生编译。修改方法后 restart，HTTP 从 A 变 B |
| 两种非 Boot 实现 | 独立插件从声明的文件计算参数；另一具名 Action 只追加常量。分别切换配置文件、修改 buildSrc 实现，验证 `-parameters` 反射结果和 A→B→A，不修改业务源码 |
| 不能放宽的反例 | 同一具名动作增加写文件操作，或 Boot 旁增加不透明闭包，保留原生，标记不重复写；只在 test 中附加 javac 专属参数不能迫使应用 main 也改用原生 |
| 固定 Spring AI 项目 | 本轮解除的是配置动作本身的阻塞。编译时还涉及 AOT 产物，已在[跟进文档](java-compatibility-followup-2026-12.md)单独记录，不把原生通过算成 JDT 命中 |

回归入口：[编译配置动作](../tests/e2e/test_gradle_configuration_actions.py)与[编译产物改写](../tests/e2e/test_gradle_compile_actions.py)。
离线测试需预热相应插件和处理器，处理器 JAR 也可通过测试专用的 `JOLINK_BOOT_PROCESSOR_HOME` 指向本机目录。
静态审计只覆盖直接引用；读取陌生插件字节码属于可选能力，无法识别时保留原生路径。

### Gradle 读编译产物的生成器（2026-12-17）

按[生成器依赖和产物](gradle-modules.zh-CN.md#生成器需要先读-class-时)分批，不按任务名称分流。
先用已知样本和两个自定义 JavaExec 用例实现并实测，再从 GitHub 选下面两个新样本。
独立原生副本与 MCP 副本分开；只在临时副本加观察点或改返回值，未改编译配置。

| 样本 | 真实 MCP 观察 |
|---|---|
| 已知 Spring AI `42bdf6dd`，Gradle 9.9.2，Java 25 | 隔离 Ollama 服务和自动拉取。带临时 HTTP 路由的 ChatbotTests 1/1，冷编 102、复跑 0、编辑后 1。启动冷编 94，restart 后 A→B。重开后用 JVM 参数 `-Dspring.aot.enabled=true` 确认启动日志为 AOT-processed，编辑后 B→C，再次 restart 编 0。 |
| 自定义生成器，Gradle 8.14 | 生成器来自 main 或独立 tooling；后者还写入非空 class 目录。验证重开、源码与二进制变化、资源改名、删除、失败恢复，测试侧更新不改变旧 JVM。见[真实 MCP 用例](../tests/e2e/test_gradle_stages.py)。 |
| [独立样本 demo-profile-aot](https://github.com/sdeleuze/demo-profile-aot/tree/f58b838f24787419de9a41e22d5e8af17822c10d)，Gradle 7.6，Java 17 | 原版 contextLoads 原生和 MCP 均 1/1；JDT 冷编 34、复跑 0。原程序是命令行应用，另加临时 HTTP 观察点读取 `AotDetector.useGeneratedArtifacts()`。强制 AOT，restart 增量编 2，HTTP 从 `aot=true/A` 变成 `aot=true/B`，无改动再次 restart 编 0。Gradle 日志中选中的 JavaCompile 为 SKIPPED，生成任务实际执行。 |
| [独立样本 realworld](https://github.com/softwaremill/realworld-spring-boot-native/tree/bf9a2d961abde66f24602926ec90f98ea10b754b)，Gradle 7.6.1，Java 17 | 识别出生成任务，但上游编译动作仍走原生。启动、restart 和 HTTP 更新通过，选测因测试 JVM 的临时依赖被清除而失败，见[跟进记录](java-compatibility-followup-2026-12.md)。不计入 JDT 通过。 |

独立样本通过同一临时 init 脚本补充插件和 Maven 仓库镜像。以上不是 GraalVM native-image 构建测试，也不覆盖未声明的外部输入。

### 任务、模块和构建图：交叉验证与领域盲测（2026-12-17）

在 `8471338` 上继续实现，先用已知用例交叉验证，冻结产品和测试后再选新仓库。
按 GitHub 的 csv、compression 主题中 Java 仓库的 star 次序，排除既有回归集，
选有 Gradle Wrapper 和 Java 测试的普通 JVM 项目。没有按构建插件或成功率筛选。

- 任务：[共享生成源码](../tests/e2e/test_preparation_reuse.py)只生成一次，按主、测各自的文件选择同步；
  JSqlParser 的应用修改语法输入后增量编 1 个文件，测试工程仍有独立的泛型诊断，走 Gradle。
- 模块：[上游编译动作](../tests/e2e/test_gradle_compile_actions.py)验证任务图。上游原生加工后，
  测试和启动复用同一个输入版本。只改下游 Java 不调用 Gradle，改上游后新版本只编一次。
- 原生图：RealWorld 保留原生增强。Agent JAR 未被 clean 破坏，选测 3/3，无改动测试和重启均编 0。

| 独立样本 | 原生 / 真实 MCP 选测 | 临时调用方与限制 |
|---|---|---|
| [FastCSV 7f5cb19](https://github.com/osiegmar/FastCSV/tree/7f5cb19e6ac06f412ffcd41706032b2562c35245) | `CsvScannerTest` 均 65/65，JDT 冷编 67，复跑 0 | Gradle 9.8.2，两个入口使用同一临时依赖仓库补齐固定版本。写入 CSV 的 HTTP 返回从 `"A,B",one` 变到 `"A,B",two`。 |
| [Junrar 51ea7dc](https://github.com/junrar/junrar/tree/51ea7dc09262bd56cd191159acddea31bee65c5b) | `ArchiveTest` 均 26/26，JDT 冷编 229，复跑 0 | Gradle 9.7.1，同版本 bin 替代 all。离线启动多解析了测试依赖，联网后成功。分卷名 HTTP 返回从 `one.part02.rar` 变到 `two.part02.rar`。 |

两项均用 JDK 25 启动构建，先选测原测试类，另在隔离副本中增加调用库 API 的 HTTP 入口。
修改调用方后均再次选测，实际增量 restart 编 1、无改动重启编 0，已恢复临时改动。
这不代表运行了全套测试，也不把联网后成功计作离线启动通过。新问题见[跟进文档](java-compatibility-followup-2026-12.md)。

### Gradle 主类与 JavaExec 识别（2026-12-17）

按[源码集与主类](gradle-modules.zh-CN.md#java-sourceset-与额外输出)选择应用运行依赖。
先验收无关、歧义、惰性、显式匹配、JPMS 等场景，再冻结产品和测试。按 GitHub
CLI、JSON 主题的 Java 仓库 star 排序，排除既有样本，选择有 Gradle Wrapper 和
Java 测试的 JVM 项目，不按是否存在 JavaExec 或插件类型筛选。

| 仓库 | 选测（原生 XML / 真实 MCP） | 应用与 restart |
|---|---|---|
| [JReleaser de919ec](https://github.com/jreleaser/jreleaser/tree/de919ece89ba7cb79dc96ef7f63993d07e9996e0) | `SemanticVersionTest` 两边均 45/45 | Gradle 8.14.3，保留自定义编译动作，原生后端。HTTP 从 `1.2.3` 变为 `2.3.4` |
| [Pkl bc54f45](https://github.com/apple/pkl/tree/bc54f45dc750c04a81cab4a81c2396143a9ea6a4) | `JavaTypeTest` 两边均 24/24，额外输出使用原生后端 | Gradle 9.8.1，原生上游、JDT 入口；应用未混入测试代码生成器。修改后增量编 1，HTTP 从 `Optional<String>` 变为 `Optional<Integer>` |

初次下载遇到 TLS、插件解析失败和外层测试脚本超时。补齐原版本依赖、延长临时脚本等待后复测；
JReleaser 使用同版本发行包提供的 Wrapper JAR。原项目只跑上述选测，另在隔离副本添加
临时 HTTP 调用方验证库 API；两项目无改动复测、再重启均编 0，已恢复临时源码。

## 2026-12-20：Maven 与 Gradle 的后端决策及上游边界

[后端决策](../src/jolink_runtime/launch/compiler_backend.py)在两种构建工具、Fast Test 和应用间共用。
只有首次 JDT 编译诊断会触发一次同范围的原生编译；Gradle 配置动作的旧 Lombok 例外沿用。
JDT 成功不会再跑原生对照。两边都失败时保留源码诊断与原生错误和日志，不记为成功。
选择存在各自的 Build World 中，不在测试和应用之间互相覆盖。已确认的后端不因普通编辑报错而改变。
命中原生不意味着执行整个 test 生命周期，Runner 仍独立运行。首次两边都编会增加冷启动耗时；
仅修源码不重新比选，编译模型改变后才会重选。[同源对照](../tests/e2e/test_compiler_backend.py)
覆盖上游已经拆分、下游 JDT 又失败时恢复原生依赖图，以及 JDK 25 下显式 `proc=full`
与默认 classpath 处理器发现的区别。

- 任务：保留 Maven 准备/后处理、Gradle 生成器分阶段执行；不尝试把任意用户动作翻译给 JDT。
- 模块：Maven 能从执行计划判明的上游多次编译沿用 reactor 制品缓存。其余可分离的
  原生主编译按 [Maven](../src/jolink_runtime/launch/maven_upstreams.py) 或
  [Gradle](../src/jolink_runtime/launch/gradle_upstreams.py) 的依赖事实，
  [取上游闭包并按输入版本复用私有产物](../src/jolink_runtime/launch/native_upstreams.py)。
  上游有独立测试输出时不以主 class 目录冒充测试制品。下游编辑不重复编上游；跨版本的二进制
  变动可能让下游 FULL。若目标本身要求原生，或上游反向依赖目标，则保留原生构建图。
- 参数：允许独立的 `-XDcompilePolicy=simple|byfile|bytodo` 和 `-XDignore.symbol.file`
  首次使用 JDT 的目标平台。没有把 `-XD` 一律当警告，也不改正式构建参数。
  [JDK 8 符号控制](../tests/e2e/test_maven_legacy_levels.py)对照真实 javac 的带参和无参结果。
  [双模块回归](../tests/e2e/test_maven_upstreams.py)另验多次编译、javac 设置和旧 Lombok。

多次编译还有一种容易漏掉的变化：第一次执行产出常量，第二次执行将常量内联。
只改常量 A → B，原生 Maven Compiler 3.13.0 对第二次执行报告无改动，`javap` 仍见 A，
干净编译才是 B。只在实际运行同一模块的后续同名 compiler goal 时复用输入刷新逻辑，
保留已失去最后一个源文件的执行记录，让 Maven 自己清理旧 class。命中上游制品缓存不执行编译。
测试同时核对 A → B、分别删除两轮的源文件、恢复、无改动重开及下游独立 HotSwap。

### 三轮盲测

每轮先将当时的产品源码复制到独立目录，再按 GitHub Java 主题星数顺序选取回归集外的项目，
没有依据测试结果换掉失败样本。三轮分别使用 semver、barcode 与 feature-flags、rate-limiter，
上游多轮编译补测后另从 cron 主题取前两项。
从同一提交的独立副本做原生对照；Maven 3.9.11 或项目 Gradle Wrapper。表中为原选测通过数，
不是全库测试或抽样成功率。Togglz 的 POM 禁止上游 0 测试，原生另选了 core 的
`NamedFeatureTest` 1 项，不计入表内。

| 轮次 | 仓库与固定提交 | 构建 / JDK | 模块与选测 | 原生 / MCP | 后端与 HTTP 实际响应 |
|---|---|---|---|---|---|
| 1 | [zafarkhaja/jsemver 75b5abe](https://github.com/zafarkhaja/jsemver/tree/75b5abe97ca55c4569ea84e09330db22a0df2db7) | Maven / 8 | `VersionTest` | 202 / 202 | JDT，1.2.3 → 2.3.4 |
| 1 | [jgitver/jgitver f02ab85](https://github.com/jgitver/jgitver/tree/f02ab852cb8409fd01eb47e9cdd6b3655fde1fb7) | Maven / 8 | `VersionTest` | 18 / 18 | JDT，1.2.3 → 2.3.4 |
| 2 | [zxing/zxing bd7c658](https://github.com/zxing/zxing/tree/bd7c658ddf73b7ae8dd8c48d216366c4012e1dfd) | Maven / 17 | `javase / BufferedImageLuminanceSourceTest` | 6 / 6 | core 缓存 JAR + JDT，1 → 2 |
| 2 | [togglz/togglz 9fe5d44](https://github.com/togglz/togglz/tree/9fe5d441766f207a96ece815e13a97facdf6742c) | Maven / 17 | `testing / TestFeatureManagerTest` | 5 / 5 | 两个模块均 JDT，1.2.3 → 2.3.4 |
| 3 | [resilience4j/resilience4j 2671d78](https://github.com/resilience4j/resilience4j/tree/2671d78c7b9852f9947199a932b26e050c0c6d65) | Gradle 9.4.1 / 21 | `resilience4j-ratelimiter / RateLimiterRegistryTest` | 24 / 24 | Gradle 生产 core，JDT 编译限流模块，1 → 2 |
| 3 | [failsafe-lib/failsafe ed3f927](https://github.com/failsafe-lib/failsafe/tree/ed3f92739669769274cf5c9567fd422929c20ad2) | Maven / 17 | `core / RateLimiterBuilderTest` | 2 / 未执行 | JDT 冷编回退 Maven；TestNG 监听器失败。应用 1 → 2 |
| 3 | [bucket4j/bucket4j 64dd591](https://github.com/bucket4j/bucket4j/tree/64dd5917e5b66ebf9294de77c7aba5b64b7bffd1) | Maven / 17 | `bucket4j-core / ConsumptionProbeTest` | 2 / 2 | JDT，1 → 2 |
| 补测 | [xuxueli/xxl-job 693d276](https://github.com/xuxueli/xxl-job/tree/693d27640be76d02ed7214ede57ce75f7f9ebb71) | Maven / 17 | `xxl-job-core / XxlJobFileAppenderTest` | 未执行 / 未执行 | JDT 编译 53 个文件；两边均缺 JUnit 类。应用 1.2.3 → 2.3.4 |
| 补测 | [apache/shardingsphere-elasticjob cb3494c](https://github.com/apache/shardingsphere-elasticjob/tree/cb3494ccb3d2d68ac3aa6d0bf01c879b406c383f) | Maven / 17 | `api / JobConfigurationTest` | 13 / 13 | JDT，1.2.3 → 2.3.4 |

所有原选测均在添加临时入口前运行。应用侧在隔离副本用临时 HTTP 入口调用库 API，
先观察旧值，改入口后再次选测，确认旧 JVM 仍返回旧值，强制 restart 后验证新值；
无改动再重启及重开 MCP 后核对输出。临时源码已移除。七个通过的 JDT 选测无改动均编 0，编辑后均编 1。
XXL-JOB 的 POM 默认 `maven.test.skip=true`；原生显式开启测试后与 MCP 一样缺少
`org.junit.jupiter.api.io.TempDirDeletionStrategy`，不以 Maven 显示构建成功作为选测通过。
Failsafe 的 Runner 失败没有因重开而消失，不算通过。Resilience4j 的测试还需
`testFixtures`，和应用依赖的上游任务集合不同，不能据此声称两边共用了同一份制品。
