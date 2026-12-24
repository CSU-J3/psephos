"""Every workflow step that runs psephos's code runs inside ::stop-commands:: (Corey, 2026-12-21).

The runner reads a line of a step's output as a workflow command when it opens with `::`
after leading whitespace, and its legacy parser when the line holds `##[` anywhere, so server
text psephos prints can reach the runner past any escape. `.github/stop-commands.sh` turns
every command off with a token made fresh each run and resumes them in an EXIT trap. This
reads every workflow, collect.yml, audit.yml, dom-checks.yml and ci.yml among them, and finds
that file sourced first on every run step that calls psephos, then runs it under bash: a step
that dies still resumes, and a cancelled one leaves without resuming.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = REPO / ".github" / "workflows"
RULED = {"collect.yml", "audit.yml", "dom-checks.yml", "ci.yml"}
STOP = 'source "$GITHUB_WORKSPACE/.github/stop-commands.sh"'

# What a run step may do with no stop around it: provision the runner. Each is a whole
# command line, so a psephos call can't ride on one.
TOOLCHAIN = [re.compile(p) for p in (
    r"python3? -m pip install( pip==[0-9][0-9.]*| -r requirements(-dev)?\.txt)",
    r"pip install -r requirements(-dev)?\.txt",
    r"pnpm install --frozen-lockfile",
    r'npm --prefix "\$RUNNER_TEMP/pw" install "playwright-core@\$\{PLAYWRIGHT_VERSION\}"',
    r'node "\$RUNNER_TEMP/pw/node_modules/playwright-core/cli\.js" install --only-shell chromium',
)]
# Past those, a step runs psephos's code, or might, when it names an interpreter or a package
# runner, or a directory of the repo's code. It fails closed: a new call form needs the stop.
RUNS_CODE = re.compile(r"\b(?:python[0-9.]*|node|npx|pnpm|npm|pytest|vitest|tsc)\b"
                       r"|(?:^|[\s\"'=(])(?:\./)?(?:tools|scripts|collectors|export|web)/")


def _commands(run: str) -> list[str]:
    return [ln.strip() for ln in run.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def needs_stop(run: str) -> bool:
    rest = [c for c in _commands(run) if not any(t.fullmatch(c) for t in TOOLCHAIN)]
    return any(RUNS_CODE.search(c) for c in rest)


def _run_steps():
    for path in sorted(WORKFLOW_DIR.glob("*.y*ml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for spec in doc["jobs"].values():
            for step in spec.get("steps", []):
                if "run" in step:
                    yield path.name, step


def _bash() -> str | None:
    b = shutil.which("bash")
    if not b or "system32" in b.lower():      # the WSL launcher is not a POSIX bash here
        return None
    return b


def _run(script: str) -> subprocess.CompletedProcess:
    return subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-c", script],
                          env={"GITHUB_WORKSPACE": REPO.as_posix(), "PATH": os.environ["PATH"]},
                          capture_output=True, text=True, timeout=30)


def test_every_ruled_workflow_is_read():
    assert RULED <= {p.name for p in WORKFLOW_DIR.glob("*.y*ml")}


def test_the_rule_tells_psephos_from_the_toolchain():
    for cmd in ("python -m collectors.litigation", "python -m tools.collect_verdict",
                'python3 "$GITHUB_WORKSPACE/tools/scrub_issue_body.py" issue-body.md',
                "python -m scripts.write_heartbeat", "python -m pytest -q", "pnpm build",
                'nohup pnpm start > "$RUNNER_TEMP/server.log" 2>&1 &', "pnpm test",
                'node scripts/assert-gates.mjs "$ORIGIN"', "npx tsc --noEmit",
                # forms no workflow uses today, each of which runs psephos's code
                "python3 tools/scrub_issue_body.py body.md", "python -u -m collectors.state",
                "python3.12 -m tools.coverage_audit", "pnpm run build", "pnpm -C web build",
                "npx vitest run", "node ./scripts/assert-gates.mjs", "node web/scripts/x.mjs",
                "npm test", "python3 -c 'import db'", "bash scripts/x.sh"):
        assert needs_stop(cmd), cmd
    for cmd in ("python -m pip install pip==26.3.1", "pip install -r requirements.txt",
                "pip install -r requirements-dev.txt", "pnpm install --frozen-lockfile",
                'node "$RUNNER_TEMP/pw/node_modules/playwright-core/cli.js" install --only-shell chromium',
                'curl -fsS --retry 30 -o /dev/null "${ORIGIN}${route}"',
                '"$RUNNER_TEMP/actionlint" -color .github/workflows/*.yml',
                'echo "RUN_STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$GITHUB_ENV"',
                "# python -m tools.coverage_audit, in a comment"):
        assert not needs_stop(cmd), cmd
    # A toolchain line is set aside whole, never as a prefix a call could follow.
    assert needs_stop("pnpm install --frozen-lockfile && pnpm build")
    assert needs_stop("python -m pip install pip==26.3.1 && python -m tools.x")
    # pip's pin is the one pip line set aside: the floating upgrade it replaced calls python.
    assert needs_stop("python -m pip install --upgrade pip")


def test_every_run_step_that_calls_psephos_opens_inside_the_stop():
    wrapped: dict[str, list[str]] = {}
    for wf, step in _run_steps():
        run, name = step["run"], step.get("name")
        if not needs_stop(run):
            continue
        assert _commands(run)[0] == STOP, (wf, name)
        assert run.count(STOP) == 1, (wf, name)
        # A trap of the step's own would replace the helper's.
        assert not any(re.search(r"\btrap\b", c) for c in _commands(run)), (wf, name)
        wrapped.setdefault(wf, []).append(name)
    assert RULED <= set(wrapped), wrapped


def test_the_stop_is_sourced_only_where_psephos_runs():
    for wf, step in _run_steps():
        assert (STOP in step["run"]) == needs_stop(step["run"]), (wf, step.get("name"))


needs_bash = pytest.mark.skipif(_bash() is None, reason="no POSIX bash on this machine")


@needs_bash
@pytest.mark.parametrize("ending, code", [("exit 0", 0), ("exit 3", 3), ("false", 1)])
def test_a_step_stops_the_commands_and_resumes_them_on_any_exit_of_its_own(ending, code):
    script = f'{STOP}\necho "::error::planted by a server"\n{ending}\necho "after the end"\n'
    tokens = []
    for _ in range(2):
        done = _run(script)
        assert done.returncode == code, done.stdout + done.stderr
        first, *body, last = done.stdout.rstrip("\n").split("\n")
        token = first.removeprefix("::stop-commands::")
        assert re.fullmatch(r"[0-9a-f]{32}", token), first
        assert body == ["::error::planted by a server"] and last == f"::{token}::"
        tokens.append(token)
    assert tokens[0] != tokens[1]                    # fresh each run


@needs_bash
def test_a_line_on_stderr_just_before_exit_comes_ahead_of_the_resume():
    """The runner reads stdout and stderr on separate readers, so the helper puts the step on
    one stream (Corey, 2026-12-21): a traceback's last line, written to stderr as the step
    dies, reaches the runner inside the stop, and nothing is left on stderr to race it."""
    done = _run(f'{STOP}\necho "out first"\necho "::error::planted on stderr" >&2\nexit 3\n')
    assert done.returncode == 3, done.stdout + done.stderr
    first, *body, last = done.stdout.rstrip("\n").split("\n")
    token = first.removeprefix("::stop-commands::")
    assert re.fullmatch(r"[0-9a-f]{32}", token), first
    assert body == ["out first", "::error::planted on stderr"] and last == f"::{token}::"
    assert done.stderr == ""


@needs_bash
@pytest.mark.parametrize("signal, code", [("TERM", 143), ("INT", 130)])
def test_a_cancelled_step_leaves_without_resuming(signal, code):
    """The runner cancels a step by signalling bash alone while its children may still write;
    the stop holds through what they print, and the next step's command state is fresh."""
    done = _run(f'{STOP}\necho "::error::planted by a server"\nkill -{signal} $$\necho "after"\n')
    assert done.returncode == code, done.stdout + done.stderr
    first, *rest = done.stdout.rstrip("\n").split("\n")
    assert re.fullmatch(r"::stop-commands::[0-9a-f]{32}", first), first
    assert rest == ["::error::planted by a server"]
