"""Compute comparable pairs only from completed, evidenced rounds."""
import csv
import json
import statistics


def classify(result, count):
    native, fast = result["native"], result["jolink"]
    problems = []
    for lane in ("native", "jolink"):
        rows = result[lane]
        for key, row in rows.items():
            if not row["passed"]:
                problems.append(f"{lane}/{key}: " + (row.get("error_code") or "failed or no passing test"))
            elif row.get("marker_verified") is False:
                problems.append(f"{lane}/{key}: missing bytecode marker")
        if lane in result.get("errors", {}):
            problems.append(lane + "/error")
    for key in sorted(native.keys() & fast.keys()):
        if any(native[key].get(field) != fast[key].get(field) for field in ("tests", "passed_count", "skipped_count")):
            problems.append(key + ": test counts differ")
    if fast.get("warm", {}).get("compiled_source_count") != 0 or fast.get("warm", {}).get("bootstrap_ms"):
        problems.append("warm: reuse not confirmed")
    if any(phase.get("compiled_source_count") == 0 for label, phase in fast.items() if label.startswith("edit-")):
        problems.append("edited round reported zero compiles")
    if any(row.get("actual") == "FULL" for key, phase in fast.items() if key.startswith("edit-")
           for row in phase.get("builds", ())):
        problems.append("incremental request rebuilt all sources")
    if not all(f"edit-{i}" in native and f"edit-{i}" in fast for i in range(1, count+1)):
        problems.append("incomplete")
    return problems


def median(rows, key):
    values = [r[key] for r in rows if r.get(key) is not None]
    return round(statistics.median(values), 2) if values else None


def mib(rows, field):
    peak = max((r[field] for r in rows if r.get(field) is not None), default=None)
    return round(peak / 1048576, 1) if peak else None


def summarize(result):
    project = result["case"]
    row = dict(suite=project["suite"], repo=project["repo"], commit=project["commit"],
               build=project["build"], jdk=project["jdk"], test=project["test"], edit=project["edit"],
               edit_scope="test" if "/test/" in project["edit"].split(":")[0].split("java/")[0] else "main",
               status=result["status"], reason="; ".join(result["problems"]))
    cold = result["jolink"].get("cold", {})
    row.update(backend=cold.get("compile_backend"), prepare_ms=cold.get("bootstrap_ms"),
               cold_compile_ms=cold.get("compile_ms"), warm_ms=result["jolink"].get("warm", {}).get("wall_ms"))
    for name in ("native", "jolink"):
        rows = result[name]
        first = rows.get("cold", {})
        edits = [v for k, v in rows.items() if k.startswith("edit-")]
        row[name+"_cold_ms"] = first.get("wall_ms")
        row[name+"_tests"] = first.get("tests")
        row[name+"_passed"] = first.get("passed_count")
        row[name+"_edit_ms"] = median(edits, "wall_ms")
        row[name+"_cold_tree_mib"] = mib([first], "tree_peak_rss_bytes")
        row[name+"_edit_tree_mib"] = mib(edits, "tree_peak_rss_bytes")
        row[name+"_cold_build_tool_mib"] = mib([first], "build_tool_peak_rss_bytes")
        row[name+"_edit_build_tool_mib"] = mib(edits, "build_tool_peak_rss_bytes")
        row[name+"_cold_compile_mib"] = mib([first], "compile_peak_rss_bytes")
        row[name+"_edit_compile_mib"] = mib(edits, "compile_peak_rss_bytes")
        row[name+"_edit_compile_measured"] = sum(r.get("compile_peak_rss_bytes") is not None for r in edits)
        row[name+"_compile_scope"] = ", ".join(sorted({
            r["compile_scope"] for r in [first, *edits] if r.get("compile_scope")
        })) or None
        if name == "jolink":
            row["edit_bootstraps"] = sum(bool(edit.get("bootstrap_ms")) for edit in edits)
            row["edit_sources"] = median(edits, "compiled_source_count")
            row["edit_compile_ms"] = median(edits, "compile_ms")
            row["edit_runner_ms"] = median(edits, "runner_ms")
            row["cold_jdt_mib"] = mib([first], "jdt_peak_rss_bytes")
            row["edit_jdt_mib"] = mib(edits, "jdt_peak_rss_bytes")
    for phase in ("cold", "edit"):
        slow, fast = (row[f"{name}_{phase}_ms"] for name in ("native", "jolink"))
        row[phase+"_speedup"] = round(slow / fast, 2) if slow and fast and result["status"] == "pass" else None
    return row


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def report(directory):
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*/*/*/result.json"))]
    rows = [summarize(r) for r in results]
    if not rows:
        return
    with (directory / "summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    passed = sum(r["status"] == "pass" for r in rows)
    config = json.loads((directory / "run.json").read_text(encoding="utf-8"))["config"]
    total, rounds = len(config["cases"]), config["rounds"]
    lines = [
        "# joLink Java 回归",
        "",
        f"已记录 {len(rows)}/{total} 项，通过 {passed} 项。时间 ms；内存为采样峰值 MiB。— 表示缺少证据或不适用。",
        "冷准备包含在冷总耗时内，不能相加。增量取多轮中位数，倍数为原生 / joLink 的端到端耗时比。",
        "[编译阶段内存对照](#编译阶段内存对照) 见下表。整轮进程树、构建 JVM、单轮结果和诊断见 [CSV](summary.csv) 及各项目链接。",
        "",
        "| 项目 | 状态 | 后端 | 冷准备 | 冷总 / 原生 | 增量编译 | 增量总 / 原生 | 倍数 | JDT 冷 / 增量 MiB |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        values = {k: v if v is not None else "—" for k, v in row.items()}
        lines.append(("| [{repo}]({suite}/{repo}/result.json) | {status} | {backend} | {prepare_ms} | "
                      "{jolink_cold_ms} / {native_cold_ms} | {edit_compile_ms} | {jolink_edit_ms} / "
                      "{native_edit_ms} | {edit_speedup} | {cold_jdt_mib} / {edit_jdt_mib} |").format(**values))
    lines += [
        "", "## 编译阶段内存对照", "",
        "单位 MiB，取编译期间同一采样点的进程树 RSS 之和的最大值，含 MCP 自身，非 Java 堆。"
        "编辑取多轮峰值中的最大值；括号内为采到的轮数 / 计划轮数。",
        "原生按 Maven 编译目标或 Gradle 编译任务计。joLink 按 JDT 构建窗口计，"
        "原生后端按专用编译进程存活期计（含进程启动和配置）。缺失不以整轮峰值替代。",
        "",
        "| 项目 | joLink 后端 | 原生冷编 | joLink 冷编 | 原生编辑 | joLink 编辑 |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for row in rows:
        values = {k: v if v is not None else "—" for k, v in row.items()}
        lines.append(("| {repo} | {backend} | {native_cold_compile_mib} | {jolink_cold_compile_mib} | "
                      "{native_edit_compile_mib} ({native_edit_compile_measured}/{rounds}) | "
                      "{jolink_edit_compile_mib} ({jolink_edit_compile_measured}/{rounds}) |").format(**values, rounds=rounds))
    (directory / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
