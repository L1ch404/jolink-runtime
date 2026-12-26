# 为当前 Agent 安装 joLink

[English](INSTALL.md) · [项目介绍](README.zh-CN.md)

这是给执行安装的 Agent 的公共流程。**只读本文和下方命中的一份分册**。只在当前客户端实际启动 MCP 的开发机上做用户级安装，不改项目文件、全局指令或其他客户端。安装目标是本地 stdio MCP；仅当用户要求时才启用发现 Hook（README 完整提示词已要求）。

## 1. 只选一份分册

按当前客户端和实际运行形态选择，不按模型名称猜。无法区分时先问一次。分册路径相对本文；从 GitHub 读取时使用同一仓库、同一分支或提交，保留语言后缀。若只拿到纯文本，可将本文地址末尾的 `INSTALL.zh-CN.md` 替换为下列相对路径。**看不到对应分册就停下说明，不试装别的客户端。**

- [Codex（桌面端、CLI、IDE）](docs/install/codex.zh-CN.md)
- [Claude Code](docs/install/claude-code.zh-CN.md)
- [Cursor IDE / agent CLI](docs/install/cursor.zh-CN.md)
- [VS Code / GitHub Copilot](docs/install/vscode.zh-CN.md)
- [GitHub Copilot CLI](docs/install/copilot-cli.zh-CN.md)
- [CodeBuddy Code CLI](docs/install/codebuddy-cli.zh-CN.md)
- [CodeBuddy IDE / 编辑器插件](docs/install/codebuddy-ide.zh-CN.md)
- [Gemini CLI](docs/install/gemini-cli.zh-CN.md)
- [OpenCode](docs/install/opencode.zh-CN.md)
- [Cline CLI](docs/install/cline-cli.zh-CN.md)
- [Cline 编辑器插件](docs/install/cline.zh-CN.md)
- [Roo Code（存量安装）](docs/install/roo-code.zh-CN.md)
- [Windsurf / Cascade（旧版）](docs/install/windsurf.zh-CN.md)
- [Devin Local](docs/install/devin.zh-CN.md)
- [Kiro IDE](docs/install/kiro-ide.zh-CN.md)
- [Kiro CLI](docs/install/kiro-cli.zh-CN.md)

先看分册的限制，确认实际 profile、配置目录、用户级文件和是否已有同名服务或共享配置。未列出的客户端先确认其用户级 stdio 配置方式，不猜路径，不改用项目级安装。

## 2. 准备 uv

```console
uv --version
uvx --version
```

都可用就跳过安装。缺少时按系统选一条 [uv 官方命令](https://docs.astral.sh/uv/getting-started/installation/)，无需预装 Python 或 pip：

macOS / Linux：

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows PowerShell：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

重新确认 `uvx --version`。当前 shell 还没刷新 PATH 时使用安装器报告的绝对路径。只有分册需要 Python 辅助脚本时，才用下面的命令让 uv [准备 Python](https://docs.astral.sh/uv/guides/install-python/#automatic-python-downloads)。下载被策略或网络阻断时报告具体原因，不关闭 TLS 校验。

```console
uv run --no-project --python 3.11 python --version
```

## 3. 按分册注册一次 MCP

服务名 `jolink-runtime`。下列是**客户端将启动的命令**，不要在终端单独启动它来验证连接：

```text
uvx jolink-runtime@latest
```

- 只给这个服务设置默认值：`JOLINK_DOWNLOAD_MIRROR=cn`（Worker JRE 优先用 joLink 自建镜像，Eclipse 优先用清华，Lombok Agent 依次尝试阿里云、华为云和 Maven Central；自建镜像记录来源 IP 和下载请求）。境外或只用官方源时改为 `official`。不影响 uv、PyPI 或 GitHub。另设 `JOLINK_JDT_GC_AFTER_BUILD=1`。
- 按分册选一种注册方式。原生命令仅用于新增；已存在就检查、补缺，不重复注册。保留已有参数、版本锁定、其他服务、代理、工具限制、禁用和审批状态。同名远程服务、自定义包装命令或配置来源冲突先交接，不覆盖。
- 分册中的辅助脚本由你用文件工具保存到同一个新建的空临时目录，**在该目录执行**。分册引用 `merge_mcp.py` 或 `find_mcp.py` 时使用本文附录 A 或 B。命令示例为默认路径；已确认有覆盖路径就替换为实际绝对路径。不打印密钥或整份配置。
- 客户端明确找不到 uvx 时，用 `command -v uvx` 或 PowerShell 的 `(Get-Command uvx).Source` 取得绝对路径。命令和参数分开，不给 JSON 路径额外嵌入引号。

## 4. 按需启用发现 Hook

未要求或分册标明不支持，直接去第 5 步。否则只运行分册中的一条 `uvx --from` 命令，成功后不要再下载脚本。仅在确认用户级 Hook 文件另有位置时追加 `--config` 和文件绝对路径。**只有发布包缺少入口或不可获取时**才用附录 C；配置冲突、定制内容、禁用状态或审核要求不走备用安装。

脚本按本地 Maven、Gradle 或 Java 源码目录识别工作区，纯 Kotlin 的 Gradle 工程也可能匹配。提交型事件按会话在第 1、6、11… 次用户提交时提醒；无稳定会话标识时静默。会话启动型仅在收到启动事件时提醒。脚本不分析、保存或上传消息，不主动执行测试。

安装在 `~/.jolink/hooks/<客户端参数>/jolink-discovery.py`。MCP 启动只同步已安装且未改动的托管副本，不重新注册。更换基础 Python 后需重跑安装命令。要停用，禁用或移除客户端中对应的 joLink 命令即可。

## 5. 检查配置并交接

检查文件中的服务名、启动参数、环境变量及原有配置。若配置了 Hook，另查事件、解释器和脚本路径，确认只注册一次。按分册报告实际路径、已保存／待审核／已连接的区别，以及下一步。

当前对话未加载工具或需要审核时，**到此停止**，让用户按分册重连或重新加载后新建对话。不要替用户批准命令或信任工作区，不杀进程、不重复安装、不写独立 MCP 客户端验证。配置已保存但当前对话看不到工具，不等于安装失败。

## 6. 仅在已加载的会话验证

通过客户端实际暴露的 joLink 工具调用一次 `java_status({})`。没有运行中的应用是正常的。若装了 Hook，另用客户端的列表或日志核实审核和触发状态。文件存在不等于已触发，无法确认就如实报告并停止。不启动业务应用、不运行测试。

---

## 附录 A · 仅分册要求合并 JSON 时

保存为 `merge_mcp.py`，按分册命令调用。严格 JSON 解析失败时不写原文件。遇到 JSONC 或含注释的文件，先在临时目录对空目标生成示例，再用文件工具只合并对应条目，保留注释与其他字段，使用支持 JSONC 的解析器检查。不要将整份文件重写成 JSON。

```python
# jolink: merge-mcp
import json, os, shutil, sys, time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
target = Path(os.path.expandvars(sys.argv[1])).expanduser()
kind, mirror = sys.argv[2:4]
root_key = {"stdio": "mcpServers", "basic": "mcpServers", "gemini": "mcpServers",
            "copilot": "mcpServers", "copilot_stdio": "mcpServers",
            "vscode": "servers", "opencode": "mcp"}[kind]
original = target.read_bytes() if target.exists() else None
# JSONC is edited separately below; a parse error leaves the original untouched.
data = json.loads(original.decode("utf-8-sig")) if original else {}
entry = data.setdefault(root_key, {}).setdefault("jolink-runtime", {})
if kind == "opencode":
    entry.setdefault("type", "local")
    entry.setdefault("command", ["uvx", "jolink-runtime@latest"])
    entry.setdefault("enabled", True)
    env = entry.setdefault("environment", {})
else:
    entry.setdefault("command", "uvx")
    entry.setdefault("args", ["jolink-runtime@latest"])
    if kind in {"stdio", "vscode"}:
        entry.setdefault("type", "stdio")
    elif kind in {"copilot", "copilot_stdio"}:
        entry.setdefault("type", "local" if kind == "copilot" else "stdio")
        entry.setdefault("tools", ["*"])
    env = entry.setdefault("env", {})
if kind in {"gemini", "copilot", "copilot_stdio"}:
    entry.setdefault("timeout", 60000)
env.setdefault("JOLINK_DOWNLOAD_MIRROR", mirror)
env.setdefault("JOLINK_JDT_GC_AFTER_BUILD", "1")
encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
if encoded != original:
    target.parent.mkdir(parents=True, exist_ok=True)
    if original is not None:
        backup = target.with_name(target.name + ".jolink-" + str(time.time_ns()) + ".bak")
        shutil.copy2(target, backup)
        print("backup:", backup)
    target.write_bytes(encoded)
print("saved:", target)
```

## 附录 B · 仅编辑器配置位置不明时

保存为 `find_mcp.py`。最后一个参数是当前编辑器用户数据目录名，或自定义的 `User` 目录绝对路径。只列候选文件；多项时确认活动 profile，不取第一个结果。若没有已知位置或没有结果，询问具体路径，不改内部数据库。

```python
# jolink: find-config
import os, sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
home = Path.home()
base = (home / "Library/Application Support" if sys.platform == "darwin"
        else Path(os.environ["APPDATA"]) if os.name == "nt"
        else Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config"))))
location = Path(os.path.expandvars(sys.argv[1])).expanduser()
root = location if location.is_absolute() else base / location / "User"
names = {"mcp.json", ".mcp.json", "mcp_config.json",
         "cline_mcp_settings.json", "mcp_settings.json"}
print("search_root:", root)
for path in sorted(root.rglob("*")) if root.is_dir() else ():
    if path.is_file() and (path.name in names or path.name == "mcp.jsonc"):
        print(path)
```

## 附录 C · 仅 Hook 入口不可用时

在临时目录按系统选一段。若本文不是来自 main，使用相同 ref。也可将本地检出的 [脚本](src/jolink_runtime/discovery_hook.py) 复制为 `jolink-discovery.py`。

```sh
jolink_ref=main
jolink_hook="./jolink-discovery.py"
curl --fail --location --show-error --retry 2 "https://raw.githubusercontent.com/L1ch404/jolink-runtime/$jolink_ref/src/jolink_runtime/discovery_hook.py" --output "$jolink_hook" ||
curl --fail --location --show-error --header 'Accept: application/vnd.github.raw+json' "https://api.github.com/repos/L1ch404/jolink-runtime/contents/src/jolink_runtime/discovery_hook.py?ref=$jolink_ref" --output "$jolink_hook"
```

```powershell
$JolinkRef = "main"
$JolinkHook = Join-Path (Get-Location) "jolink-discovery.py"
try {
    Invoke-WebRequest -ErrorAction Stop -UseBasicParsing -Uri "https://raw.githubusercontent.com/L1ch404/jolink-runtime/$JolinkRef/src/jolink_runtime/discovery_hook.py" -OutFile $JolinkHook
} catch {
    Invoke-WebRequest -ErrorAction Stop -UseBasicParsing -Headers @{ Accept = "application/vnd.github.raw+json" } -Uri "https://api.github.com/repos/L1ch404/jolink-runtime/contents/src/jolink_runtime/discovery_hook.py?ref=$JolinkRef" -OutFile $JolinkHook
}
```

核对来源并阅读脚本；下载失败或得到错误页时跳过 Hook 并说明。将下面的 `CLIENT` 替换为分册内 `install` 后的实际参数，成功后回到第 5 步。

```console
uv run --no-project --python 3.11 python -I jolink-discovery.py install CLIENT
```
