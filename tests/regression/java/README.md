# joLink Java 发版回归集

仅在发版或重大改动时手动执行。普通 pytest 只检查执行器自身，不会跑这些开源项目。
日常 CI 和发布工作流也不会自动触发。所有实际运行（包括选跑和续跑）都必须完整指定
`--run-release`，不接受缩写。省略执行模式只会显示用法并退出；用 `--list` 可预览清单。

在 joLink 仓库根目录执行。只测 **真实 stdio MCP Fast Test + 同一选测的原生 Maven/Gradle 对照**。
不用安装独立版 MCP，不修改开发者的项目。不是全仓单测、应用启动或调试覆盖率。

```sh
uv run --locked python -m scripts.java_regression --run-release
```

指定 `--run-release` 且不加筛选条件时，串行运行本目录所有 JSON 清单中的可执行项。
目前登记 **134 个不同仓库**（Maven 83、Gradle 51），其中 133 项可执行，1 项仅保留记录。

[JRE 60](jre-60.json) 对应 2026-12-10 的 60 项报告，保留原选测全名；
[JRE/JDT 40](jre-40.json) 对应 2026-12-11 的 40 项报告。后者正文缺少逐项选测及编辑位置，
按固定提交、模块和可执行测试补选，不能当成历史测试逐项重放。Javalin 在 Java 主源码上修改，
使用同模块启用的 Kotlin 测试。两批统一重新固定编辑点：96 项主源码，4 项测试源码。
不截停原生后端，也不将其当作 JDT 编译通过。

[新增 25 项](jre-25.json) 对应 2026-12-15 的原生主编译通过样本，沿用 CSV 的提交、
构建 JDK、模块和选测。15 项沿用编辑文件，另补 9 项；方法行号统一按固定提交重新选取。
`reference_only` 仅保留来源和排除理由，不检出、不运行、不计入通过率。
其中 Eventuate 和 Spring AI 的选测依赖外部服务，涉及写入索引或拉取模型；
仅在隔离环境执行，不能连接正在使用的服务。见[分阶段复测记录](../../../docs/java-compatibility-followup-2026-12.md)。

[盲测 9 项](blind-9.json) 固定了[三轮盲测及补测](../../../docs/java-build-compatibility-strategy.zh-CN.md#三轮盲测)
的提交、模块、构建 JDK 和原选测。批跑改动的是仓库已有的主源码方法，不依赖当时的临时 HTTP 入口。
9 项均执行，原先的两个失败样本照常计入报告和退出码。复跑时注意：

- Failsafe：原先在 TestNG 监听器处失败。[修复后](../../../docs/java-compatibility-followup-2026-12.md#已修maven-与-gradle-的-testng-显式监听器)
  原生与 joLink 均为 2/2，单项批跑已验证冷跑、无改动复用和一次编辑。因 ECJ 泛型差异仍选 Maven 编译。
- XXL-JOB：POM 默认跳过测试，清单显式开启。盲测时原生与 joLink 均缺少 JUnit 的
  `TempDirDeletionStrategy`，不能将跳过测试的构建成功计为通过。
- Togglz：上游要求至少运行一项测试，原生额外选取 core 的 `NamedFeatureTest`。
  双方只比较 testing 模块 `TestFeatureManagerTest` 的结果，原生总耗时包含额外选测。

## 环境

- 在无生产凭据的隔离开发机或一次性 CI 节点执行。上游构建脚本、插件、Wrapper 及测试会运行代码；
  临时目录不是安全沙箱。不要自动在外部 PR 上带密钥运行，不直接公开原始日志。
- 安装 Git、uv、Maven；有 Gradle Wrapper 的项目优先使用它，否则需要本机 Gradle。
  JDK 按清单逐项选，不改上游项目的编译级别。可通过 `JAVA8_HOME`、`JAVA11_HOME`、
  `JAVA15_HOME`、`JAVA17_HOME`、`JAVA21_HOME`、`JAVA23_HOME`、`JAVA24_HOME`、
  `JAVA25_HOME` 指定；未设则尝试 JAVA_HOME、PATH 和常见目录。缺少 JDK 会记为阻塞。
  完整发版对照应保持 JDK 补丁版本、Maven/Gradle 版本、系统、网络及 CPU 限额一致。
- GitHub、项目依赖、构建插件和 joLink Worker 需要可访问或已缓存。数据库、服务、私有仓库
  等前置条件仍由项目决定。SSH、镜像、代理及私有配置不写进清单。
- 冷指独立工作区、空项目产物和新的 MCP 编译缓存，不清全局依赖缓存。原生先跑，首次下载
  可能让后跑的一方受益。正式比较前先预热两边依赖，保持相同缓存策略。Gradle 关闭构建缓存和常驻 daemon。
  `--offline` 传递构建工具离线选项，不是网络隔离；Wrapper、Worker 和测试自身仍可能联网。

## 常用命令

```sh
# 只看清单，不下载或构建
uv run --locked python -m scripts.java_regression --list

# 指定输出目录，完整执行（每项冷跑，MCP 再无改动复跑一次，然后各编辑三次）
uv run --locked python -m scripts.java_regression --run-release --out ~/jolink-regressions/release-1

# 中断续跑；加 --retry-failed 可一起重跑失败和环境阻塞项
uv run --locked python -m scripts.java_regression --run-release --out ~/jolink-regressions/release-1 --resume --retry-failed

# 分批、按项目抽测。多个 --suite 或 --project 可以重复传
uv run --locked python -m scripts.java_regression --run-release --suite jre-60 --rounds 1
uv run --locked python -m scripts.java_regression --run-release --suite jre-25 --rounds 1
uv run --locked python -m scripts.java_regression --run-release --suite blind-9 --rounds 1
uv run --locked python -m scripts.java_regression --run-release --project spring-guides/gs-rest-service --project jkazama/sample-boot-jpa

# 从本机镜像 OWNER/REPO 取 Git 对象（普通克隆或裸仓库均可），不会读取工作树修改
uv run --locked python -m scripts.java_regression --run-release --sources ~/java-mirrors --offline --project zalando/problem
```

## 怎么读结果

默认输出到 `~/jolink-regressions/<UTC 时间>/`。每项独立落盘，出错继续；全部通过返回 0，
有失败或阻塞返回 1。单次命令或 MCP 调用默认限时 900 秒，可用 `--timeout` 调整。
续跑沿用原命令、清单、轮次和 joLink 提交；每次发版用新的输出目录。

- `run.json`：joLink HEAD、工作树是否有改动、平台和完整的选中清单。
- `index.md` / `summary.csv`：进度、结果、编译后端、时间、RSS 和提速倍数。
  旧尝试移到 `previous/`，不重复计数。
- `<suite>/<owner>/<repo>/result.json`：每轮细节、JDK、选测数量、构建类型、字节码验证和错误。
  同目录保留 MCP 和原生构建日志。按项目复核异常，缺失的指标不是零。

MCP 使用当前检出的产品源码，单个项目的多轮选测保持同一会话。原生对照用独立干净副本，
按项目 Wrapper 或系统工具执行 `mvn test -Dtest=...` 或 Gradle 对应模块的
`test --tests ...`，不对每次编辑执行 clean。每一轮在同一方法体插入或替换不触发的
Boolean 系统属性检查，两边标记相同、每轮不同。检查预期类或其内部类的 .class 是否包含新标记。
临时副本在退出时清理。没有字节码证据不能算成功；该证据只证明编译输出更新，
不表示这个方法一定被选测调用。

- 时间单位毫秒。冷总时间和编辑总时间从命令启动或 MCP 调用到拿到结果，
  不含 Git、MCP 服务本身启动、编辑和本地证据扫描。冷准备 `bootstrap_ms`、编译
  `compile_ms`、Runner 可能嵌套，不能相加。编辑取中位数。
  倍数 = 同阶段原生总耗时 / joLink 总耗时。项目通过才给倍数；不对失败样本求提速。
- 每约 20 ms 采样进程 RSS。JDT 峰值只来自日志中 build ID、Worker PID 和构建时间窗
  对应的成功编译样本，极短构建可能没有采样。明细保留失败的 JDT 尝试和实际后端。
  CSV 的 `build_tool_mib` 指构建 JVM（可含依赖解析、插件、Gradle Worker），不是纯 javac 堆；
  `tree_mib` 是整轮进程树的 RSS 算术和峰值，包含测试 JVM，可能重复计算共享页。
  外部常驻进程不一定在进程树内。这些指标不能相互替换。
- 原生必须退出成功且有本轮新写的目标测试 XML。MCP 要求实际选测通过，暖跑复用、
  编辑后无意外 FULL、双方计数一致且标记可见。原生编译后端的通过不等于 JDT 通过。
  失败时先看 `result.json` 的 `problems`、`errors`，再看对应轮次日志。

## 怎么加项目或回归集

向已有清单追加一项，或在同目录增加一个 JSON 数组文件（文件名去掉 .json 即 suite）。
同一个 suite 内 repo 唯一。历史套件尽量保持冻结；新提交或新场景另建 suite。

```json
[
  {
    "repo": "spring-guides/gs-rest-service",
    "commit": "331517b6d0d187f470523a4386d3ad915cdd5408",
    "build": "maven",
    "jdk": 17,
    "root": "complete",
    "test": "com.example.restservice.GreetingControllerTests",
    "edit": "complete/src/main/java/com/example/restservice/GreetingController.java:16"
  }
]
```

`commit` 必须是完整 SHA，`jdk` 是构建 JDK 主版本。`root` 是构建入口相对仓库的目录，
`module` 是相对 root 的测试模块，均默认 `.`。测试填完整类名，`edit` 相对仓库，
行号从 1 开始，选择以左花括号结束的普通方法声明，避免构造方法、抽象方法、生成文件或禁用测试。
特殊配置参考现有记录：`task` 指定 Gradle Test 任务，`native_task` 覆盖原生命令的任务路径，
`phase` 选择 Maven 阶段，`flags` 为双方均需使用的构建参数。Maven 上游禁止零测试时，
可用 `native_extra_tests` 指定上游测试全名列表，仅用于原生对照的 `-Dtest`，不改变 MCP 选测。
先用 `--project` 验证一轮，检查原生 XML、真实编译类型和 class 标记，再加入发版范围。
