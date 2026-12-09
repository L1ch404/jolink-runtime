# 同版本 Temurin JRE 作为 Worker：兼容性、安装体积与 RSS 对照

实验时间：2026-12-08 至 12-09。产品基线 `429201d`，macOS ARM64、16 GiB 内存。
**前期对照实验没有切换产品默认运行时，也没有修改 JDT、Worker JAR、Maven/Gradle Probe 或运行编排。**
使用已有 `JOLINK_WORKER_JAVA_HOME` 指定被测运行时。应用、构建工具与 Test Runner 的 JDK
分别保持原配置；不能把本文理解成“用户开发 Java 不再需要项目 JDK”。

后续修复（2026-12-09）：下文发现的“目标平台自动选 Worker 目录”已移除。
实验数据和反例保留修复前事实；处理器调用系统 javac 的 JRE 差异仍未改变。
该解耦修复当时未改变默认运行时。随后按用户决定，2026-12-09 至 12-10 的交付改动已切换为
同版本 Temurin JRE；编译器、业务 JDK 和特殊处理器策略不变，见第 9 节。

## 结论

- **安装减重成立。** 同版本官方 Mac ARM64 JRE 压缩包比 JDK 小约 76%，运行环境文件
  总量小约 55%。其他受支持平台的官方发布包也小约 75%～79%。
- **主要开发链路可以运行。** 已覆盖 JDT FULL/增量/失败恢复/重开、Maven/Gradle、
  多模块、main/test 分离、Lombok/MapStruct、APT 文件与归档、JPMS、Fast Test、
  HTTP 启动/HotSwap/restart，以及调试表达式与状态操作。
- **纯 JRE 不是完整 JDK 的无条件等价替代。** 已实测一个处理器内调用系统 javac 的
  反例：JDK Worker 成功，JRE Worker 编译失败。还复现了 Worker home 被兼作 Java 21
  目标平台时缺少 JDK 模块的差异。不能靠一般用例通过抹掉这两项差异。
- **RSS 没有显示出稳定、显著的下降。** 一些阶段略低，MyBatis 基本相同；安装体积
  的缩减不会按同样比例反映到内存。JRE 不是解决 Worker 大内存占用的主要手段。
- 目标平台的隐式 Worker 候选已在后续修复中删除；默认交付已切换为 JRE，保留完整
  JDK 覆盖入口。特殊处理器差异按用户决定先记录，不加版本黑名单、预扫描或自动回退；
  Windows/Linux 运行验证仍待补充。

## 1. 运行时身份和隔离

两组都是官方 **Eclipse Temurin 21.0.12.1+1 HotSpot**，不是不同版本或不同供应商的比较。
来源：[Temurin 官方发行页](https://github.com/adoptium/temurin21-binaries/releases/tag/jdk-21.0.12.1%2B1)。

本机 JRE 文件：`OpenJDK21U-jre_aarch64_mac_hotspot_21.0.12.1_1.tar.gz`。
下载后与官方 checksum 文件、Release API digest 对齐：

```text
dec50fc6f9fcd4fe3ae8cabf5a5fa68f6afc48841f7698e468e9aa5d54beed84
```

- `lib/server/libjvm.dylib` 两组 SHA256 相同，说明使用的是同一份 JVM 实现。
- JDK 有 69 个模块，JRE 有 49 个模块。JRE 保留 `java.compiler` 公共接口，
  不含 `jdk.compiler`（javac 实现）；没有 `bin/javac`、`bin/jcmd`。
- JDT Core/ECJ 均为 3.46.0。Worker JAR SHA256 为
  `78fad2a3a7fc344de93c2e405b1097a20057b5625b457c01d9ede417ea67bb6b`，两组不变。
- 测试目录与产品缓存隔离；没有用 JDK 那组的编译产物填充 JRE 的冷工作区。
- 矩阵采样累计记录 628 个 JRE Worker 进程（包含重开与失败恢复），实际 executable
  均指向被测 JRE 的 `bin/java`，未发现默默回退到 JDK。

## 2. 安装体积

MiB = 1,048,576 字节。下表来自同一官方 Release 的资产大小；Windows/Linux 在这里
只是发布包体积对比，不是已经运行通过。

| 平台 | JDK 压缩包 MiB | JRE 压缩包 MiB | 减少 |
|---|---:|---:|---:|
| macOS ARM64 | 190.8 | 45.9 | 75.9% |
| macOS x64 | 185.3 | 40.2 | 78.3% |
| Windows x64 | 195.6 | 46.7 | 76.1% |
| Windows ARM64 | 183.8 | 38.2 | 79.2% |
| Linux x64 | 197.9 | 49.6 | 74.9% |
| Linux ARM64 | 196.1 | 48.8 | 75.1% |

本机展开后，运行环境 Home 内文件的逻辑字节总量：JDK **334.5 MiB**、JRE **150.3 MiB**，
减少约 **184.2 MiB / 55.1%**，不含文件系统分配开销。JDT 插件及项目依赖不因此缩小；
不能把“Java 运行环境压缩包减少 76%”写成“joLink 全部安装成本减少 76%”。

## 3. 现有测试矩阵

从既有测试中执行了 191 个不同用例，覆盖 target/application JDK 8、11、17、21。
合并定向重跑后：**181 passed、7 个已有 XFAIL、3 个已有求值失败**。
不是宣称整个仓库所有可选 E2E 都跑过，也没有把 XFAIL 计为已支持。

| 范围 | JRE 结果 | JDK 对照 |
|---|---|---|
| Worker 编译、持久化、GC、代码片段、显式 Lombok/MapStruct | 32 passed，4 XFAIL | 同样 32 passed，4 XFAIL |
| 产品生命周期、编译配置、Maven/Gradle、多模块、APT、JPMS | 93 项修正夹具后通过 | 原失败对应的 main/test 与 Processor 场景分别 6/6、11/11 |
| 调试求值、捕获、随机值、状态序列和完整上下文 | 40 passed，3 XFAIL，3 failed | 同样 40 passed，3 XFAIL，3 failed |
| 构建/测试 JDK 选择及资源处理 | 16 passed | 同样 16 passed |

编译核心部分直接驱动真实 Worker；产品及调试用例通过真实 stdio MCP/JVM 验证，
不是全部用 mocks。关键断言包括增量实际发生、编译错误/恢复、测试失败可见、测试不会
更新运行中应用、同 PID HotSwap、换 PID restart、sourcepath/归档读取、持久化重开。

三个求值失败是已有的泛型类型变量、super/外部实例等上下文缺口。
JDK/JRE 的 795 条上下文观察具有相同的匹配/错误结果，不是 JRE 新增回归。
7 个 XFAIL 是原有命名局部类、private-reference、static-import 问题。

### 本轮校正的测试夹具

首轮产品矩阵为 84 passed / 9 failed，失败记录没有删除：

- 一个 Java 21 用例把 `managed_worker_java_home()` 同时用作构建 JDK，导致将 JRE
  交给构建工具。现在优先使用独立配置的 target/build JDK 21。
- 四份旧测试夹具给 JavaCompile 加了“执行就抛错”的 doFirst。现产品会正确保留这种
  编译动作并转原生编译，因此旧夹具自己制造了失败，完整 JDK 对照也失败。
  移除这类与当前场景无关的动作；保留“不得执行原生 Test 任务”的断言，并在 scope
  用例增加真实 JDT 编译计数/项目原生 class 输出未产生的断言。
- 对应 main/test、Processor、环境/资源场景均以 JDK 和 JRE 双向重跑通过。
  没有改产品策略来让测试过关，定制编译动作仍由原有独立回归覆盖。

普通回归另有 1,610 项通过。独立安装 wheel 后，以 JRE Worker 完成真实 MCP 的
启动、HotSwap、restart、Fast Test、调试、停止/清理 smoke。

## 4. 真实项目和处理器

| 项目/场景 | 实测范围与结果 |
|---|---|
| MyBatis 3.5.19 `ee0d4f483` | 1,316 main/test 源码，main 8/test 17；87 项所选测试在两组均通过，冷/暖/重开通过 |
| Petclinic `818c413` | 50 main/test 源码，Java 17；2 项原选测在两组均通过，冷/暖/重开通过 |
| RoaringBitmap 1.0.0 `578a516` | Gradle 6.9.4 / 构建 JDK 11；196 源码，18 项所选测试，两组冷/暖/重开通过 |
| Spring Boot H2 既有项目 | 隔离副本增加专用回归端点/断言，Java 11；既有 MCP 用例验证真实 HTTP、改动、测试与运行隔离、重新准备/复用 |
| Lombok / MapStruct | 既有用例覆盖 Lombok 1.18.30、1.18.48，MapStruct 1.6.3；显式/隐式 APT、main/test 分离、生成源码、配置变化通过 |
| QueryDSL 5.0.0 | 实际 processor 生成 Q 类型并执行断言；显式选择 Java 8 可用的 Generated 注解后两组均 1/1，暖跑/重开通过 |

上述主要项目确实经过 JDT Worker。Commons Codec 的额外基线虽 67/67，但实际选择
`maven_native`，没有拿它来证明 JRE Worker 的编译兼容性。

Petclinic 另完成 JRE 下的完整 HTTP 改动闭环：

1. 原始 `/vets` 返回 James；原选测通过。
2. 临时修改控制器使列表反转，原测试准确变红；修改预期后测试恢复通过。
3. 此时运行中应用仍返回 James，Fast Test 未污染运行产物。
4. 默认 restart 实际采用 HotSwap，同 PID，HTTP 改为 Sharon。
5. 强制 restart 换 PID，HTTP 仍为 Sharon。

使用内存 H2、loopback 端口并关闭 Docker Compose 自动启动；临时源码修改最终恢复。
首次辅助脚本错误地假定 HotSwap 返回体包含 pid，已改为查询实际 status 后完整重跑；
这不算产品失败，也没有靠删掉 PID 断言过关。

环境与非 JRE 差异单独保留：RoaringBitmap 初跑缺离线插件缓存，补齐同版本公开依赖后
重跑通过。QueryDSL 默认生成 `javax.annotation.processing.Generated` 与 Java 8 目标 API
不符，JDK/JRE 均失败；显式使用 `querydsl.generatedAnnotationClass=javax.annotation.Generated`
后通过。没有将这两次失败归因于 JRE，也没有将未配置的 QueryDSL Java 8 场景记为通过。

## 5. 已实测的 JRE 差异：系统 javac

额外构造一个合法 APT 处理器：通过 `ToolProvider.getSystemJavaCompiler()` 编译一个
私有临时 helper，再通过 Filer 生成业务类。这是实际执行的能力对照，不是静态猜测。

| Worker | Fast Test | 应用启动 |
|---|---|---|
| 同版本 Temurin JDK | 生成代码、断言通过 | HTTP 返回预期值 |
| 同版本 Temurin JRE | `NO_SYSTEM_JAVA_COMPILER`，编译失败 | 同样在编译阶段失败 |

原因是 JRE 有 JSR 199/269 的接口模块 `java.compiler`，没有 javac 实现模块
`jdk.compiler`。joLink 自己使用 ECJ，不意味着它加载的任意第三方处理器都不需要 javac。
本轮开源项目没有触发这个反例；该反例也不能外推成“所有 APT 都不能用 JRE”。
不应通过伪造 JavaCompiler、静默删处理器或忽略错误把它改成假成功。

### 后续处理：准确报错，先记录、不实现特判（2026-12-09）

当前证据仅证明能力差异：这是专门构造的处理器对照，没有确认某个主流处理器的
正常 APT 路径普遍执行嵌套 javac，也没有在本轮真实项目中碰到这个失败。
因此保留为兼容性观察，不把它当作常见阻塞或仅凭它阻止 JRE 试用。

用户决定先记录。后续若需要更明确的错误提示，方向是**执行时按证据归因**：

- 正常处理器照常执行，不因为使用 JRE 或存在 APT 就提前拒绝，不扫描全部处理器
  字节码来猜测是否会调用 javac，也不新增注解/项目白名单。
- 仅在真实处理器执行路径出现明确缺失 JDK 编译器能力的证据时，结合该 Worker 的
  实际运行时能力，说明处理器需要完整 JDK；保留原始诊断/异常链及可取得的处理器名称，
  建议通过现有 `JOLINK_WORKER_JAVA_HOME` 使用完整 JDK 后重试。能力信息只需在故障
  归因时获取，不为正常请求增加重复扫描或子进程探测。
- 普通 NullPointerException、业务源码缺类、一般编译错误，或 Maven/Gradle 构建进程
  的 javac 故障，都不足以证明是 Worker JRE 缺少 javac。无法确认时仍保留原错误，
  不强行改成“需要 JDK”。对照中的 `NO_SYSTEM_JAVA_COMPILER` 是我们写的标记，
  不是第三方处理器通用的错误协议，不能据此设计一个关键词匹配就宣称准确覆盖。
- 这里的“拒绝”是让已失败的这一轮编译停止并如实返回，不执行测试、不应用失败输出。
  不静默忽略处理器，也不在未讨论前添加自动下载/切换/重编框架。

不能承诺百分之百识别：处理器可能吞掉异常、自行降级，或者把缺编译器包装成不明确的
错误；仅靠外层错误分类无法全部识别，更不能从“没有异常”推导生成语义一定正确。
未来实现至少保留“缺系统编译器”的正例、普通 NPE/源码错误/构建工具错误的反例，
以及切回完整 JDK 后的恢复；Fast Test 与启动/restart 共用归因并真实交叉验证。
本次只记录，没有增加产品错误码、拒绝条件或自动回退。

### 已修复的耦合：Worker 曾被兼作 Java 21 目标平台

修复前，`select_target_system_home()` 在找 Java 21 目标库时，会把 `managed_worker_java_home()`
加入候选。默认是完整 JDK，因此此前能提供完整平台；改为 JRE 后不能再作同样假定。

额外隔离对照保留构建 JDK 25，隔离用户级 SDK 注册，不提供另一个 JDK 21，直接调用
产品的目标平台发现及真实 Worker 编译。源码只引用 `com.sun.source.tree.Tree`：

- JDK Worker：选择完整 JDK 21 目标库，FULL 编译通过。
- JRE Worker：选择 JRE 21 的 `jrt-fs.jar`，缺少 `jdk.compiler` 中的类型，出现
  `The import com.sun.source cannot be resolved` / `Tree cannot be resolved`。

这是共享目标平台发现层与真实编译的复现，不是又完成了一次 Maven/MCP 端到端测试。
常规矩阵中的 Java 21 构建/目标 JDK 单独提供，因而没有触发它。当前默认 JDK 交付
没有被本轮改动影响；正式切换应让 Worker 运行环境和完整目标平台保持各自职责，
不能把缺少的目标 API 当成业务代码错误，也不能仅凭 source/target 数字相同就视为等价。

后续按用户决定直接删除这项候选：目标平台只沿用项目偏好、JAVA_HOME、本机 SDK 目录、
IDE 注册及 PATH 发现，不再为此调用/下载 joLink 私有运行时。不新增路径黑名单；用户
显式指定的完整 JDK 仍可使用。没有匹配平台时沿用原有缺失提示，不拿 Worker 补齐。
Fast Test 模型升为 v26、启动模型升为 v21，旧模型重新 Probe 一次，避免旧缓存继续
保存此前的隐式选择。不主动删除编译工作区；编译配置相同仍复用，真实目标 JDK 变化
则由已有身份机制处理重建，不增加每轮扫描或校验。

验证：4 个目标选择单元用例在修复前失败、修复后通过；普通回归 1,616 项通过。
真实 MCP 下，Worker JRE 与完整 Worker JDK 各跑 4 组，覆盖 Maven/Gradle、目标 8/17/21、
构建/应用 JDK 25 + 独立目标 JDK 21、HTTP 启动、修改后测试、HotSwap、强制 restart、
MCP 重开。构造旧版本且目标目录指向 Worker 的缓存后，重新 Probe、工作区复用及后续
零编译均通过。另有 7 个真实调试求值用例通过。没有把处理器 javac 反例当作已经修复。
最终 wheel 独立安装后，JRE Worker 的上述 4 组 MCP 场景再次通过，确认不是只在源码目录生效。

## 6. RSS：18 次顺序交叉试验

兼容矩阵完成后单独执行。每个数据集分别启动 JDK/JRE 新 Worker，各 3 次，交替先后顺序；
同一 Worker JAR、同一冻结 Build World、同一源代码、`-Xms64m -Xmx2048m`。
测量时关闭自动编译后 GC，在明确检查点发送相同的 GC 请求。20ms 采样 Worker PID 的 RSS，
同时读取 Worker 自己的 METRICS；不把 Maven/Gradle、Test Runner、应用 JVM 算进 Worker。

以下均为 **3 次中位数，MiB**。RSS 是进程驻留集，不是 Java heap，也不是 PSS/USS 或
Windows 任务管理器的专用工作集。

| 数据集 | FULL 后 JDK / JRE | FULL 后 GC 等 10s：JDK / JRE | 增量后 JDK / JRE | 增量后 GC 等 2s：JDK / JRE |
|---|---:|---:|---:|---:|
| Petclinic，50 源码 | 296.9 / 275.6 | 295.2 / 287.1 | 295.4 / 287.8 | 301.4 / 295.3 |
| MyBatis，1,316 源码 | 358.5 / 362.2 | 319.5 / 320.4 | 319.8 / 322.9 | 321.1 / 318.5 |
| 4,000 个简单 Java 类 | 372.8 / 367.7 | 248.5 / 236.5 | 253.8 / 239.9 | 260.3 / 248.5 |

补充数据：

- FULL 编译期采样峰值中位数：Petclinic 296.4/273.2、MyBatis 358.5/362.5、
  4,000 类 372.9/367.8。采样峰值与返回后的即时快照不是同一个采样点。
- MyBatis FULL 后 heap used 中位数为 115.0/134.6 MiB，GC 后为 31.6/31.4 MiB；
  GC 后 committed heap 为 120/114 MiB，而 RSS 仍在 320 MiB 左右。不能把 RSS 全算作存活对象。
- GC 后 RSS 的波动区间：Petclinic JDK 271.8～311.2、JRE 275.3～289.1；
  MyBatis JDK 311.5～326.1、JRE 314.1～329.2。不能把几 MiB 的差异宣称为稳定收益。
- 每个数据集的 6 次 FULL class SHA 树完全一致；18 次 GC 后的编辑均实际为
  INCREMENTAL 并编译成功。编辑只加在临时源码镜像，不改真实项目。
- FULL 时间中位数分别约 0.57/0.58s、2.30/2.21s、1.64/1.68s；这里只计已准备好
  Build World 后的 Worker 编译，不包含依赖下载、Probe、应用启动或测试。
  三次样本不支持宣称 JRE 带来编译提速。
- 4,000 类是规模压力夹具，不等同于含大量框架、复杂泛型和生成器的 4,000 源码公司项目。

**判断：安装收益显著；RSS 收益小且依赖工作负载。仍应独立研究堆保留、GC 和常驻生命周期，
不能指望把 JDK 换 JRE 就解决 1.5 GiB Worker 占用。**

## 7. 缓存、诊断与交付边界

- 在同一 Petclinic 缓存上从 JDK 切到 JRE，首次重新编译 50 个源码，之后零编译复用。
  当前工作区身份包含 Worker home；这是一回性的运行时切换重建，不是 JRE 丢失增量状态。
- JRE 不带 jcmd，但 Worker 的 METRICS/GC 协议正常；外部同版本 JDK 的 jcmd 可以
  读取 JRE Worker 线程栈，已实测 return code 0。
- 现有 [RSS 诊断脚本](../scripts/diagnose_jdt_worker_memory.py) 已支持
  `--diagnostic-java-home`，不再要求被测 Worker 自带 jcmd。没有该工具时仍完成 RSS/GC/
  增量检查，并明确标记线程栈未采集，不把空列表冒充“没有后台线程”。
- 后续默认交付已切换为 JRE，发行清单、解压目录、缓存命名空间及离线包记录已同步。
  国内镜像当前的 JDK 路径不能直接当 JRE 路径使用；镜像二进制部署仍需独立确认。
- 这里只实际运行了 macOS ARM64。Docker daemon 未启动，没有宣称 Linux 或 Windows
  实测通过；长期常驻/泄漏也不在这次短时 A/B 测量的结论里。

## 8. 复现与证据

入口不需要新增产品开关，使用已有覆盖项：

```sh
export JOLINK_WORKER_JAVA_HOME=/absolute/path/to/temurin-jre/Contents/Home
# 应用/构建 JDK 另行配置，不能也指向这个 JRE。
export JOLINK_TEST_JAVA21_HOME=/absolute/path/to/full-jdk-21/Contents/Home
```

既有测试入口：`test_jdt_*`、`test_debugger_evaluate*`、`test_compile_restart.py`、
`test_launch_workspace_reuse.py`、`test_fast_test_scopes.py`、`test_fast_test_processor_scopes.py`、
`test_lombok_configuration.py`、`test_generated_lombok_configuration.py`、`test_processor_*`、
`test_maven_modules.py`、`test_gradle_modules.py`、`test_jpms_*`，以及环境/JDK 选择用例。

本机证据目录：`~/IdeaProjects/jolink-jre-2026-12-08/`。保留官方资产元数据与校验、
运行命令、全部原始失败、JUnit XML、MCP 请求返回、Worker executable 采样、18 份 RSS
原始报告、汇总 JSON、隔离工程及测量脚本。未将大体积原始数据或原项目源码放入仓库。

## 9. 默认 JRE 交付与下一轮验证（2026-12-09 至 12-10）

默认下载同版本官方 JRE，不重新打包或自行裁剪。六个平台的 SHA、image_type、归档
根目录由固定清单描述；安装到 `~/.cache/jolink-runtime/runtimes/temurin-jre-21.0.12.1+1/<平台>/`。
旧 JDK 目录不自动删除、不覆盖，也不拿它冒充新的 JRE 缓存。已有企业运行时覆盖仍有效。
因此新安装用户减少下载/磁盘体积，已有用户升级时旧 JDK 可能暂时并存。

普通请求不增加检查。首次安装校验官方包，之后直接复用。对应源码仍是同版本完整
OpenJDK 源码和 Temurin 构建脚本，不在普通启动/测试时下载；离线资源包继续附对应源码包。
离线打包时须取消 `JOLINK_WORKER_JAVA_HOME`，避免把覆盖配置指向的旧 JDK 打成默认 JRE 包。

给 Dot 的下一轮要点：

1. 使用包含默认 JRE 改动的源码提交，重启 MCP；确认没有 `JOLINK_WORKER_JAVA_HOME`
   覆盖，否则测到的仍是指定的旧运行时。项目 `java_home/build_java_home` 不改。
2. 不必删除整个缓存。新 JRE 缺失时应准备 `OpenJDK21U-jre_...`，阶段为
   `download_java_runtime/install_java_runtime`；Eclipse 已有依赖应复用。
3. Windows x64 完成后应位于
   `%USERPROFILE%\.cache\jolink-runtime\runtimes\temurin-jre-21.0.12.1+1\Windows-x86_64\jdk-21.0.12.1+1-jre`。
   检查实际 Worker 的 java.exe 路径，不只看版本号。
4. 用真实项目跑 Fast Test、启动、源码修改后的 restart/HotSwap，以及强制 restart。
   首次切换 Worker 路径允许工作区重建一次；无改动复跑与重开 MCP 后应恢复复用，且不重复下载。
5. 若失败，保留请求/返回及 mcp.log，区分下载问题、编译诊断、测试失败和应用就绪。
   不把已有 JDK 回退的结果算作 JRE 通过，也不要为了变绿改项目依赖。

本机已验证 Mac JRE 默认冷安装、进度期间请求继续执行、测试/HTTP启动、缓存重开和
旧JDK共存；Windows x64 官方ZIP已完整核对SHA、解压根和java.exe，无javac.exe。
Windows进程执行与公司项目实测仍留给下一轮。自建镜像JRE路径目前404，源回退可用，
但未声明镜像已经同步；本轮没有修改服务器文件。

交付切换后的验证（与上文前期 A/B 矩阵分开统计）：

- 普通单元/契约回归 **1,623 passed**；运行时安装、下载源顺序与许可定向 **54 passed**
  已包含在这个数目内。另修正了一处模拟时钟浮点精度导致的测试不稳定，未修改产品超时逻辑。
- 真实 MCP 下载/准备回归 **6 passed**：含私有 JRE 冷安装与显式覆盖，分别执行测试、
  HTTP 启动、准备中请求、取消/关闭、重开无下载，旧 JDK 目录保留。
- 不设置 Worker 覆盖路径的产品/Worker 回归 **21 passed**：Spring 测试、应用编译更新和
  restart、Maven/Gradle 多模块、Groovy/Kotlin 构建脚本、显式 Lombok/APT、Java 8/11
  单模块/多模块工作区无改动重开，以及 GC 开/关。采样到的 Worker executable 全部指向
  `runtimes/temurin-jre-...`，没有用旧 JDK 冒充默认 JRE。
- wheel/sdist 构建成功；独立环境安装 wheel 后，真实 MCP 完成启动、HotSwap、restart、
  修改前后 Fast Test、状态/调试与清理 smoke；依赖检查通过。
- 实际生成离线运行包与对应源码包，核对新 JRE 路径、许可证、完整 OpenJDK/Temurin
  源码及 Worker 修改源码；运行包只有 `java`，没有混入旧 JDK 或 `javac`。

本次交付证据在本机 `~/IdeaProjects/jolink-jre-delivery-2026-12-09/`，保留原始日志、
JUnit XML、进程路径采样、构建产物、六平台官方元数据及 Mac/Windows 原始 JRE 包。
