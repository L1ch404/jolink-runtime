"""Measure the actual processes of one release case, outside the MCP server."""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

import psutil
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .cases import ROOT, apply_edit, has_marker


class Memory:
    """RSS sums include shared pages. Use the worker log for actual JDT build windows."""
    def __init__(self, pid):
        self.process = psutil.Process(pid)
        self.samples = []
        self.build_pids = set()
        self.seen = set()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.sample, daemon=True)

    def sample(self):
        while not self.done.is_set():
            try:
                processes = [self.process, *self.process.children(recursive=True)]
            except psutil.Error:
                break
            rss = {}
            for proc in processes:
                try:
                    rss[proc.pid] = proc.memory_info().rss
                    if proc.pid not in self.seen:
                        # Wrappers may exec java under the same PID. Classify the
                        # JVM, not the shell. Never persist process command lines.
                        name = proc.name().lower()
                        if name in {"java", "java.exe", "javac", "javac.exe"}:
                            cmd = " ".join(proc.cmdline())
                            if name.startswith("javac") or any(s in cmd for s in (
                                "classworlds.launcher.Launcher", "MavenWrapperMain", "GradleWrapperMain",
                                "org.gradle.launcher.", "GradleWorkerMain",
                            )) and "Gradle Test Executor" not in cmd:
                                self.build_pids.add(proc.pid)
                            self.seen.add(proc.pid)
                except psutil.Error:
                    continue
            self.samples.append((time.time(), rss))
            self.done.wait(0.02)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join()

    def metrics(self, log=""):
        peak = max((sum(r.values()) for _, r in self.samples), default=None)
        build_peak = max((sum(r[p] for p in self.build_pids if p in r) for _, r in self.samples), default=0)
        result = {"tree_peak_rss_bytes": peak or None, "build_tool_peak_rss_bytes": build_peak or None,
                  "samples": len(self.samples)}
        starts, builds = {}, []
        for line in log.splitlines():
            m = re.search(r"jdt\.build\.(started|finished) build_id=(\w+)", line)
            if not m:
                continue
            fields = dict(re.findall(r"\b(worker_pid|actual|compiled_sources|errors)=(\w+)", line))
            stamp = datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S,%f").timestamp()
            if m[1] == "started":
                starts[m[2]] = stamp, int(fields["worker_pid"])
            elif m[2] in starts:
                start, pid = starts.pop(m[2])
                window = [rss[pid] for t, rss in self.samples if start <= t <= stamp and pid in rss]
                builds.append(dict(fields, pid=pid, samples=len(window), peak_rss_bytes=max(window, default=None)))
        if builds:
            result["builds"] = builds
            result["jdt_peak_rss_bytes"] = max(
                (b["peak_rss_bytes"] for b in builds if b["samples"] and b["errors"] == "0"), default=None)
        return result


def terminate(pid):
    """Only the new runner's own descendants, never a shared build daemon by name."""
    try:
        parent = psutil.Process(pid)
        processes = [*reversed(parent.children(recursive=True)), parent]
    except psutil.Error:
        return
    for proc in processes:
        try:
            proc.terminate()
        except psutil.Error:
            pass
    for proc in psutil.wait_procs(processes, timeout=3)[1]:
        try:
            proc.kill()
        except psutil.Error:
            pass


def native_command(case, tree, offline):
    project = tree / case.root
    maven = case.build == "maven"
    wrapper = ("mvnw" if maven else "gradlew") + ((".cmd" if maven else ".bat") if os.name == "nt" else "")
    tool = next((p / wrapper for p in [project, *project.parents]
                 if p.is_relative_to(tree) and (p / wrapper).is_file()), None)
    command = [str(tool) if tool else ("mvn" if maven else "gradle")]
    if tool and os.name != "nt" and not os.access(tool, os.X_OK):
        command.insert(0, "sh")
    if offline:
        command.append("--offline")
    if maven:
        command += ["-B", "-ntp"]
        if case.module != ".":
            command += ["-pl", case.module, "-am", "-Dsurefire.failIfNoSpecifiedTests=false"]
        selectors = ",".join((*case.native_extra_tests, case.test))
        return [*command, *case.flags, "-Dtest=" + selectors, case.phase]
    task = case.native_task or case.task or (":" + case.module.replace("/", ":") + ":test" if case.module != "." else ":test")
    from jolink_runtime.launch.gradle_probe import gradle_arguments

    # Wrapper scripts do not interpret GRADLE_ARGS. Give both lanes the same repositories.
    user_args = gradle_arguments(project)
    return [*command, "--console=plain", "--no-build-cache", "--no-daemon", "--no-scan", *user_args.argv(),
            *case.flags, task, "--tests", case.test]


def xml_results(files, test):
    counts = dict(tests=0, passed_count=0, failed_count=0, skipped_count=0)
    reports = set(files)
    for file in reports:
        # TestNG can mirror Surefire's report in junitreports/ for the same run.
        if file.parent.name == "junitreports" and file.parent.parent / file.name in reports:
            continue
        root = ElementTree.parse(file).getroot()
        for row in root.iter("testcase"):
            name = row.get("classname") or root.get("name", "")
            if name.split("$")[0] != test:
                continue
            counts["tests"] += 1
            if row.find("skipped") is not None:
                counts["skipped_count"] += 1
            elif row.find("error") is not None or row.find("failure") is not None:
                counts["failed_count"] += 1
            else:
                counts["passed_count"] += 1
    return counts


def native(case, tree, env, log, options):
    project = tree / case.root
    module = project / case.module
    reports = module / ("target/surefire-reports" if case.build == "maven" else "build/test-results")
    def stamps():
        return {p: p.stat().st_mtime_ns for p in reports.rglob("TEST-*.xml")}
    before = stamps()
    cmd = native_command(case, tree, options.offline)
    with log.open("wb") as out:
        start = time.monotonic()
        process = subprocess.Popen(cmd, cwd=project, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            with Memory(process.pid) as memory:
                code = process.wait(options.timeout)
        finally:
            if process.poll() is None:
                terminate(process.pid)
                process.wait()
    elapsed = (time.monotonic() - start) * 1000
    counts = xml_results([p for p, t in stamps().items() if before.get(p) != t], case.test)
    return dict(counts, exit_code=code, command=cmd, wall_ms=round(elapsed, 2),
                passed=code == 0 and counts["passed_count"] > 0 and not counts["failed_count"],
                **memory.metrics())


FIELDS = ("status", "test_run_id", "passed", "passed_count", "tests", "failed_count", "skipped_count",
          "bootstrap_ms", "compile_ms", "runner_ms", "test_ms", "total_ms", "compiled_source_count",
          "compile_backend", "compile_backend_reasons", "error_code", "error", "error_type", "message", "source_changes_pending",
          "build_world_changes_pending", "test_task", "gradle_stage", "gradle_timing_ms",
          "gradle_reason", "gradle_task", "gradle_dependency", "gradle_plugin")


async def fast_test(session, case, tree, home, process, log, options):
    async def call(**args):
        result = await session.call_tool("java_fast_test", args)
        if not result.structuredContent:
            raise ValueError(f"MCP returned no structured Fast Test result: {str(result.content)[:300]}")
        return result.structuredContent

    offset = log.stat().st_size
    with Memory(process.pid) as memory:
        start = time.monotonic()
        try:
            async with asyncio.timeout(options.timeout):
                result = await call(project_path=str(tree / case.root), tests=[case.test],
                                    build_system=case.build, build_java_home=str(home), timeout=30,
                                    **({"test_task": case.task} if case.task else {}))
                if run_id := result.get("test_run_id"):
                    while True:
                        result = await call(action="result", test_run_id=run_id)
                        if result.get("status") not in ("starting", "bootstrapping", "compiling", "running"):
                            break
                        await asyncio.sleep(.3)
        except TimeoutError:
            result = {"status": "failed", "error_code": "REGRESSION_CALL_TIMEOUT"}
        elapsed = (time.monotonic() - start) * 1000
    with log.open("rb") as stream:
        stream.seek(offset)
        trace = stream.read().decode("utf-8", errors="replace")
    row = {k: result[k] for k in FIELDS if k in result}
    if row.get("error_code") == "REGRESSION_CALL_TIMEOUT":
        stages = re.findall(r"gradle\.phase operation=(\w+) stage=(\w+)", trace)
        if stages and stages[-1][1] != "finished":
            row["gradle_operation"], row["gradle_stage"] = stages[-1]
    row.update(wall_ms=round(elapsed, 2), **memory.metrics(trace))
    if row.get("builds") and not row.get("compile_backend"):
        row["compile_backend"] = "jdt"
    row["passed"] = bool(result.get("passed") and result.get("passed_count")
                         and not result.get("source_changes_pending") and not result.get("build_world_changes_pending"))
    return row


async def run_lane(case, tree, home, env, directory, lane, options, rounds):
    """One MCP session across cold, warm and all edits. Never share project outputs."""
    async def sequence(run, outputs):
        for label, number in [("cold", 0), ("warm", 0), *[(f"edit-{n}", n) for n in range(1, options.rounds+1)]]:
            if label == "warm" and lane == "native":
                continue
            marker = apply_edit(case, tree, number) if number else None
            row = await run(label)
            if marker:
                row["marker"] = marker
                row["marker_verified"] = has_marker(outputs, case, marker)
            rounds[label] = row
            print(f"  {lane} {label}: {row.get('error_code') or row.get('passed')} {row['wall_ms']}ms", flush=True)
            if not row["passed"] and not row.get("tests"):
                break

    if lane == "native":
        async def build(label):
            return native(case, tree, env, directory / f"native-{label}.log", options)
        await sequence(build, tree / case.root / case.module)
        return

    cache = tree.parent / "cache"
    env = dict(env, XDG_CACHE_HOME=str(cache), JOLINK_LOG_LEVEL="INFO", PYTHONPATH=str(ROOT / "src"))
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(cache)
    log = directory / "mcp.log"
    params = StdioServerParameters(command=sys.executable, args=["-m", "jolink_runtime.transport.stdio"],
                                    env=env, cwd=ROOT)
    parent = psutil.Process()
    previous = set(parent.children())
    with log.open("w", encoding="utf-8") as output:
        async with stdio_client(params, errlog=output) as (reader, writer):
            process, = set(parent.children()) - previous
            async with ClientSession(reader, writer) as session:
                async with asyncio.timeout(options.timeout):
                    await session.initialize()

                async def test(label):
                    return await fast_test(session, case, tree, home, process, log, options)
                await sequence(test, cache / "jolink-runtime" / "fast-test")
