"""Check the common install flow and each independent client guide."""

import json
import re
import shlex
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from jsonschema import Draft202012Validator

from jolink_runtime.server.tool_schema import get_mcp_tools

ROOT = Path(__file__).resolve().parents[2]
INSTALL = (ROOT / "INSTALL.md", ROOT / "INSTALL.zh-CN.md")
CLIENT_DIR = ROOT / "docs/install"
CLIENTS = sorted(CLIENT_DIR.glob("*.md"))
HOOK = ROOT / "src/jolink_runtime/discovery_hook.py"
HOOK_NAME = "jolink-discovery.py"


def blocks(path, language):
    return re.findall(
        r"^```" + language + r"\n(.*?)^```",
        path.read_text(encoding="utf-8"),
        re.MULTILINE | re.DOTALL,
    )


def client_guide(path, slug):
    suffix = ".zh-CN.md" if path.name.endswith(".zh-CN.md") else ".md"
    return CLIENT_DIR / (slug + suffix)


def client_pages(path):
    return [ROOT / link for link in re.findall(
        r"\]\((docs/install/[^)]+\.md)\)", path.read_text(encoding="utf-8")
    )]


def snippet(path, marker):
    if marker == "merge-codex":
        path = client_guide(path, "codex")
    return next(
        value
        for value in blocks(path, "python")
        if value.startswith("# jolink: " + marker + "\n")
    )


def expected_environment(path):
    return {
        "JOLINK_DOWNLOAD_MIRROR": "cn"
        if path.name.endswith("zh-CN.md")
        else "official",
        "JOLINK_JDT_GC_AFTER_BUILD": "1",
    }


def test_install_translations_use_identical_commands():
    english, chinese = INSTALL
    en, cn = client_pages(english), client_pages(chinese)
    assert en and set(en + cn) == set(CLIENTS)
    assert len(en + cn) == len(CLIENTS)
    assert [client_guide(chinese, file.stem) for file in en] == cn
    for a, b in [(english, chinese), *zip(en, cn, strict=True)]:
        for language in ("sh", "powershell", "text", "console", "python"):
            actual = [re.sub(r"\bcn\b", "official", code) for code in blocks(b, language)]
            assert blocks(a, language) == actual, (a, b, language)


@pytest.mark.parametrize("path", INSTALL, ids=lambda p: p.name)
def test_native_registration_commands_include_environment_and_user_scope(path):
    from jolink_runtime.discovery_hook import CLIENTS as hook_clients

    commands = []
    hooks = set()
    assert next(v for v in blocks(path, "text") if v.startswith("uvx ")).strip() == "uvx jolink-runtime@latest"
    for file in client_pages(path):
        text = file.read_text(encoding="utf-8")
        assert "../../" + path.name in text
        assert "## MCP" in text and "## Hook" in text
        assert "jolink-runtime" in text and "https://" in text
        assert "merge-mcp\n" not in text and "find-config\n" not in text
        sibling_links = re.findall(r"\]\(([\w.-]+\.md)\)", text)
        assert len(sibling_links) == 1
        assert sibling_links[0].removesuffix(".md").removesuffix(".zh-CN") == file.stem.removesuffix(".zh-CN")
        hook = text.split("## Hook", 1)[1].split("\n## ", 1)[0]
        registrations = re.findall(r"^uvx --from jolink-runtime@latest jolink-discovery install (\S+)$", hook, re.M)
        if registrations:
            assert len(registrations) == 1
            hooks.update(registrations)
        else:
            assert "Skip" in hook or "跳过" in hook
        for block in blocks(file, "console"):
            commands.extend(line for line in block.splitlines() if " mcp add " in line)
    assert hooks == set(hook_clients)
    assert commands
    for command in commands:
        args = shlex.split(command)
        assert args[-2:] == ["uvx", "jolink-runtime@latest"]
        env = [a.removeprefix("--env=") for a in args if a.startswith("--env=")]
        env.extend(args[i + 1] for i, a in enumerate(args) if a == "--env")
        assert dict(pair.split("=", 1) for pair in env) == expected_environment(path)
        if args[0] in ("claude", "codebuddy", "gemini"):
            assert args[args.index("--scope") + 1] == "user"
        if args[0] in ("gemini", "copilot"):
            assert int(args[args.index("--timeout") + 1]) > 45_000
        if args[0] == "gemini":
            assert args[-3] == "jolink-runtime"
        else:
            assert args[-3] == "--"


def test_translated_readme_examples_validate_against_current_mcp_schemas():
    schemas = {tool.name: tool.inputSchema for tool in get_mcp_tools()}
    for value in blocks(ROOT / "README.zh-CN.md", "json"):
        arguments = json.loads(value)
        tool = "java_run_tests" if "tests" in arguments else "java_start_app"
        Draft202012Validator(schemas[tool]).validate(arguments)


@pytest.mark.parametrize(
    "path",
    [
        ROOT / "README.md",
        ROOT / "README.zh-CN.md",
        *INSTALL,
        *CLIENTS,
        ROOT / "THIRD_PARTY_NOTICES.md",
        ROOT / "licenses/README.md",
    ],
    ids=lambda p: p.name,
)
def test_distribution_relative_links_resolve(path):
    for destination in re.findall(r"\]\(([^)\s]+)\)", path.read_text(encoding="utf-8")):
        parsed = urlsplit(destination)
        if parsed.scheme or not parsed.path:
            continue
        target = (path.parent / unquote(parsed.path)).resolve()
        assert target.exists(), (path, destination)


def test_language_entrypoints_link_to_matching_installation_guide():
    for suffix in ("", ".zh-CN"):
        path = ROOT / f"README{suffix}.md"
        readme = path.read_text(encoding="utf-8")
        url = f"https://github.com/L1ch404/jolink-runtime/blob/main/INSTALL{suffix}.md"
        # Copying the code block must include the actual installation URL and
        # all install targets, without requiring text outside the block.
        prompts = [block for block in blocks(path, "text") if url in block]
        assert len(prompts) == 1
        assert url in prompts[0].splitlines()
        assert "MCP" in prompts[0] and "Skill" not in readme
        assert "Java" in prompts[0]
        assert "hook" in prompts[0].lower()
        assert not re.search(r"\]\(INSTALL(?:\.zh-CN)?\.md\)", readme)


@pytest.mark.parametrize(
    "suffix,stop,reload,no_reinstall",
    [
        ("", "stop", "reload", "without reinstalling"),
        (".zh-CN", "停止", "重新加载", "不要重新安装"),
    ],
)
def test_installation_handoff_is_part_of_the_copied_prompts(
    suffix, stop, reload, no_reinstall
):
    readme = ROOT / f"README{suffix}.md"
    url = f"https://github.com/L1ch404/jolink-runtime/blob/main/INSTALL{suffix}.md"
    prompts = blocks(readme, "text")
    install = next(prompt for prompt in prompts if url in prompt)
    # The installer must see the handoff even when it receives only the copied prompt.
    assert stop in install and reload in install
    verification = [prompt for prompt in prompts if no_reinstall in prompt]
    assert len(verification) == 1
    assert stop in verification[0]
    assert "joLink" in verification[0] and "MCP" in verification[0]
    assert "hook" in verification[0].lower()

    guide = (ROOT / f"INSTALL{suffix}.md").read_text(encoding="utf-8")
    handoff, client_verification = guide.split("## 5.", 1)[1].split("## 6.", 1)
    assert stop in handoff
    # A status call is a client-loaded verification step, not an installer obligation.
    assert "java_status(" not in handoff
    assert "java_status(" in client_verification


def test_install_guides_do_not_require_a_skill_or_edit_user_instructions():
    for path in (*INSTALL, *CLIENTS):
        guide = path.read_text(encoding="utf-8")
        assert "skill" not in guide.lower()
        assert "jolink-java-verification" not in guide
        for target in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "global_rules.md"):
            assert target not in guide
    for path in INSTALL:
        guide = path.read_text(encoding="utf-8")
        assert HOOK.relative_to(ROOT).as_posix() in guide
        assert "jolink-discovery install codex" not in guide
