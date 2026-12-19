#!/usr/bin/env python3
"""BGS CI dashboards: turns Gradle/JaCoCo/Checkstyle/Snyk/Sonar output into Markdown.

Used by the reusable workflows in Battlegrounds-Development/build-logic. Python 3 stdlib only.
Every subcommand is best-effort: a missing or broken report renders as "not run" / "n/a",
never as a failed step. Inputs come from environment variables (see each command).

  sonar-preflight  decide whether SonarCloud can run (token present + valid)       -> $GITHUB_OUTPUT state/reason
  build            Build & test job summary + compact dashboard JSON              -> $GITHUB_STEP_SUMMARY, $GITHUB_OUTPUT dashboard
  security         Dependency security job summary + compact dashboard JSON       -> same
  dashboard        combined run overview + the sticky PR comment body             -> $GITHUB_STEP_SUMMARY, $BGS_COMMENT_FILE
  release          release job summary + "Build report" section for the release   -> $GITHUB_STEP_SUMMARY, $BGS_RELEASE_NOTES_FILE

Run locally: GITHUB_STEP_SUMMARY=out.md python3 bgs_report.py build  (from the Gradle project dir).
"""
from __future__ import annotations

import base64
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

# --------------------------------------------------------------------------------------
# Limits. Job summaries are capped at 1 MiB per step, PR comments at 65,536 characters and
# job outputs at 1 MB per job; stay well below all three.
SUMMARY_LIMIT = 900_000
COMMENT_LIMIT = 60_000
DETAIL_LIMIT = 12_000  # per collapsible section carried into the PR comment
MAX_ROWS = 50

OK, FAIL, WARN, SKIP, NA = "✅", "❌", "⚠️", "⏭️", "➖"


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default) or default


def secrets() -> list[str]:
    return [v for v in (env("GITHUB_TOKEN"), env("GH_TOKEN"), env("SONAR_TOKEN"), env("SNYK_TOKEN")) if len(v) >= 8]


def redact(text: str) -> str:
    for s in secrets():
        text = text.replace(s, "***")
    return text


def cell(text) -> str:
    """Escape a value for a Markdown table cell."""
    return redact(str(text)).replace("\\", "\\\\").replace("|", "\\|").replace("\r", "").replace("\n", " ").strip()


def code_block(text: str, lang: str = "") -> str:
    text = redact(text).replace("```", "ˋˋˋ").rstrip()
    return f"```{lang}\n{text}\n```"


def details(summary: str, body: str, open_: bool = False) -> str:
    return f"<details{' open' if open_ else ''}><summary>{summary}</summary>\n\n{body.strip()}\n\n</details>\n"


def truncate(text: str, limit: int, where: str = "") -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # Do not leave an open code fence / table row behind.
    cut = cut[: cut.rfind("\n")] if "\n" in cut else cut
    if cut.count("```") % 2:
        cut += "\n```"
    if cut.count("<details") > cut.count("</details>"):
        cut += "\n</details>" * (cut.count("<details") - cut.count("</details>"))
    note = f"see {where}" if where else "full data in the workflow run"
    return cut + f"\n\n_…truncated ({len(text) - len(cut):,} more characters; {note})._\n"


def pct(covered: int, total: int) -> str:
    return f"{covered / total * 100:.1f}%" if total else "n/a"


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def write_summary(md: str) -> None:
    md = truncate(redact(md), SUMMARY_LIMIT, "the build reports artifact")
    path = env("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(md + "\n")
    else:
        sys.stdout.write(md + "\n")


def set_output(name: str, value: str) -> None:
    path = env("GITHUB_OUTPUT")
    if not path:
        print(f"[output] {name}={value[:200]}", file=sys.stderr)
        return
    delim = f"BGS_EOF_{hashlib.sha1(value.encode()).hexdigest()[:12]}"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{name}<<{delim}\n{value}\n{delim}\n")


def parse_xml(path: str):
    try:
        return ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        print(f"::warning title=BGS report::Could not parse {path}: {exc}", file=sys.stderr)
        return None


def http_json(url: str, token: str = "", basic: bool = False, timeout: int = 15):
    """GET a JSON document. Returns (status, data) and never raises."""
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "bgs-ci-report"})
    if token:
        if basic:
            req.add_header("Authorization", "Basic " + base64.b64encode(f"{token}:".encode()).decode())
        else:
            req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8") or "null")
        except Exception:  # noqa: BLE001 - best effort
            body = None
        return exc.code, body
    except Exception as exc:  # noqa: BLE001 - network problems must not fail CI
        print(f"[http] {url.split('?')[0]}: {exc}", file=sys.stderr)
        return 0, None


def git(*args: str, cwd: str | None = None) -> str:
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=60, check=True).stdout
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------------------
# Context


class Ctx:
    def __init__(self) -> None:
        self.server = env("GITHUB_SERVER_URL", "https://github.com")
        self.repo = env("GITHUB_REPOSITORY")
        self.sha = env("HEAD_SHA") or env("GITHUB_SHA")
        self.workspace = os.path.abspath(env("GITHUB_WORKSPACE", git("rev-parse", "--show-toplevel").strip() or os.getcwd()))
        self.project = os.path.abspath(os.getcwd())
        self.run_url = env("RUN_URL") or (
            f"{self.server}/{self.repo}/actions/runs/{env('GITHUB_RUN_ID')}" if env("GITHUB_RUN_ID") else ""
        )
        self.pr = env("PR")

    def rel(self, path: str) -> str:
        path = os.path.abspath(path)
        try:
            rel = os.path.relpath(path, self.workspace)
        except ValueError:
            return path
        return path if rel.startswith("..") else rel.replace(os.sep, "/")

    def blob(self, rel: str, line: int | str | None = None) -> str:
        if not (self.repo and self.sha) or rel.startswith("/"):
            return ""
        return f"{self.server}/{self.repo}/blob/{self.sha}/{urllib.parse.quote(rel)}" + (f"#L{line}" if line else "")

    def file_link(self, rel: str, line=None, label: str | None = None) -> str:
        label = label or (f"{rel}:{line}" if line else rel)
        url = self.blob(rel, line)
        return f"[`{cell(label)}`]({url})" if url else f"`{cell(label)}`"


def find(pattern: str) -> list[str]:
    return sorted(p for p in glob.glob(pattern, recursive=True) if "/.gradle/" not in p and "/node_modules/" not in p)


# --------------------------------------------------------------------------------------
# Gradle build log


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
JAVAC_ERR = re.compile(r"^(?P<file>\S+\.java):(?P<line>\d+): error: (?P<msg>.*)$")


def read_text(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def parse_build_log(path: str) -> dict:
    out = {"failed_tasks": [], "what_went_wrong": "", "javac_errors": [], "present": False}
    if not path or not os.path.isfile(path):
        return out
    out["present"] = True
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = [ANSI.sub("", ln.rstrip("\n")) for ln in fh]
    wrong: list[str] = []
    grab = False
    for ln in lines:
        m = re.match(r"^> Task (\S+) FAILED", ln)
        if m and m.group(1) not in out["failed_tasks"]:
            out["failed_tasks"].append(m.group(1))
        m = JAVAC_ERR.match(ln.strip())
        if m and (m.group("file"), int(m.group("line")), m.group("msg")) not in out["javac_errors"]:
            out["javac_errors"].append((m.group("file"), int(m.group("line")), m.group("msg")))
        if ln.startswith("* What went wrong:"):
            grab = True
            wrong.append("")
            continue
        if grab and (ln.startswith("* Try:") or ln.startswith("* Exception is:") or ln.startswith("BUILD FAILED")):
            grab = False
        if grab:
            wrong.append(ln)
    # Local report paths (file:///home/runner/...) are useless to a reader of the summary.
    out["what_went_wrong"] = re.sub(r"\s*See the report at: file://\S+", "", "\n".join(wrong)).strip()
    return out


def task_failed(log: dict, *names: str) -> bool:
    return any(t.rsplit(":", 1)[-1].startswith(n) for t in log["failed_tasks"] for n in names)


# --------------------------------------------------------------------------------------
# Tests (JUnit XML)


def parse_tests() -> dict:
    res = {"found": False, "tests": 0, "failed": 0, "skipped": 0, "time": 0.0, "classes": [], "failures": []}
    for path in find("**/build/test-results/**/TEST-*.xml"):
        root = parse_xml(path)
        if root is None:
            continue
        res["found"] = True
        suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
        for s in suites:
            tests = int(s.get("tests", 0) or 0)
            failed = int(s.get("failures", 0) or 0) + int(s.get("errors", 0) or 0)
            skipped = int(s.get("skipped", 0) or 0)
            t = float(s.get("time", 0) or 0)
            res["tests"] += tests
            res["failed"] += failed
            res["skipped"] += skipped
            res["time"] += t
            res["classes"].append({"name": s.get("name", "?"), "tests": tests, "failed": failed, "skipped": skipped, "time": t})
            for tc in s.iter("testcase"):
                for kind in ("failure", "error"):
                    f = tc.find(kind)
                    if f is None:
                        continue
                    trace = (f.text or "").strip().splitlines()
                    res["failures"].append({
                        "cls": tc.get("classname", s.get("name", "?")),
                        "name": tc.get("name", "?"),
                        "message": (f.get("message") or (trace[0] if trace else kind)).strip(),
                        "trace": "\n".join(trace[:25]),
                    })
    res["passed"] = res["tests"] - res["failed"] - res["skipped"]
    return res


def test_location(ctx: Ctx, f: dict) -> str:
    """Link to the failing line of the test, found from the stack trace."""
    cls = f["cls"].split("$")[0]
    m = re.search(r"at " + re.escape(cls) + r"[.$][\w$.<>]*\((\w+\.(?:java|kt|groovy)):(\d+)\)", f["trace"])
    if not m:
        return ""
    pkg_path = cls.rsplit(".", 1)[0].replace(".", "/") if "." in cls else ""
    for path in find(f"**/src/*/*/{pkg_path}/{m.group(1)}"):
        return ctx.file_link(ctx.rel(path), m.group(2), f"{m.group(1)}:{m.group(2)}")
    return f"`{m.group(1)}:{m.group(2)}`"


def tests_markdown(t: dict, compact: bool = False, ctx: "Ctx | None" = None) -> str:
    if not t["found"]:
        return "_No test results were produced._\n"
    out = []
    if not compact:
        out += [
            f"**{t['tests']}** tests · ✅ {t['passed']} passed · ❌ {t['failed']} failed · ⏭️ {t['skipped']} skipped · ⏱️ {t['time']:.1f}s",
            "",
        ]
    if t["failures"]:
        body = []
        for f in t["failures"][:30]:
            short = f["cls"].rsplit(".", 1)[-1]
            where = test_location(ctx, f) if ctx else ""
            body.append(f"**{cell(short)} › {cell(f['name'])}**{(' · ' + where) if where else ''}  \n{cell(f['message'])[:500]}")
            if f["trace"] and not compact:
                body.append(code_block(f["trace"]))
            body.append("")
        if len(t["failures"]) > 30:
            body.append(f"_…and {len(t['failures']) - 30} more failures._")
        out.append(details(f"❌ {len(t['failures'])} failing test(s)", "\n".join(body), open_=True))
    if not compact:
        rows = sorted(t["classes"], key=lambda c: (-c["failed"], -c["time"]))
        table = ["| Test class | Tests | Failed | Skipped | Time |", "|---|---:|---:|---:|---:|"]
        for c in rows[:MAX_ROWS]:
            icon = FAIL if c["failed"] else OK
            table.append(f"| {icon} `{cell(c['name'])}` | {c['tests']} | {c['failed']} | {c['skipped']} | {c['time']:.2f}s |")
        if len(rows) > MAX_ROWS:
            table.append(f"| _…{len(rows) - MAX_ROWS} more classes_ | | | | |")
        out.append(details(f"Per-class results ({len(rows)} classes)", "\n".join(table)))
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------------------
# Coverage (JaCoCo XML)


def _counter(el, kind: str) -> tuple[int, int]:
    for c in el.findall("counter"):
        if c.get("type") == kind:
            return int(c.get("covered", 0)), int(c.get("missed", 0))
    return 0, 0


def parse_coverage() -> dict:
    res = {"found": False, "totals": {}, "packages": [], "files": {}}
    totals = {k: [0, 0] for k in ("LINE", "BRANCH", "METHOD", "CLASS", "INSTRUCTION")}
    for path in find("**/build/reports/jacoco/**/*.xml"):
        root = parse_xml(path)
        if root is None or root.tag != "report":
            continue
        res["found"] = True
        # <module>/build/reports/jacoco/... -> sources live under <module>/src/*/java
        module_dir = os.path.abspath(path).split(f"{os.sep}build{os.sep}reports{os.sep}jacoco")[0]
        for kind in totals:
            cov, mis = _counter(root, kind)
            totals[kind][0] += cov
            totals[kind][1] += mis
        for pkg in root.iter("package"):
            lc, lm = _counter(pkg, "LINE")
            bc, bm = _counter(pkg, "BRANCH")
            res["packages"].append({"name": pkg.get("name", "").replace("/", ".") or "(default)", "lc": lc, "lm": lm, "bc": bc, "bm": bm})
            for sf in pkg.findall("sourcefile"):
                lines = {}
                for ln in sf.findall("line"):
                    lines[int(ln.get("nr", 0))] = (int(ln.get("ci", 0)), int(ln.get("mi", 0)), int(ln.get("cb", 0)), int(ln.get("mb", 0)))
                key = f"{pkg.get('name', '')}/{sf.get('name', '')}".lstrip("/")
                res["files"][(module_dir, key)] = {"lines": lines, "line": _counter(sf, "LINE"), "branch": _counter(sf, "BRANCH")}
    res["totals"] = {k: tuple(v) for k, v in totals.items()}
    lc, lm = res["totals"].get("LINE", (0, 0))
    res["line_pct"] = f"{lc / (lc + lm) * 100:.1f}" if lc + lm else ""
    return res


def changed_lines(ctx: Ctx) -> dict[str, set[int]] | None:
    """Changed (added/modified) lines per repo-relative file for this PR, or None if unknown."""
    if not ctx.pr:
        return None
    parents = git("rev-list", "--parents", "-n", "1", "HEAD", cwd=ctx.workspace).split()
    if len(parents) == 3:  # PR merge commit: exactly the PR's changes against the current base
        rng = ["HEAD^1", "HEAD"]
    elif env("BASE_SHA"):
        rng = [f"{env('BASE_SHA')}...HEAD"]
    else:
        return None
    diff = git("diff", "--unified=0", "--no-color", "--diff-filter=AMR", *rng, cwd=ctx.workspace)
    if not diff and not git("rev-parse", "--verify", "HEAD", cwd=ctx.workspace):
        return None
    files: dict[str, set[int]] = {}
    current = None
    for ln in diff.splitlines():
        if ln.startswith("+++ "):
            current = ln[6:] if ln.startswith("+++ b/") else None
            if current:
                files.setdefault(current, set())
        elif ln.startswith("@@") and current:
            m = re.search(r"\+(\d+)(?:,(\d+))?", ln)
            if m:
                start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
                files[current].update(range(start, start + count))
    return files


def changed_coverage(ctx: Ctx, cov: dict) -> dict | None:
    changed = changed_lines(ctx)
    if changed is None:
        return None
    rows, pc, pm = [], 0, 0
    java = {f: lines for f, lines in changed.items() if f.endswith(".java")}
    for rel, lines in java.items():
        absf = os.path.join(ctx.workspace, rel)
        match = None
        for (module_dir, key), data in cov["files"].items():
            if absf.startswith(module_dir + os.sep) and absf.endswith(os.sep + key.replace("/", os.sep)) and f"{os.sep}src{os.sep}" in absf:
                match = data
                break
        if match is None:
            if "/src/main/" in rel:
                rows.append({"file": rel, "line": None, "patch": None, "changed": len(lines), "note": "no coverage data"})
            continue
        c = m = 0
        for nr in lines:
            ci, mi, _, _ = match["lines"].get(nr, (0, 0, 0, 0))
            if ci:
                c += 1
            elif mi:
                m += 1
        pc += c
        pm += m
        lc, lm = match["line"]
        rows.append({"file": rel, "line": (lc, lc + lm), "patch": (c, c + m), "changed": len(lines), "note": ""})
    return {"rows": rows, "patch": (pc, pc + pm), "java_changed": len(java)}


def coverage_markdown(ctx: Ctx, cov: dict, chg: dict | None, compact: bool = False) -> str:
    out = []
    if chg is not None:
        c, t = chg["patch"]
        head = f"**Changed lines covered: {pct(c, t)}** ({c}/{t} executable changed lines)" if t else "_No executable changed lines in main sources._"
        table = ["| Changed file | Changed lines covered | File line coverage |", "|---|---:|---:|"]
        for r in sorted(chg["rows"], key=lambda r: (r["patch"] is None, (r["patch"][0] / r["patch"][1]) if r["patch"] and r["patch"][1] else 2))[:MAX_ROWS]:
            if r["patch"] is None:
                table.append(f"| {ctx.file_link(r['file'])} | n/a | {r['note']} |")
                continue
            pc_, pt_ = r["patch"]
            lc, lt = r["line"]
            icon = "🟢" if pt_ and pc_ / pt_ >= 0.8 else ("🟡" if pt_ and pc_ / pt_ >= 0.5 else ("⚪" if not pt_ else "🔴"))
            table.append(f"| {icon} {ctx.file_link(r['file'])} | {pct(pc_, pt_)} ({pc_}/{pt_}) | {pct(lc, lt)} |")
        body = head + "\n\n" + ("\n".join(table) if chg["rows"] else "_No main-source Java files changed._")
        if compact:
            return body + "\n"
        out.append(details(f"📈 Coverage of changed files · {pct(c, t) if t else 'n/a'}", body, open_=True))
    if compact:
        return "\n".join(out)
    if not cov["found"]:
        out.append("_No JaCoCo report was produced._")
        return "\n".join(out) + "\n"
    rows = ["| Metric | Coverage | Covered / total |", "|---|---:|---:|"]
    for kind in ("LINE", "BRANCH", "METHOD", "CLASS"):
        c, m = cov["totals"].get(kind, (0, 0))
        rows.append(f"| {kind.title()} | {pct(c, c + m)} | {c} / {c + m} |")
    out.insert(0, "\n".join(rows) + "\n")
    pkgs = [p for p in cov["packages"] if p["lc"] + p["lm"]]
    pkgs.sort(key=lambda p: (p["lc"] / (p["lc"] + p["lm"]), -(p["lc"] + p["lm"])))
    if pkgs:
        t = ["| Package | Lines | Branches |", "|---|---:|---:|"]
        for p in pkgs[:15]:
            t.append(f"| `{cell(p['name'])}` | {pct(p['lc'], p['lc'] + p['lm'])} ({p['lc']}/{p['lc'] + p['lm']}) | {pct(p['bc'], p['bc'] + p['bm'])} |")
        out.append(details(f"Lowest-covered packages (15 of {len(pkgs)})" if len(pkgs) > 15 else f"Packages ({len(pkgs)})", "\n".join(t)))
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------------------
# Checkstyle


def parse_checkstyle(ctx: Ctx) -> dict:
    res = {"found": False, "violations": []}
    for path in find("**/build/reports/checkstyle/*.xml"):
        root = parse_xml(path)
        if root is None:
            continue
        res["found"] = True
        for f in root.iter("file"):
            rel = ctx.rel(f.get("name", "?"))
            for e in f.iter("error"):
                src = e.get("source", "")
                rule = src.rsplit(".", 1)[-1]
                rule = rule[:-5] if rule.endswith("Check") else rule
                res["violations"].append({
                    "file": rel, "line": e.get("line", ""), "severity": e.get("severity", "warning"),
                    "rule": rule or "?", "message": e.get("message", ""),
                })
    return res


def checkstyle_markdown(ctx: Ctx, cs: dict, compact: bool = False) -> str:
    v = cs["violations"]
    if not cs["found"]:
        return "_Checkstyle did not run._\n"
    if not v:
        return "✅ No Checkstyle violations.\n"
    by_rule: dict[str, int] = {}
    by_file: dict[str, list] = {}
    for x in v:
        by_rule[x["rule"]] = by_rule.get(x["rule"], 0) + 1
        by_file.setdefault(x["file"], []).append(x)
    rules = ["| Rule | Count |", "|---|---:|"] + [f"| `{cell(r)}` | {n} |" for r, n in sorted(by_rule.items(), key=lambda kv: -kv[1])[:25]]
    if compact:
        return "\n".join(rules) + "\n"
    files = ["| File | Violations | First locations |", "|---|---:|---|"]
    for f, items in sorted(by_file.items(), key=lambda kv: -len(kv[1]))[:20]:
        locs = ", ".join(ctx.file_link(f, x["line"], f"L{x['line']}") for x in items[:5] if x["line"])
        files.append(f"| {ctx.file_link(f)} | {len(items)} | {locs} |")
    listing = ["| Location | Rule | Message |", "|---|---|---|"]
    for x in v[:100]:
        label = f"{os.path.basename(x['file'])}:{x['line']}"
        listing.append(f"| {ctx.file_link(x['file'], x['line'], label)} | `{cell(x['rule'])}` | {cell(x['message'])} |")
    if len(v) > 100:
        listing.append(f"| _…{len(v) - 100} more_ | | |")
    return (
        f"{len(v)} warning(s) in {len(by_file)} file(s) · warnings never fail the build.\n\n"
        + details("By rule", "\n".join(rules), open_=True)
        + details("Top files", "\n".join(files))
        + details(f"All violations ({len(v)})", "\n".join(listing))
    )


# --------------------------------------------------------------------------------------
# plugin.yml / artifact


def parse_plugin_yml() -> dict:
    res = {"applies": False, "validated": False, "keys": {}}
    srcs = find("**/src/main/resources/plugin.yml") + find("**/src/main/resources/paper-plugin.yml")
    res["applies"] = bool(srcs)
    res["validated"] = bool(find("**/build/validatePluginYml/ok"))
    for path in find("**/build/resources/main/plugin.yml") + find("**/build/resources/main/paper-plugin.yml"):
        try:
            with open(path, encoding="utf-8") as fh:
                for ln in fh:
                    m = re.match(r"^([A-Za-z-]+):\s*['\"]?([^'\"#]*?)['\"]?\s*(#.*)?$", ln.rstrip())
                    if m and m.group(1) in ("name", "version", "main", "api-version", "depend"):
                        res["keys"][m.group(1)] = m.group(2).strip()
        except OSError:
            pass
        break
    return res


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def latest_release_jar_size(ctx: Ctx) -> tuple[str, int] | None:
    if not ctx.repo:
        return None
    status, data = http_json(f"{env('GITHUB_API_URL', 'https://api.github.com')}/repos/{ctx.repo}/releases/latest", env("GITHUB_TOKEN"))
    if status != 200 or not isinstance(data, dict):
        return None
    for a in data.get("assets", []):
        if a.get("name", "").endswith(".jar"):
            return data.get("tag_name", "?"), int(a.get("size", 0))
    return None


def artifact_info(ctx: Ctx) -> dict:
    paths = [p for p in env("JAR_PATHS").splitlines() if p.strip() and os.path.isfile(p.strip())]
    jars = [{"name": os.path.basename(p), "size": os.path.getsize(p), "sha256": sha256(p)} for p in (x.strip() for x in paths)]
    info = {"jars": jars, "url": env("JAR_URL"), "label": env("JAR_LABEL"), "retention": env("JAR_RETENTION"), "delta": ""}
    if jars:
        latest = latest_release_jar_size(ctx)
        if latest:
            tag, size = latest
            d = jars[0]["size"] - size
            info["delta"] = f"{'+' if d >= 0 else '−'}{human_size(abs(d))} vs {tag}"
    return info


def artifact_markdown(a: dict) -> str:
    if not a["jars"]:
        return "_No jar was produced._\n"
    rows = ["| File | Size | SHA-256 |", "|---|---:|---|"]
    for j in a["jars"]:
        rows.append(f"| `{cell(j['name'])}` | {human_size(j['size'])} | `{j['sha256']}` |")
    lines = ["\n".join(rows), ""]
    if a["url"]:
        lines.append(f"**Download:** [{cell(a['label'] or a['jars'][0]['name'])}]({a['url']}) · kept {a['retention']} days" + (f" · size {a['delta']}" if a["delta"] else ""))
    elif env("ACT"):
        lines.append("_Artifact upload skipped (running under act)._")
    elif a["delta"]:
        lines.append(f"Size {a['delta']}.")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------
# SonarCloud


SONAR_METRICS = [
    ("new_bugs", "Bugs"), ("new_vulnerabilities", "Vulnerabilities"), ("new_security_hotspots", "Security hotspots"),
    ("new_code_smells", "Code smells"), ("new_coverage", "Coverage on new code"), ("new_duplicated_lines_density", "Duplication on new code"),
]
SONAR_FIX = "Add a valid `SONAR_TOKEN` (SonarCloud → My Account → Security) as an org or repo secret."
SONAR_HOST_FIX = "Set the `SONAR_HOST_URL` secret to exactly `https://sonarcloud.io` (the server, not a page such as `/organizations/...`), or delete it: CI defaults to SonarCloud."
SONAR_PROJECT_FIX = "Import this repo in SonarCloud (**+ → Analyze new project**), keep the key `{key}`, and turn **Automatic Analysis** off for it (Administration → Analysis Method)."
SKIP_STATES = ("no-token", "invalid-token", "bad-host")


def sonar_host() -> str:
    return env("SONAR_HOST_URL", "https://sonarcloud.io").rstrip("/")


def cmd_sonar_preflight() -> int:
    """state = run | disabled | no-token | fork | invalid-token | bad-host ; reason = human text."""
    if env("SONAR_ENABLED", "true") != "true":
        state, reason = "disabled", "`sonar: false`"
    elif not env("SONAR_TOKEN"):
        fork = env("IS_FORK") == "true" or env("GITHUB_ACTOR") == "dependabot[bot]"
        state, reason = ("fork", "no secrets on fork/Dependabot PRs") if fork else ("no-token", "no `SONAR_TOKEN` secret")
    elif urllib.parse.urlsplit(sonar_host()).path not in ("", "/"):
        state, reason = "bad-host", "`SONAR_HOST_URL` points at a web page, not the SonarCloud server"
    else:
        status, data = http_json(f"{sonar_host()}/api/authentication/validate", env("SONAR_TOKEN"), basic=True)
        if status == 200 and not isinstance(data, dict):
            state, reason = "bad-host", "`SONAR_HOST_URL` returned a web page instead of the SonarCloud API"
        elif status == 200 and isinstance(data, dict) and data.get("valid") is False:
            state, reason = "invalid-token", "`SONAR_TOKEN` was rejected by SonarCloud (expired or revoked)"
        else:  # valid, or SonarCloud unreachable: let the scanner decide
            state, reason = "run", "token valid" if status == 200 else f"token check inconclusive (HTTP {status})"
    if state == "invalid-token":
        print(f"::warning title=SonarCloud::{reason}. {SONAR_FIX}")
    elif state == "bad-host":
        print(f"::warning title=SonarCloud::{reason}. {SONAR_HOST_FIX}")
    set_output("state", state)
    set_output("reason", reason)
    print(f"sonar preflight: {state} ({reason})")
    return 0


def sonar_results(ctx: Ctx) -> dict:
    project = env("SONAR_PROJECT")
    host = sonar_host()
    scope = {"pullRequest": ctx.pr} if ctx.pr else ({"branch": env("SONAR_BRANCH")} if env("SONAR_BRANCH") else {})
    dash = f"{host}/summary/new_code?" + urllib.parse.urlencode({"id": project, **scope})
    res = {"state": env("SONAR_STATE", "disabled"), "reason": env("SONAR_REASON"), "outcome": env("SONAR_OUTCOME"), "url": dash, "gate": "", "metrics": {}, "conditions": []}
    if res["state"] != "run" or res["outcome"] != "success" or not project:
        return res
    token = env("SONAR_TOKEN")
    # Wait for the server-side analysis (compute engine) so the gate reflects this commit.
    task = {}
    for path in find("**/build/sonar/report-task.txt"):
        with open(path, encoding="utf-8") as fh:
            task = dict(ln.strip().split("=", 1) for ln in fh if "=" in ln)
        break
    if task.get("ceTaskUrl"):
        deadline = time.time() + int(env("SONAR_WAIT_SECONDS", "120"))
        while time.time() < deadline:
            status, data = http_json(task["ceTaskUrl"], token, basic=True)
            st = (data or {}).get("task", {}).get("status") if status == 200 else None
            if st in ("SUCCESS", "FAILED", "CANCELED") or status not in (200,):
                break
            time.sleep(4)
    q = urllib.parse.urlencode({"projectKey": project, **scope})
    status, data = http_json(f"{host}/api/qualitygates/project_status?{q}", token, basic=True)
    if status == 200 and isinstance(data, dict):
        ps = data.get("projectStatus", {})
        res["gate"] = ps.get("status", "")
        res["conditions"] = [c for c in ps.get("conditions", []) if c.get("status") == "ERROR"]
    q = urllib.parse.urlencode({"component": project, "metricKeys": ",".join(k for k, _ in SONAR_METRICS), **scope})
    status, data = http_json(f"{host}/api/measures/component?{q}", token, basic=True)
    if status == 200 and isinstance(data, dict):
        for m in data.get("component", {}).get("measures", []):
            val = m.get("value")
            if val is None and m.get("period"):
                val = m["period"].get("value")
            if val is None and m.get("periods"):
                val = m["periods"][0].get("value")
            res["metrics"][m.get("metric")] = val
    return res


def sonar_row(s: dict) -> tuple[str, str, str]:
    st = s["state"]
    if st == "disabled":
        return SKIP, "skipped (disabled)", ""
    if st == "fork":
        return SKIP, "skipped (no secrets on fork/Dependabot PRs)", ""
    if st in SKIP_STATES:
        why = {"invalid-token": "no valid SONAR_TOKEN", "bad-host": "wrong SONAR_HOST_URL"}.get(st, "no SONAR_TOKEN")
        return SKIP, f"skipped ({why})", ""
    if s["outcome"] != "success":
        if s["outcome"] in ("", "skipped"):
            return SKIP, "skipped (build failed)", ""
        return (FAIL if env("SONAR_BLOCKING") == "true" else WARN), "analysis failed" + ("" if env("SONAR_BLOCKING") == "true" else " (advisory)"), s["url"]
    gate = s["gate"]
    m = s["metrics"]
    bits = []
    for key, label in (("new_bugs", "bugs"), ("new_vulnerabilities", "vulns"), ("new_code_smells", "smells")):
        if m.get(key) not in (None, ""):
            bits.append(f"{fmt_metric(key, m[key])} {label}")
    extra = (" · " + ", ".join(bits)) if bits else ""
    if gate == "OK":
        return OK, "quality gate passed" + extra, s["url"]
    if gate == "ERROR":
        return (FAIL if env("SONAR_BLOCKING") == "true" else WARN), "quality gate failed" + extra, s["url"]
    return OK, "analysed (gate pending)" + extra, s["url"]


def fmt_metric(key: str, val) -> str:
    if val in (None, ""):
        return "–"
    if key in ("new_coverage", "new_duplicated_lines_density"):
        try:
            return f"{float(val):.1f}%"
        except ValueError:
            return str(val)
    try:
        return str(int(float(val)))
    except ValueError:
        return str(val)


def sonar_markdown(s: dict) -> str:
    st = s["state"]
    if st in SKIP_STATES:
        fix = SONAR_HOST_FIX if st == "bad-host" else SONAR_FIX
        return f"⏭️ **Skipped** — {s['reason'] or 'no valid SONAR_TOKEN'}.  \n💡 {fix}\n"
    if st in ("disabled", "fork"):
        return f"⏭️ Skipped — {s['reason'] or st}.\n"
    if s["outcome"] != "success":
        if s["outcome"] in ("", "skipped"):
            return "⏭️ Skipped — the build failed before analysis.\n"
        log = parse_build_log(env("SONAR_LOG"))
        cause = code_block(log["what_went_wrong"][:3000]) if log["what_went_wrong"] else "The *SonarCloud analysis* step has the scanner output."
        raw = read_text(env("SONAR_LOG"))
        if "Project not found" in raw or "not authorized to analyze" in raw.lower():
            cause += f"\n💡 {SONAR_PROJECT_FIX.format(key=env('SONAR_PROJECT'))}\n"
        elif "Failed bootstrap index response" in raw:
            cause += f"\n💡 {SONAR_HOST_FIX}\n"
        return f"{sonar_row(s)[0]} SonarCloud analysis failed ({'blocking' if env('SONAR_BLOCKING') == 'true' else 'advisory'}).\n\n{cause}\n"
    gate = {"OK": "✅ Passed", "ERROR": "❌ Failed"}.get(s["gate"], s["gate"] or "unknown")
    out = [f"Quality gate: **{gate}** · [Open in SonarCloud]({s['url']})", ""]
    if s["metrics"]:
        out += ["| New code | Value |", "|---|---:|"]
        out += [f"| {label} | {fmt_metric(key, s['metrics'].get(key))} |" for key, label in SONAR_METRICS]
    if s["conditions"]:
        out += ["", "Failed conditions: " + ", ".join(f"`{cell(c.get('metricKey'))}` {cell(c.get('actualValue'))} (limit {cell(c.get('errorThreshold'))})" for c in s["conditions"])]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------------------
# build


def row(check: str, status: str, text: str, link: str = "") -> dict:
    return {"check": check, "status": status, "text": text, "link": link}


def render_rows(rows: list[dict]) -> str:
    out = ["| Check | Result |", "|---|---|"]
    for r in rows:
        link = f" · [open]({r['link']})" if r["link"] else ""
        out.append(f"| {r['check']} | {r['status']} {cell(r['text'])}{link} |")
    return "\n".join(out) + "\n"


def cmd_build() -> int:
    ctx = Ctx()
    outcome = env("BUILD_OUTCOME", "success")
    log = parse_build_log(env("BUILD_LOG"))
    tests = parse_tests()
    cov = parse_coverage()
    chg = changed_coverage(ctx, cov) if cov["found"] else None
    cs = parse_checkstyle(ctx)
    py = parse_plugin_yml()
    art = artifact_info(ctx)
    sonar = sonar_results(ctx)
    run = ctx.run_url
    built = outcome == "success"

    rows = []
    # Compile
    if task_failed(log, "compile"):
        n = len(log["javac_errors"])
        rows.append(row("Compile", FAIL, f"{n} compiler error(s)" if n else "compilation failed", run))
    elif built or tests["found"] or find("**/build/classes/java/main/**/*.class"):
        rows.append(row("Compile", OK, "compiled"))
    else:
        rows.append(row("Compile", SKIP, "not reached", run))
    # Tests
    if tests["found"]:
        st = FAIL if tests["failed"] or task_failed(log, "test") else OK
        if tests["tests"] == 0:
            st, txt = WARN, "no tests"
        else:
            txt = f"{tests['passed']} passed · {tests['failed']} failed · {tests['skipped']} skipped"
        rows.append(row("Tests", st, txt))
    elif task_failed(log, "test"):
        rows.append(row("Tests", FAIL, "test task failed", run))
    else:
        rows.append(row("Tests", WARN if built else SKIP, "no tests found" if built else "not run"))
    # Checkstyle
    nv = len(cs["violations"])
    if task_failed(log, "checkstyle"):
        rows.append(row("Checkstyle", FAIL, f"{nv} violation(s), task failed", run))
    elif cs["found"]:
        rows.append(row("Checkstyle", WARN if nv else OK, f"{nv} warning(s)" if nv else "clean"))
    else:
        rows.append(row("Checkstyle", NA if built else SKIP, "not applied" if built else "not run"))
    # plugin.yml
    if task_failed(log, "validatePluginYml"):
        rows.append(row("plugin.yml", FAIL, (log["what_went_wrong"].splitlines() or ["invalid"])[-1].strip()[:160], run))
    elif py["validated"]:
        k = py["keys"]
        rows.append(row("plugin.yml", OK, " · ".join(x for x in (k.get("name"), k.get("version") and f"v{k['version']}", k.get("api-version") and f"api {k['api-version']}") if x) or "valid"))
    elif py["applies"]:
        rows.append(row("plugin.yml", SKIP, "not validated (build stopped earlier)"))
    else:
        rows.append(row("plugin.yml", NA, "n/a (library)"))
    # Coverage
    if cov["found"]:
        lc, lm = cov["totals"]["LINE"]
        bc, bm = cov["totals"]["BRANCH"]
        txt = f"{pct(lc, lc + lm)} lines · {pct(bc, bc + bm)} branches"
        if chg is not None and chg["patch"][1]:
            txt += f" · changed lines {pct(*chg['patch'])}"
        rows.append(row("Coverage", "📊", txt))
    else:
        why = "no report" if built else ("no report (JaCoCo only runs after tests pass)" if tests["found"] else "not run")
        rows.append(row("Coverage", NA if built else SKIP, why))
    # Sonar
    s_icon, s_txt, s_link = sonar_row(sonar)
    rows.append(row("SonarCloud", s_icon, s_txt, s_link))
    # Artifact
    if art["jars"]:
        j = art["jars"][0]
        txt = f"{art['label'] or j['name']} · {human_size(j['size'])}" + (f" ({art['delta']})" if art["delta"] else "")
        if art["retention"] and art["url"]:
            txt += f" · {art['retention']} days"
        rows.append(row("Artifact", "📦", txt, art["url"]))
    else:
        rows.append(row("Artifact", FAIL if built else SKIP, "no jar produced" if built else "not built"))

    failed = [r for r in rows if r["status"] == FAIL] or ([row("Build", FAIL, "")] if not built else [])
    headline = f"{FAIL} Build failed" if failed else (f"{WARN} Passed with warnings" if any(r["status"] == WARN for r in rows) else f"{OK} All checks passed")

    # Failure diagnosis, straight from the Gradle output.
    diag = ""
    if not built:
        parts = []
        if log["failed_tasks"]:
            parts.append("Failed task(s): " + ", ".join(f"`{t}`" for t in log["failed_tasks"]))
        if log["javac_errors"]:
            t = ["| Location | Error |", "|---|---|"]
            for f, ln, msg in log["javac_errors"][:30]:
                rel = ctx.rel(f) if os.path.isabs(f) else f
                t.append(f"| {ctx.file_link(rel, ln, os.path.basename(f) + ':' + str(ln))} | {cell(msg)} |")
            parts.append("\n".join(t))
        if log["what_went_wrong"]:
            parts.append(code_block(log["what_went_wrong"][:4000]))
        if not parts:
            parts.append(f"Gradle did not report a cause. Open the [run]({run}) and expand the *Build* step.")
        diag = "> [!CAUTION]\n> **Build failed.** The cause is below; no need to open the logs.\n\n" + "\n\n".join(parts) + "\n"

    md = [f"## BGS CI · Build & test · {headline}", ""]
    if ctx.sha:
        md.append(f"<sub>Commit `{ctx.sha[:7]}`" + (f" · PR #{ctx.pr}" if ctx.pr else "") + (" · security checks run in the **Dependency security** job; the **CI dashboard** job has the combined overview</sub>" if env("SECURITY_ENABLED", "true") == "true" else "</sub>"))
        md.append("")
    md += [render_rows(rows), diag]
    md += ["### 🧪 Tests", tests_markdown(tests, ctx=ctx)]
    md += ["### 📊 Coverage (JaCoCo)", coverage_markdown(ctx, cov, chg)]
    md += ["### 🧹 Checkstyle", checkstyle_markdown(ctx, cs)]
    md += ["### 🔎 SonarCloud", sonar_markdown(sonar)]
    md += ["### 📦 Artifact", artifact_markdown(art)]
    write_summary("\n".join(md))

    # Compact data for the dashboard / PR comment job.
    det = []
    if diag:
        det.append({"title": "❌ Build failure", "md": truncate(diag, DETAIL_LIMIT), "open": True})
    if tests["failures"]:
        det.append({"title": f"❌ {len(tests['failures'])} failing test(s)", "md": truncate(tests_markdown(tests, compact=True, ctx=ctx), DETAIL_LIMIT), "open": True})
    if chg is not None and chg["rows"]:
        det.append({"title": f"📈 Changed-file coverage · {pct(*chg['patch']) if chg['patch'][1] else 'n/a'}", "md": truncate(coverage_markdown(ctx, cov, chg, compact=True), DETAIL_LIMIT)})
    if cs["violations"]:
        det.append({"title": f"🧹 Checkstyle · {nv} warning(s)", "md": truncate(checkstyle_markdown(ctx, cs, compact=True), DETAIL_LIMIT)})
    if sonar["state"] in SKIP_STATES:
        det.append({"title": "🔎 SonarCloud skipped", "md": sonar_markdown(sonar)})
    data = {
        "v": 1, "rows": rows, "details": det, "headline": headline,
        "jar": {"label": art["label"] or (art["jars"][0]["name"] if art["jars"] else ""), "url": art["url"], "retention": art["retention"],
                "size": human_size(art["jars"][0]["size"]) if art["jars"] else ""},
        "coverage": cov.get("line_pct", ""),
    }
    set_output("dashboard", json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return 0


# --------------------------------------------------------------------------------------
# security


SEV_ORDER = {"critical": 0, "high": 1, "moderate": 2, "medium": 2, "low": 3}
SEV_ICON = {"critical": "🟥", "high": "🟧", "moderate": "🟨", "medium": "🟨", "low": "⬜"}


def load_json_env(name: str):
    raw = env(name)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def parse_snyk(path: str) -> dict | None:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    projects = data if isinstance(data, list) else [data]
    issues: dict[tuple, dict] = {}
    scanned = 0
    errors = []
    for p in projects:
        if not isinstance(p, dict):
            continue
        if p.get("error"):
            errors.append(str(p.get("error"))[:300])
            continue
        scanned += 1
        for v in p.get("vulnerabilities", []) or []:
            key = (v.get("id"), v.get("packageName"), v.get("version"))
            it = issues.setdefault(key, {
                "id": v.get("id", ""), "severity": (v.get("severity") or "?").lower(), "pkg": v.get("packageName", "?"),
                "version": v.get("version", "?"), "title": v.get("title", ""), "fixed": v.get("fixedIn") or [], "paths": 0,
                "project": p.get("displayTargetFile") or p.get("projectName", ""),
            })
            it["paths"] += 1
    return {"issues": sorted(issues.values(), key=lambda i: (SEV_ORDER.get(i["severity"], 9), i["pkg"])), "scanned": scanned, "errors": errors}


def snyk_markdown(s: dict | None, outcome: str, has_token: bool) -> tuple[str, tuple[str, str]]:
    blocking = env("SECURITY_BLOCKING") == "true"
    if not has_token:
        return ("⏭️ Skipped — no `SNYK_TOKEN` secret.  \n💡 Add a Snyk API token (app.snyk.io → Account settings) as an org or repo secret.\n", (SKIP, "skipped (no SNYK_TOKEN)"))
    if outcome in ("", "skipped"):
        return ("⏭️ Snyk did not run.\n", (SKIP, "not run"))
    if s is None:
        st = (FAIL if blocking else WARN) if outcome == "failure" else OK
        return (f"{st} Snyk produced no JSON report (outcome: {outcome}). The *Snyk test* step has the CLI output.\n", (st, f"no report ({outcome})"))
    out = [f"Scanned {s['scanned']} Gradle project(s) · runtime dependencies only · threshold **high**", ""]
    for e in s["errors"]:
        out.append(f"> [!WARNING]\n> {cell(e)}\n")
    if not s["issues"]:
        out.append("✅ **0 issues** at high or critical severity.")
        st = (WARN, "scan errors") if s["errors"] else (OK, "0 high/critical issues")
        return "\n".join(out) + "\n", st
    t = ["| Severity | Package | Issue | Fixed in | Paths |", "|---|---|---|---|---:|"]
    for i in s["issues"][:MAX_ROWS]:
        link = f"[{cell(i['title'])}](https://security.snyk.io/vuln/{urllib.parse.quote(i['id'])})" if i["id"] else cell(i["title"])
        t.append(f"| {SEV_ICON.get(i['severity'], '')} {i['severity']} | `{cell(i['pkg'])}@{cell(i['version'])}` | {link} | {cell(', '.join(i['fixed']) or '—')} | {i['paths']} |")
    if len(s["issues"]) > MAX_ROWS:
        t.append(f"| _…{len(s['issues']) - MAX_ROWS} more_ | | | | |")
    out.append("\n".join(t))
    counts: dict[str, int] = {}
    for i in s["issues"]:
        counts[i["severity"]] = counts.get(i["severity"], 0) + 1
    summ = ", ".join(f"{n} {sev}" for sev, n in sorted(counts.items(), key=lambda kv: SEV_ORDER.get(kv[0], 9)))
    return "\n".join(out) + "\n", ((FAIL if blocking else WARN), summ + ("" if blocking else " (advisory)"))


def as_change_list(value) -> list[dict]:
    """dependency-review outputs are lists of changes, except license changes, which are an
    object of lists ({"forbidden": [...], "unresolved": [...], "unlicensed": [...]})."""
    if isinstance(value, list):
        return [c for c in value if isinstance(c, dict)]
    if isinstance(value, dict):
        return [c for v in value.values() for c in as_change_list(v)]
    return []


def review_markdown(outcome: str, is_pr: bool) -> tuple[str, tuple[str, str]]:
    blocking = env("SECURITY_BLOCKING") == "true"
    if not is_pr:
        return "⏭️ Dependency review runs on pull requests only.\n", (SKIP, "PRs only")
    if outcome in ("", "skipped"):
        return "⏭️ Dependency review did not run.\n", (SKIP, "not run")
    vuln = as_change_list(load_json_env("REVIEW_VULNERABLE"))
    denied = as_change_list(load_json_env("REVIEW_DENIED"))
    lic_raw = load_json_env("REVIEW_LICENSES")
    if isinstance(lic_raw, dict):
        # Only forbidden licenses are findings; "unresolved"/"unlicensed" (e.g. our own unlicensed
        # build-logic workflow refs) are listed for information without raising the status.
        lic = as_change_list(lic_raw.get("forbidden"))
        lic_info = as_change_list(lic_raw.get("unresolved")) + as_change_list(lic_raw.get("unlicensed"))
    else:
        lic, lic_info = as_change_list(lic_raw), []
    out = ["Dependencies added or changed by this PR, checked against the GitHub Advisory Database · fail threshold **high**"]
    rows = []
    for c in vuln:
        for v in c.get("vulnerabilities", []) or [{}]:
            sev = (v.get("severity") or "?").lower()
            adv = v.get("advisory_ghsa_id", "")
            title = v.get("advisory_summary", "")
            link = f"[{cell(title or adv)}]({v.get('advisory_url')})" if v.get("advisory_url") else cell(title or adv)
            rows.append((SEV_ORDER.get(sev, 9), f"| {SEV_ICON.get(sev, '')} {sev} | `{cell(c.get('name'))}@{cell(c.get('version'))}` | {link} | `{cell(c.get('manifest', ''))}` |"))
    if rows:
        out.append("\n".join(["| Severity | Package | Advisory | Manifest |", "|---|---|---|---|"] + [r for _, r in sorted(rows)][:MAX_ROWS]))
    for title, items in (("Denied packages", denied), ("License problems", lic)):
        if items:
            out.append(f"**{title}:** " + ", ".join(f"`{cell(c.get('name'))}@{cell(c.get('version'))}`" + (f" ({cell(c.get('license'))})" if c.get("license") else "") for c in items[:30]))
    if lic_info:
        out.append("ℹ️ License not detected (informational): " + ", ".join(f"`{cell(c.get('name'))}@{cell(c.get('version'))}`" for c in lic_info[:30]))
    if outcome == "failure" and not (vuln or denied or lic):
        out.append("The action failed without reporting findings; most often the repo's dependency graph is disabled (Settings → Code security).")
        return "\n\n".join(out) + "\n", ((FAIL if blocking else WARN), "action failed (dependency graph enabled?)")
    if not (vuln or denied or lic):
        out.append("✅ No vulnerable, denied or mislicensed dependencies introduced.")
        return "\n\n".join(out) + "\n", (OK, "no new vulnerable deps")
    n = len(rows) + len(denied) + len(lic)
    return "\n\n".join(out) + "\n", ((FAIL if blocking and outcome == "failure" else WARN), f"{n} finding(s)" + ("" if blocking else " (advisory)"))


def cmd_security() -> int:
    is_pr = env("IS_PR") == "true"
    review_md, (r_icon, r_txt) = review_markdown(env("REVIEW_OUTCOME"), is_pr)
    snyk = parse_snyk(env("SNYK_JSON"))
    snyk_md, (s_icon, s_txt) = snyk_markdown(snyk, env("SNYK_OUTCOME"), env("HAS_SNYK_TOKEN") == "true")
    rows = [row("Dependency review", r_icon, r_txt), row("Snyk", s_icon, s_txt)]
    for r in rows:
        if r["status"] in (WARN, FAIL):
            print(f"::warning title={r['check']}::{r['text']} (details in the job summary)")
    md = ["## BGS CI · Dependency security", "", render_rows(rows), "### 🔍 Dependency review", review_md, "### 🛡️ Snyk", snyk_md]
    write_summary("\n".join(md))
    det = []
    if r_icon in (WARN, FAIL):
        det.append({"title": f"🔍 Dependency review · {r_txt}", "md": truncate(review_md, DETAIL_LIMIT)})
    if s_icon in (WARN, FAIL):
        det.append({"title": f"🛡️ Snyk · {s_txt}", "md": truncate(snyk_md, DETAIL_LIMIT)})
    set_output("dashboard", json.dumps({"v": 1, "rows": rows, "details": det}, ensure_ascii=False, separators=(",", ":")))
    return 0


# --------------------------------------------------------------------------------------
# dashboard (combined overview + sticky PR comment)


def cmd_dashboard() -> int:
    ctx = Ctx()
    build = load_json_env("BUILD_DASHBOARD") or {}
    sec = load_json_env("SECURITY_DASHBOARD") or {}
    build_result = env("BUILD_RESULT", "unknown")
    sec_result = env("SECURITY_RESULT", "skipped")
    rows = list(build.get("rows") or [])
    if not rows:
        rows.append(row("Build & test", FAIL if build_result == "failure" else SKIP, f"job {build_result}, no dashboard data", ctx.run_url))
    if sec.get("rows"):
        rows += sec["rows"]
    elif sec_result == "skipped":
        rows.append(row("Dependency security", SKIP, "disabled (`security: false`)"))
    else:
        rows.append(row("Dependency security", WARN, f"job {sec_result}, no dashboard data", ctx.run_url))

    if build_result == "failure" or any(r["status"] == FAIL for r in rows):
        headline = f"{FAIL} failing"
    elif build_result == "cancelled":
        headline = "⚪ cancelled"
    elif any(r["status"] == WARN for r in rows):
        headline = f"{WARN} passed with warnings"
    else:
        headline = f"{OK} all checks passed"

    head = [f"### BGS CI · `{ctx.sha[:7]}` · {headline}" if ctx.sha else f"### BGS CI · {headline}"]
    jar = build.get("jar") or {}
    if jar.get("url"):
        head.append(f"**📦 Test jar:** [{cell(jar.get('label'))}]({jar['url']}) · {jar.get('size', '')} · expires in {jar.get('retention', '?')} days")
    body = "\n".join(head) + "\n\n" + render_rows(rows) + "\n"
    dets = list(build.get("details") or []) + list(sec.get("details") or [])
    det_md = "".join(details(d["title"], d["md"], open_=bool(d.get("open"))) for d in dets)
    footer = f"\n<sub>Advisory checks never block merge · [full dashboard & logs]({ctx.run_url}) · updated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}</sub>\n"
    marker = "<!-- bgs-ci -->\n"
    room = COMMENT_LIMIT - len(marker) - len(body) - len(footer)
    comment = marker + body + truncate(det_md, max(room, 1000), "the workflow run summary") + footer
    path = env("BGS_COMMENT_FILE")
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(redact(comment))
    write_summary("## BGS CI · Overview\n\n" + body + det_md + footer)
    print(body)  # the overview table is also echoed to the step log
    return 0


# --------------------------------------------------------------------------------------
# release


def cmd_release() -> int:
    ctx = Ctx()
    tag, version = env("TAG"), env("VERSION")
    tests = parse_tests()
    cov = parse_coverage()
    jars = [p.strip() for p in env("JAR_PATHS").splitlines() if p.strip() and os.path.isfile(p.strip())]
    lc, lm = cov["totals"].get("LINE", (0, 0)) if cov["found"] else (0, 0)
    bc, bm = cov["totals"].get("BRANCH", (0, 0)) if cov["found"] else (0, 0)
    att = env("ATTESTATION_URL") or (f"{ctx.server}/{ctx.repo}/attestations" if ctx.repo else "")
    lines = [
        "<!-- bgs-build-report -->",
        "## Build report",
        "",
        "| | |",
        "|---|---|",
        f"| Version | `{cell(version)}` ({'pre-release' if env('PRERELEASE') == 'true' else 'release'}) |",
        f"| Commit | [`{ctx.sha[:7]}`]({ctx.server}/{ctx.repo}/commit/{ctx.sha}) |" if ctx.sha and ctx.repo else f"| Commit | `{ctx.sha[:7]}` |",
        f"| Tests | {tests['passed']} passed · {tests['failed']} failed · {tests['skipped']} skipped |" if tests["found"] else "| Tests | no test results |",
        f"| Coverage | {pct(lc, lc + lm)} lines · {pct(bc, bc + bm)} branches |" if cov["found"] else "| Coverage | n/a |",
        f"| Provenance | [build attestation]({att}) · verify with `gh attestation verify <jar> -R {ctx.repo}` |" if att else "| Provenance | n/a |",
    ]
    if ctx.run_url:
        lines.append(f"| Workflow run | [{env('GITHUB_RUN_ID')}]({ctx.run_url}) |")
    lines += ["", "| File | Size | SHA-256 |", "|---|---:|---|"]
    for p in jars:
        lines.append(f"| `{cell(os.path.basename(p))}` | {human_size(os.path.getsize(p))} | `{sha256(p)}` |")
    report = "\n".join(lines) + "\n"
    path = env("BGS_RELEASE_NOTES_FILE")
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(report)
    status = "Dry run — nothing was published" if env("DRY_RUN") == "true" else f"Release [{tag}]({ctx.server}/{ctx.repo}/releases/tag/{urllib.parse.quote(tag)})"
    flags = f"prerelease={env('PRERELEASE')}, latest={env('LATEST')}, publish={env('PUBLISH')}"
    write_summary(f"## BGS Release · {tag}\n\n{status} ({flags})\n\n" + report.replace("<!-- bgs-build-report -->\n", "").replace("## Build report", "", 1))
    return 0


# --------------------------------------------------------------------------------------


COMMANDS = {
    "sonar-preflight": cmd_sonar_preflight,
    "build": cmd_build,
    "security": cmd_security,
    "dashboard": cmd_dashboard,
    "release": cmd_release,
}


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in COMMANDS:
        print(f"usage: {argv[0]} {{{'|'.join(COMMANDS)}}}", file=sys.stderr)
        return 2
    try:
        return COMMANDS[argv[1]]()
    except Exception as exc:  # noqa: BLE001 - reporting must never fail CI
        import traceback

        traceback.print_exc()
        print(f"::warning title=BGS report::{argv[1]} report failed: {exc}")
        write_summary(f"> [!WARNING]\n> The BGS `{argv[1]}` report could not be rendered ({cell(exc)}). Check the step log.\n")
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
