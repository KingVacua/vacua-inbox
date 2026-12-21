#!/usr/bin/env python3
"""Check GitHub workflow files for the CI mistakes listed in ci-causes.md.

Usage:
    python3 scripts/check_workflows.py <repo-checkout> [--repo-name owner/name]

Output: one line per finding, `repo/file.yml:line: P<n> what is wrong and how to
fix it`, then a count. Exit 1 when there are findings, 0 when clean.

Limits: workflow files over 1 MiB are refused, finding text is kept on one line
and cut at 300 characters, symlinked workflows or workflow directories are
refused, and bad YAML, duplicate keys or wrong field types stop with a plain
`Error:` line.

Rules:
    P1 A check must match a marker, not exact content text.
    P2 Every `uses:` action must be pinned to a full 40-character commit SHA.
    P3 Every pip requirement must be pinned with `==`.
    P4 Every shell script a workflow runs must be mode 100755 in git.
    P5 A later step that needs an earlier step must check that it ran.
    P6 A test job must run where its package is importable.
    P7 A `paths:` filter must include the test files it gates.
    P8 A step that needs a token must fail when the token is empty.
    P9 A change that touches only .github/workflows/** must start a job on a
       pull request and on a direct push to main.

Plain Python 3, no third-party packages. The reader below handles only the
subset of YAML that GitHub workflows use: block maps, block lists, `|` and `>`
blocks, quoted scalars and flow lists.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import stat
import subprocess
import sys

MAX_WORKFLOW_BYTES = 1024 * 1024
MAX_FINDING_TEXT = 300
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SAFE_LABEL_PART_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class WorkflowError(Exception):
    """Bad input or a tool failure that stops the check with a plain Error."""


def clean_text(value, limit=MAX_FINDING_TEXT):
    """Keep a finding on one line and bound its length."""
    out = []
    for ch in str(value):
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 32 or ord(ch) == 127:
            out.append("?")
        else:
            out.append(ch)
    text = "".join(out)
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def clean_label(label):
    """Do not echo hostile file names into finding labels."""
    parts = str(label).split("/")
    return "/".join(p if SAFE_LABEL_PART_RE.match(p) else "<unsafe name>" for p in parts)


class Rec:
    """One meaningful line of YAML."""

    __slots__ = ("indent", "text", "line", "block")

    def __init__(self, indent, text, line, block=None):
        self.indent = indent
        self.text = text
        self.line = line
        self.block = block


class Doc:
    def __init__(self, data, lines):
        self.data = data
        self.lines = lines

    def line(self, path, default=1):
        p = path
        while True:
            if p in self.lines:
                return self.lines[p]
            if not p:
                return default
            p = p[:-1]


def _strip_comment(text):
    out = []
    quote = None
    for ch in text:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).rstrip()


def _split_flow(text):
    parts, buf, quote = [], [], None
    for ch in text:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == ",":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if "".join(buf).strip():
        parts.append("".join(buf))
    return [p.strip() for p in parts]


def _scalar(text):
    t = text.strip()
    if t.startswith("[") and t.endswith("]"):
        inner = t[1:-1].strip()
        return [] if not inner else [_scalar(p) for p in _split_flow(inner)]
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        body = t[1:-1]
        if t[0] == "'":
            return body.replace("''", "'")
        return body.replace('\\"', '"').replace("\\n", "\n")
    return t


def _parse_map(recs, idx, indent, path, lines):
    result = {}
    while idx < len(recs) and recs[idx].indent == indent and not recs[idx].text.startswith("- "):
        rec = recs[idx]
        m = re.match(r"^([^:]+):(?:[ ](.*))?$", rec.text)
        if not m:
            idx += 1
            continue
        key = m.group(1).strip().strip("\"'")
        rest = m.group(2)
        if key in result:
            raise WorkflowError("duplicate key on line %d" % rec.line)
        lines[path + (key,)] = rec.line
        if rec.block is not None:
            result[key] = rec.block
            lines[path + (key, "#block")] = rec.line + 1
            idx += 1
            continue
        # An anchor can label a nested block: `paths: &paths`.
        if (
            rest is not None
            and re.fullmatch(r"&[A-Za-z0-9_-]+", rest.strip())
            and idx + 1 < len(recs)
            and (
                recs[idx + 1].indent > indent
                or (recs[idx + 1].indent == indent and recs[idx + 1].text.startswith("- "))
            )
        ):
            child, idx = _parse_block(recs, idx + 1, recs[idx + 1].indent, path + (key,), lines)
            result[key] = child
            continue
        if rest is None or rest.strip() == "":
            # A block sequence can start at the same indent as its key:
            #
            #     branches:
            #     - main
            if idx + 1 < len(recs) and (
                recs[idx + 1].indent > indent
                or (recs[idx + 1].indent == indent and recs[idx + 1].text.startswith("- "))
            ):
                child, idx = _parse_block(recs, idx + 1, recs[idx + 1].indent, path + (key,), lines)
                result[key] = child
            else:
                result[key] = None
                idx += 1
            continue
        result[key] = _scalar(rest)
        idx += 1
    return result, idx


def _parse_list(recs, idx, indent, path, lines):
    result = []
    while idx < len(recs) and recs[idx].indent == indent and recs[idx].text.startswith("-"):
        rec = recs[idx]
        item_path = path + (len(result),)
        text = rec.text[1:].lstrip()
        if text == "":
            if idx + 1 < len(recs) and recs[idx + 1].indent > indent:
                child, idx = _parse_block(recs, idx + 1, recs[idx + 1].indent, item_path, lines)
                result.append(child)
            else:
                result.append(None)
                idx += 1
            continue
        if re.match(r"^[^:]+:(?:[ ].*)?$", text):
            # A list item that starts a mapping: `- name: value`.
            lines[item_path] = rec.line
            recs[idx] = Rec(indent + 2, text, rec.line, rec.block)
            child, idx = _parse_map(recs, idx, indent + 2, item_path, lines)
            result.append(child)
            continue
        result.append(_scalar(text))
        lines[item_path] = rec.line
        idx += 1
    return result, idx


def _parse_block(recs, idx, indent, path, lines):
    if idx >= len(recs):
        return None, idx
    if recs[idx].text.startswith("- "):
        return _parse_list(recs, idx, indent, path, lines)
    return _parse_map(recs, idx, indent, path, lines)


def load_yaml(text):
    raw = text.replace("\r\n", "\n").split("\n")
    recs = []
    i = 0
    while i < len(raw):
        line = _strip_comment(raw[i])
        if not line.strip():
            i += 1
            continue
        indent = len(line) - len(line.lstrip(" "))
        content = line.strip()
        lineno = i + 1
        marker = None
        m = re.search(r":\s*([|>])[+-]?\s*$", content)
        if m is None:
            m = re.match(r"^-[ ]*([|>])[+-]?\s*$", content)
        if m is not None:
            marker = m.group(1)
            body = []
            j = i + 1
            base = None
            while j < len(raw):
                nxt = raw[j]
                if not nxt.strip():
                    body.append("")
                    j += 1
                    continue
                ind = len(nxt) - len(nxt.lstrip(" "))
                if ind <= indent:
                    break
                if base is None:
                    base = ind
                body.append(nxt[base:] if ind >= base else nxt.lstrip(" "))
                j += 1
            while body and not body[-1].strip():
                body.pop()
            if marker == ">":
                block = " ".join(b.strip() for b in body if b.strip())
            else:
                block = "\n".join(body)
            recs.append(Rec(indent, content, lineno, block + "\n"))
            i = j
            continue
        recs.append(Rec(indent, content, lineno))
        i += 1

    lines = {}
    if not recs:
        return Doc({}, lines)
    data, _ = _parse_block(recs, 0, recs[0].indent, (), lines)
    if not isinstance(data, dict):
        raise WorkflowError("top level is not a mapping")
    return Doc(data, lines)


def validate_doc(doc):
    """Reject empty or wrongly typed workflow documents plainly."""
    data = doc.data
    if not data:
        raise WorkflowError("file is empty")
    if "on" in data:
        on = data["on"]
        if not isinstance(on, (str, list, dict)):
            raise WorkflowError("`on` must be a string, list or mapping")
        if isinstance(on, list) and not all(isinstance(item, str) for item in on):
            raise WorkflowError("`on` list must contain strings")
        if isinstance(on, dict):
            for event, node in on.items():
                if node is None:
                    continue
                if event == "schedule":
                    if not isinstance(node, list) or not node:
                        raise WorkflowError("`schedule` must be a non-empty list")
                    for entry in node:
                        if not isinstance(entry, dict):
                            raise WorkflowError("each schedule entry must be a mapping")
                        if "cron" in entry and not isinstance(entry["cron"], str):
                            raise WorkflowError("schedule `cron` must be a string")
                    continue
                if not isinstance(node, dict):
                    raise WorkflowError("a workflow event must be a mapping")
                for key in ("paths", "paths-ignore", "branches", "branches-ignore", "tags", "tags-ignore"):
                    if key in node:
                        value = node[key]
                        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                            raise WorkflowError("`%s` must be a list of strings" % key)
    if not isinstance(data.get("jobs"), dict) or not data["jobs"]:
        raise WorkflowError("`jobs` must be a non-empty mapping")
    for job in data["jobs"].values():
        if not isinstance(job, dict):
            raise WorkflowError("each job must be a mapping")
        if "defaults" in job and not isinstance(job["defaults"], dict):
            raise WorkflowError("job `defaults` must be a mapping")
        if "steps" in job:
            steps = job["steps"]
            if not isinstance(steps, list):
                raise WorkflowError("`steps` must be a list")
            for step in steps:
                if not isinstance(step, dict):
                    raise WorkflowError("each step must be a mapping")
                for key in ("run", "uses", "name", "id", "if", "working-directory"):
                    if key in step and not isinstance(step[key], str):
                        raise WorkflowError("step `%s` must be a string" % key)
                for holder in ("env", "with"):
                    if holder in step and not isinstance(step[holder], dict):
                        raise WorkflowError("step `%s` must be a mapping" % holder)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def steps_of(doc):
    """Yield (job_name, index, step, path) for every step of every job."""
    jobs = doc.data.get("jobs") or {}
    if not isinstance(jobs, dict):
        return
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        steps = job.get("steps") or []
        if not isinstance(steps, list):
            continue
        for index, step in enumerate(steps):
            if isinstance(step, dict):
                yield job_name, index, step, ("jobs", job_name, "steps", index)


def run_text(step):
    value = step.get("run")
    return value if isinstance(value, str) else ""


def step_text(doc, path):
    node = doc.data
    try:
        for key in path:
            node = node[key]
    except (KeyError, IndexError, TypeError):
        return ""
    return node if isinstance(node, str) else ""


def line_in_block(doc, path, needle):
    """Line inside a `run:` block that holds `needle`."""
    start = doc.line(path + ("#block",)) if (path + ("#block",)) in doc.lines else doc.line(path)
    block = step_text(doc, path)
    if not block:
        return doc.line(path)
    for offset, line in enumerate(block.split("\n")):
        if needle in line:
            return start + offset
    return start


def shell_tokens(text):
    try:
        return shlex.split(text, comments=True)
    except ValueError:
        return text.split()


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #


def check_p1(doc):
    """A check must match a marker, not exact content text."""
    out = []
    for _job, _index, step, spath in steps_of(doc):
        text = run_text(step)
        if "grep" not in text:
            continue
        tokens = shell_tokens(text)
        for i, token in enumerate(tokens):
            if token != "grep" and not token.endswith("/grep"):
                continue
            j = i + 1
            flags = set()
            pattern = None
            while j < len(tokens):
                tok = tokens[j]
                if tok in ("-e", "--regexp", "-f", "--file"):
                    pattern = tokens[j + 1] if j + 1 < len(tokens) else None
                    j += 2
                    continue
                if tok.startswith("-") and len(tok) > 1:
                    flags.update(tok[1:])
                    j += 1
                    continue
                pattern = tok
                break
            if pattern is None or "E" in flags or "P" in flags:
                continue
            if re.search(r"[\^\$\.\*\[\]\(\)\|\+\?\\]", pattern):
                continue
            if re.fullmatch(r"[A-Z0-9_ :\-]+", pattern):
                continue  # an all-caps marker is the fix, not the mistake
            if len(pattern.split()) >= 2 or ":" in pattern:
                out.append(
                    (
                        line_in_block(doc, spath, pattern),
                        "P1",
                        "the check greps for exact content text '%s'. Match a stable marker the "
                        "program prints, for example `START OK`." % pattern,
                    )
                )
    return out


def check_p2(doc):
    """Every action must be pinned to a full commit SHA."""
    out = []
    jobs = doc.data.get("jobs") or {}
    if isinstance(jobs, dict):
        for job_name, job in jobs.items():
            if isinstance(job, dict) and isinstance(job.get("uses"), str):
                out.extend(_p2_one(job["uses"], doc.line(("jobs", job_name, "uses"))))
    for _job, _index, step, spath in steps_of(doc):
        uses = step.get("uses")
        if isinstance(uses, str):
            out.extend(_p2_one(uses, doc.line(spath + ("uses",))))
    return out


def _p2_one(uses, line):
    value = uses.strip()
    # `./` is workspace-local and `$/` is same-repository at the running commit.
    # Both are already pinned to the commit that runs the workflow.
    if value.startswith(("./", "$/")) or value.startswith("docker://") or "${{" in value:
        return []
    if "@" not in value:
        return [(line, "P2", "action %s has no ref. Pin it to the full 40-character commit SHA." % value)]
    name, ref = value.rsplit("@", 1)
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return []
    return [
        (
            line,
            "P2",
            "action %s is pinned to '%s', which can move. Pin it to the full 40-character commit SHA."
            % (name, ref),
        )
    ]


# pip flags that take the next token as their value.
PIP_FLAGS_WITH_VALUE = {
    "-r", "--requirement", "-c", "--constraint", "-i", "--index-url", "--extra-index-url",
    "--retries", "--timeout", "--only-binary", "--platform", "--python-version",
    "--target", "-t", "--cache-dir", "-f", "--find-links", "-e", "--editable",
}
# Shell tokens that end the requirement list.
SHELL_STOP = {"|", "||", "&&", "&", ";", "tee", ">", ">>", "<", "-o", "-a"}


def check_p3(doc):
    """Every pip requirement must be pinned with ==."""
    out = []
    for _job, _index, step, spath in steps_of(doc):
        for raw in run_text(step).split("\n"):
            if "pip install" not in raw and "pip3 install" not in raw and "-m pip install" not in raw:
                continue
            tokens = shell_tokens(raw)
            if "install" not in tokens:
                continue
            rest = tokens[tokens.index("install") + 1:]
            k = 0
            while k < len(rest):
                tok = rest[k]
                if tok in SHELL_STOP or re.match(r"^\d*>&\d+$", tok) or re.match(r"^\d*>/", tok):
                    break
                if tok in PIP_FLAGS_WITH_VALUE:
                    k += 2
                    continue
                if tok.startswith("-") or re.match(r"^\d+$", tok):
                    k += 1
                    continue
                if tok == "\\" or tok.endswith("\\"):
                    k += 1
                    continue
                if tok.startswith(("http://", "https://", "git+", "file:")) or tok.startswith("."):
                    k += 1
                    continue
                if tok.startswith("$") or "{{" in tok or "==" in tok:
                    k += 1
                    continue
                line = line_in_block(doc, spath, tok)
                name = re.split(r"[<>=!~\[]", tok)[0]
                if re.search(r"[<>=!~]", tok):
                    out.append(
                        (
                            line,
                            "P3",
                            "pip requirement %s is not pinned with ==. Use %s==<version>." % (tok, name),
                        )
                    )
                else:
                    out.append(
                        (
                            line,
                            "P3",
                            "pip requirement %s has no version. Pin it as %s==<version>." % (tok, name),
                        )
                    )
                k += 1
    return out


SCRIPT_RE = re.compile(r"(?:^|[\s;&|(])(?:bash|sh|source)[ ]+([\w./\-]+\.sh)\b")
DOT_SH_RE = re.compile(r"(?:^|[\s;&|(])(\./[\w./\-]+\.sh)\b")


def check_p4(doc, root):
    """Every shell script a workflow runs must be mode 100755 in git."""
    out = []
    seen = set()
    root_real = os.path.realpath(root)
    for _job, _index, step, spath in steps_of(doc):
        text = run_text(step)
        for rel in SCRIPT_RE.findall(text) + DOT_SH_RE.findall(text):
            clean = rel[2:] if rel.startswith("./") else rel
            if clean in seen:
                continue
            seen.add(clean)
            line = line_in_block(doc, spath, rel)
            norm = os.path.normpath(clean)
            if clean.startswith("/") or norm == ".." or norm.startswith(".." + os.sep):
                out.append((line, "P4", "script path %s leaves the repository." % clean_text(clean)))
                continue
            full = os.path.join(root, norm)
            if os.path.islink(full):
                out.append(
                    (
                        line,
                        "P4",
                        "%s is a symbolic link; the workflow must run a regular file in the repository."
                        % clean_text(clean),
                    )
                )
                continue
            if not os.path.isfile(full):
                continue
            try:
                inside = os.path.commonpath([os.path.realpath(full), root_real]) == root_real
            except ValueError:
                inside = False
            if not inside:
                out.append((line, "P4", "script path %s leaves the repository." % clean_text(clean)))
                continue
            mode = git_mode(root, clean)
            if mode is None:
                out.append(
                    (
                        line,
                        "P4",
                        "%s is not tracked in git, so its executable mode cannot be checked."
                        % clean_text(clean),
                    )
                )
                continue
            if mode == "100755":
                continue
            out.append(
                (
                    line,
                    "P4",
                    "%s is mode %s in git but the workflow runs it. Set the executable bit: "
                    "`git update-index --chmod=+x %s`."
                    % (clean_text(clean), clean_text(mode), clean_text(clean)),
                )
            )
    return out


def git_mode(root, rel):
    try:
        result = subprocess.run(
            ["git", "-C", root, "ls-files", "-s", "--", rel],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkflowError("cannot read git file mode for %s" % clean_text(rel)) from exc
    if result.returncode != 0:
        raise WorkflowError("cannot read git file mode for %s" % clean_text(rel))
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 4 and (parts[3] == rel or parts[3].endswith("/" + rel)):
            return parts[0]
    return None


def check_p5(doc):
    """A later step that needs an earlier step must check that it ran."""
    out = []
    jobs = doc.data.get("jobs") or {}
    if not isinstance(jobs, dict):
        return out
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        steps = job.get("steps") or []
        if not isinstance(steps, list):
            continue
        ids = {}
        for index, step in enumerate(steps):
            if isinstance(step, dict) and isinstance(step.get("id"), str):
                step_id = step["id"]
                if step_id in ids:
                    out.append(
                        (
                            doc.line(("jobs", job_name, "steps", index)),
                            "P5",
                            "duplicate step id %s; give each step a unique id." % clean_text(step_id),
                        )
                    )
                    continue
                ids[step_id] = (index, step)
        for step_id, (index, step) in ids.items():
            condition = step.get("if")
            if not isinstance(condition, str) or "always()" in condition:
                continue
            for later_index in range(index + 1, len(steps)):
                later = steps[later_index]
                if not isinstance(later, dict):
                    continue
                parts = [run_text(later)]
                for holder in ("env", "with"):
                    node = later.get(holder)
                    if isinstance(node, dict):
                        parts.extend(str(v) for v in node.values())
                if "steps.%s." % step_id not in " ".join(parts):
                    continue
                own_if = later.get("if") if isinstance(later.get("if"), str) else ""
                if "always()" in own_if or "steps.%s.outcome" % step_id in own_if:
                    continue
                name = later.get("name") or later.get("uses") or "step %d" % (later_index + 1)
                out.append(
                    (
                        doc.line(("jobs", job_name, "steps", later_index)),
                        "P5",
                        "step '%s' reads steps.%s, but %s can be skipped (if: %s) and this step has "
                        "no guard. Add `if: always() && steps.%s.outcome == 'success'` or fail when "
                        "the result is empty." % (name, step_id, step_id, condition, step_id),
                    )
                )
                break
    return out


def test_dirs(root):
    """Directories below the root that hold Python test files."""
    found = set()
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "venv", ".venv", "__pycache__")]
        if os.path.abspath(base) == os.path.abspath(root):
            continue
        for name in files:
            if (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py"):
                found.add(os.path.relpath(base, root).replace(os.sep, "/"))
                break
    return sorted(found)


def _has_marker(path):
    return any(os.path.isfile(os.path.join(path, m)) for m in ("pyproject.toml", "setup.py", "setup.cfg"))


def _package_dirs(root, dirs):
    """The package folders that hold tests, when the root is not a package."""
    if _has_marker(root):
        return []
    out = set()
    for d in dirs:
        for candidate in (d, os.path.dirname(d)):
            if candidate and _has_marker(os.path.join(root, candidate)):
                out.add(candidate)
                break
    return sorted(out)


def check_p6(doc, root):
    """A test job must run where its package is importable."""
    out = []
    needs = _package_dirs(root, test_dirs(root))
    if not needs:
        return out
    jobs = doc.data.get("jobs") or {}
    if not isinstance(jobs, dict):
        return out
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        steps = job.get("steps") or []
        if not isinstance(steps, list):
            continue
        defaults = job.get("defaults")
        if isinstance(defaults, dict):
            run_defaults = defaults.get("run")
            if isinstance(run_defaults, dict) and isinstance(run_defaults.get("working-directory"), str):
                continue
        if any(isinstance(s, dict) and isinstance(s.get("working-directory"), str) for s in steps):
            continue
        text_all = "\n".join(run_text(s) for s in steps if isinstance(s, dict))
        if "PYTHONPATH" in text_all:
            continue
        if any(("pip install -e ./%s" % d in text_all) or ("pip install -e %s" % d in text_all) for d in needs):
            continue
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            text = run_text(step)
            if not _runs_tests(text) or _test_args(text):
                continue
            out.append(
                (
                    doc.line(("jobs", job_name, "steps", index)),
                    "P6",
                    "job '%s' runs the tests from the repo root, but the package lives in %s and "
                    "nothing puts it on the path. Add `working-directory: %s`." % (job_name, needs[0], needs[0]),
                )
            )
            break
    return out


def _runs_tests(text):
    return bool(
        re.search(r"(?:^|[\s;&|])pytest\b", text)
        or re.search(r"python3? -m (?:pytest|unittest)\b", text)
    )


def _test_args(text):
    tokens = shell_tokens(text)
    for i, tok in enumerate(tokens):
        if tok == "pytest" or tok.endswith("/pytest"):
            rest = tokens[i + 1:]
        elif tok == "-m" and i + 1 < len(tokens) and tokens[i + 1] in ("pytest", "unittest"):
            rest = tokens[i + 2:]
        else:
            continue
        for arg in rest:
            if arg.startswith("-"):
                continue
            if arg in ("discover", "2>&1", "|"):
                continue
            return True
    return False


def glob_match(pattern, path):
    pattern = pattern.strip()
    if pattern.startswith("./"):
        pattern = pattern[2:]
    if pattern.endswith("/**") and path == pattern[:-3]:
        return True
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.fullmatch("".join(out), path) is not None


def _checkout_prefixes(doc):
    """Folders that checkout steps write into, for example `working`."""
    found = []
    for _job, _index, step, _spath in steps_of(doc):
        uses = step.get("uses")
        with_node = step.get("with")
        if not isinstance(uses, str) or "checkout" not in uses:
            continue
        if isinstance(with_node, dict):
            path = with_node.get("path")
            if isinstance(path, str) and path.strip():
                found.append(path.strip().strip("/"))
    return found


def _step_workdir(doc, job_name, step):
    workdir = step.get("working-directory")
    if isinstance(workdir, str):
        return workdir.strip().strip("/")
    jobs = doc.data.get("jobs") or {}
    job = jobs.get(job_name) if isinstance(jobs, dict) else None
    defaults = job.get("defaults") if isinstance(job, dict) else None
    run_defaults = defaults.get("run") if isinstance(defaults, dict) else None
    if isinstance(run_defaults, dict) and isinstance(run_defaults.get("working-directory"), str):
        return run_defaults["working-directory"].strip().strip("/")
    return ""


def check_p7(doc, root):
    """A paths: filter must include the test files it gates."""
    out = []
    triggers = doc.data.get("on")
    if not isinstance(triggers, dict):
        return out
    patterns = []
    for event in ("push", "pull_request"):
        node = triggers.get(event)
        if isinstance(node, dict) and isinstance(node.get("paths"), list):
            patterns.extend(p for p in node["paths"] if isinstance(p, str))
    if not patterns:
        return out

    runs_tests = False
    targets = set()
    for job_name, _index, step, _spath in steps_of(doc):
        text = run_text(step)
        if not _runs_tests(text):
            continue
        runs_tests = True
        workdir = _step_workdir(doc, job_name, step)
        found = set()
        skip_next = False
        for token in shell_tokens(text):
            if skip_next:
                skip_next = False
                continue
            if token in ("-p", "--pattern", "-s", "--start-directory", "-k", "-t"):
                skip_next = True
                continue
            clean = token[2:] if token.startswith("./") else token
            if "*" in clean or "?" in clean:
                continue
            if "test" in clean and (clean.endswith(".py") or clean.endswith("/")):
                found.add(clean.rstrip("/"))
        for m in re.finditer(r"discover\s+-s\s+([\w./\-]+)", text):
            start_dir = m.group(1).rstrip("/")
            pat = re.search(r"-p\s+['\"]?([\w.*\-]+)['\"]?", text[m.end():])
            found.add(start_dir + "/" + pat.group(1) if pat else start_dir)
        for item in found:
            if workdir and not item.startswith(workdir + "/"):
                targets.add(workdir + "/" + item)
            else:
                targets.add(item)

    if not runs_tests:
        return out
    if not targets:
        targets = set(test_dirs(root))

    prefixes = _checkout_prefixes(doc)
    trimmed_targets = set()
    for target in targets:
        trimmed = target
        for prefix in prefixes:
            if trimmed.startswith(prefix + "/"):
                trimmed = trimmed[len(prefix) + 1:]
                break
        if trimmed:
            trimmed_targets.add(trimmed)
    targets = trimmed_targets
    if not targets:
        return out
    for target in sorted(targets):
        if any(glob_match(p, target) for p in patterns):
            continue
        out.append(
            (
                doc.line(("on",)),
                "P7",
                "paths filter does not include the tests this workflow runs (%s). Add '%s' or "
                "'%s/**' to paths." % (target, target, target.split("/")[0]),
            )
        )
        break
    return out


def _flag_true(value):
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def check_p8(doc):
    """A step that needs a token must fail when the token is empty."""
    out = []
    for _job, _index, step, spath in steps_of(doc):
        parts = [run_text(step)]
        for holder in ("env", "with"):
            node = step.get(holder)
            if isinstance(node, dict):
                parts.extend(str(v) for v in node.values())
        names = sorted(set(re.findall(r"secrets\.([A-Za-z0-9_]+)", " ".join(parts))))
        if not names:
            continue
        if _flag_true(step.get("continue-on-error")):
            out.append(
                (
                    doc.line(spath),
                    "P8",
                    "step continues on error while it needs %s. Remove `continue-on-error` so a "
                    "missing token fails the job." % ", ".join(names),
                )
            )
            continue
        text = run_text(step)
        for name in names:
            m = re.search(r"-z\s+\"?\$\{?%s\b" % re.escape(name), text)
            if not m:
                continue
            if re.search(r"\bexit\s+0\b", text[m.start():m.start() + 400]):
                out.append(
                    (
                        line_in_block(doc, spath, m.group(0)),
                        "P8",
                        "step exits 0 when %s is empty, so a missing token passes. Exit 1 when the "
                        "value is empty." % name,
                    )
                )
                break
    return out


# Paths that stand for a change which touches only workflow files.
WORKFLOW_CHANGE_PATHS = (".github/workflows/validate.yml", ".github/workflows/ci.yaml")


def _trigger_events(triggers):
    """Event names listed under `on:`, plus the node for each event."""
    if isinstance(triggers, list):
        return {e for e in triggers if isinstance(e, str)}, {}
    if isinstance(triggers, str):
        return {triggers}, {}
    if isinstance(triggers, dict):
        return set(triggers), triggers
    return set(), {}


def _matches_any(patterns, path):
    return any(isinstance(p, str) and not p.startswith("!") and glob_match(p, path) for p in patterns)


def starts_for_workflow_change(triggers, event):
    """True when a change that touches only a workflow file starts `event`."""
    events, config = _trigger_events(triggers)
    if event not in events:
        return False
    node = config.get(event)
    if not isinstance(node, dict):
        return True  # no filter: the event runs on every change
    paths = node.get("paths")
    if isinstance(paths, list) and paths:
        if not any(_matches_any(paths, path) for path in WORKFLOW_CHANGE_PATHS):
            return False
    ignored = node.get("paths-ignore")
    if isinstance(ignored, list) and ignored:
        if all(_matches_any(ignored, path) for path in WORKFLOW_CHANGE_PATHS):
            return False
    if event == "push":
        branches = node.get("branches")
        if isinstance(branches, list) and branches and not _matches_any(branches, "main"):
            return False
        unpushed = node.get("branches-ignore")
        if isinstance(unpushed, list) and unpushed and _matches_any(unpushed, "main"):
            return False
    return True


def check_p9(docs, repo_name):
    """A change that touches only workflow files must start a job.

    `docs` holds (relative path, output label, parsed doc) for every workflow
    file in the repo, because this rule needs all of them at once. Returns
    (label, line, rule, message) because a repo with no workflow file has no
    label of its own.
    """
    out = []
    if not docs:
        return [
            (
                "%s/.github/workflows/" % repo_name if repo_name else ".github/workflows/",
                1,
                "P9",
                "no workflow file exists, so a change that touches only .github/workflows/** "
                "starts no job on a pull request or on a direct push to main. Add "
                ".github/workflows/ci.yml with `on: [push, pull_request]` and a job that runs on it.",
            )
        ]
    for event, human in (("pull_request", "a pull request"), ("push", "a direct push to main")):
        if any(starts_for_workflow_change(doc.data.get("on"), event) for _rel, _label, doc in docs):
            continue
        listed = [d for d in docs if event in _trigger_events(d[2].data.get("on"))[0]]
        for rel, label, doc in (listed or docs[:1]):
            events = _trigger_events(doc.data.get("on"))[0]
            if event in events:
                what = "the %s trigger of %s is filtered out" % (event, rel)
                fix = "Add '.github/workflows/**' to its paths list, or remove the paths filter."
            else:
                what = "%s has no %s trigger" % (rel, event)
                fix = "Add `%s:` to its `on:` block." % event
            out.append(
                (
                    label,
                    doc.line(("on", event)),
                    "P9",
                    "a change that touches only .github/workflows/** starts no job on %s: %s. %s"
                    % (human, what, fix),
                )
            )
    return out


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #


def workflow_files(root):
    for rel in (".github", ".github/workflows"):
        path = os.path.join(root, *rel.split("/"))
        if os.path.islink(path):
            raise WorkflowError("%s is a symbolic link" % clean_label(rel))
    base = os.path.join(root, ".github", "workflows")
    if not os.path.isdir(base):
        return []
    try:
        names = sorted(os.listdir(base))
    except OSError as exc:
        raise WorkflowError(".github/workflows cannot be read") from exc
    return [os.path.join(base, n) for n in names if n.endswith((".yml", ".yaml"))]


def read_workflow_file(path, label):
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise WorkflowError("%s cannot be read" % label) from exc
    if stat.S_ISLNK(st.st_mode):
        raise WorkflowError("%s is a symbolic link" % label)
    if not stat.S_ISREG(st.st_mode):
        raise WorkflowError("%s is not a regular file" % label)
    if st.st_size > MAX_WORKFLOW_BYTES:
        raise WorkflowError("%s is too large (limit %d bytes)" % (label, MAX_WORKFLOW_BYTES))
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_WORKFLOW_BYTES + 1)
    except OSError as exc:
        raise WorkflowError("%s cannot be read" % label) from exc
    if len(raw) > MAX_WORKFLOW_BYTES:
        raise WorkflowError("%s is too large (limit %d bytes)" % (label, MAX_WORKFLOW_BYTES))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WorkflowError("%s is not valid UTF-8" % label) from exc


def check_repo(root, repo_name):
    findings = []
    docs = []
    for path in workflow_files(root):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        label = clean_label(("%s/%s" % (repo_name, rel)) if repo_name else rel)
        text = read_workflow_file(path, label)
        try:
            doc = load_yaml(text)
            validate_doc(doc)
        except WorkflowError as exc:
            raise WorkflowError("%s: %s" % (label, exc)) from exc
        docs.append((clean_label(rel), label, doc))
        for group in (
            check_p1(doc),
            check_p2(doc),
            check_p3(doc),
            check_p4(doc, root),
            check_p5(doc),
            check_p6(doc, root),
            check_p7(doc, root),
            check_p8(doc),
        ):
            for line, rule, message in group:
                findings.append((label, int(line), rule, clean_text(message)))
    for label, line, rule, message in check_p9(docs, repo_name):
        findings.append((clean_label(label), int(line), rule, clean_text(message)))
    unique, seen = [], set()
    for finding in findings:
        if finding in seen:
            continue
        seen.add(finding)
        unique.append(finding)
    unique.sort(key=lambda f: (f[0], f[1], f[2], f[3]))
    return unique


class PlainArgumentParser(argparse.ArgumentParser):
    """Print one plain usage line for bad arguments."""

    def error(self, message):
        print("Error: usage: check_workflows.py <repo-checkout> [--repo-name owner/name]", file=sys.stderr)
        raise SystemExit(2)


def main(argv=None):
    parser = PlainArgumentParser(description="Check GitHub workflows for CI mistakes.")
    parser.add_argument("repo", help="path to a repository checkout")
    parser.add_argument("--repo-name", default="", help="output prefix, for example owner/name")
    args = parser.parse_args(argv)
    if args.repo_name and not REPO_NAME_RE.match(args.repo_name):
        print("Error: --repo-name must be owner/name", file=sys.stderr)
        return 2
    root = os.path.abspath(args.repo)
    if not os.path.isdir(root):
        print("Error: repository path is not a directory", file=sys.stderr)
        return 1
    repo_name = args.repo_name or os.path.basename(os.path.normpath(root))
    try:
        findings = check_repo(root, repo_name)
    except WorkflowError as exc:
        print("Error: %s" % clean_text(exc), file=sys.stderr)
        return 1
    for label, line, rule, message in findings:
        print("%s:%d: %s %s" % (label, line, rule, message))
    print("%d findings" % len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
