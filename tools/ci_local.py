"""Run ci.yml's python and web jobs locally, in ci.yml's order: the one pre-push command.

    python -m tools.ci_local            # from the repo root

WHY IT EXISTS (ruled 2026-09-26). "Verify with the command CI runs" was breached twice:
`npx vitest run` passed where CI's `pnpm test` failed, and a unit ran tsc, `pnpm test` and
pytest but never `assert-casts`, so `main` went red on three double casts in a test file.
Both times a ritual line listing CI's steps had lost to a step someone added. So the list
lives here, once, as MIRROR: every step of ci.yml's `python` and `web` jobs, in order, each
either run, skipped with its reason, or a toolchain setup step. tests/test_ci_local.py
fails the moment ci.yml and MIRROR differ -- a step added, removed, renamed, reordered,
edited, or given a key this file does not model (if, env, shell, working-directory,
continue-on-error, a matrix) -- so a change to either job is a red test until this file
says what to do about it.

HOW IT RUNS a step: its `run:` text, verbatim, under `bash -e`, in the job's working
directory -- the shell ci.yml's steps get on ubuntu-latest (the step log reads
`shell: /usr/bin/bash -e {0}`) -- with GITHUB_WORKSPACE set to the repo, as the runner sets
it: every step sources `.github/stop-commands.sh` from there first (Corey, 2026-12-21), and
locally its two lines print to the terminal and stop nothing. The repo's `.venv` comes first
on the steps' PATH, so every python, pip and pytest a step calls is the `.venv`'s, and the
versions this command names are the ones its tests ran on (Corey, 2026-12-23). It refuses
to run without one; README's Quickstart builds it. Not cmd.exe: under cmd a multi-line `run: |` block runs its
first line only and reports success (adversarial review, 2026-09-26). On Windows the bash
is Git's; the command refuses rather than fall back to another shell. The two jobs are
independent, as in CI: a failing step ends its own job and the other job still runs. The
exit code is 0 only when every run step passed. ci.yml keeps its separate steps, so its
log stays readable step by step.

WHAT IT DOES NOT MIRROR, each declared below with its reason:
  - the `Install dependencies` steps. They provision a fresh runner. Here the python job's
    environment is the `.venv`, installed by README's Quickstart with the same two lines,
    and `pnpm install --frozen-lockfile` would rewrite web/node_modules under a working
    session. `pnpm test` still runs pnpm's own dependency-status check, which is what the
    first breach turned on.
  - the toolchain setup steps (`uses:`). Locally the developer's node and the `.venv`'s
    python run instead. What they run is compared with ci's and a difference is warned,
    below; nothing else about the toolchain (pnpm's version, the caches) is compared.
  - the `actionlint` job. It downloads a pinned, checksum-verified Linux binary and lints
    the workflows; it stays CI-only.
So a local green is ci.yml's commands passing on this machine's toolchain and working
tree, not a copy of CI's runner.

WHAT IT SAYS ABOUT THAT, as warnings that never change the exit code (ruled 2026-09-26):
  - when the local node or python differs from the version ci.yml pins, compared at the
    pin's own precision -- node-version "22" names a major, python-version "3.12.16" an
    exact patch (Corey, 2026-12-21) -- read through the same bash the steps run in, so it
    is the node and python the steps will actually get;
  - when a package the python job's requirement file pins (its `-r` followed), or pip at
    the version its install line pins, is off its pin or not installed, read through that
    bash too (Corey, 2026-12-23). Names compare in PEP 503 form, and a distribution outside
    the pins goes unnamed: colorama, which pytest requires on Windows alone, among them;
  - when the stdlib's SQLite differs from RUNNER_SQLITE, the runner's, which
    tests/test_pins.py asserts on every ci run. A CPython build carries its own SQLite apart
    from its patch number, and tests/hrana_fake.py and every local-branch test run on the
    stdlib's copy (Corey, 2026-12-23);
  - when web/.next/types exists. web/tsconfig.json includes `.next/types/**/*.ts`, gitignored
    build output that declares globals (PageProps, LayoutProps); local tsc reads it and
    CI's fresh checkout has none, so a page leaning on it passes here and fails there.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Union

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"

# The runner's stdlib SQLite. The toolcache's CPython links the image's libsqlite3: the image
# ubuntu26/20261214.36 lists sqlite3 3.46.1 (libsqlite3-dev 3.46.1-9ubuntu0.5), and ci
# 51518189983 on a11fdf4, the pins' first run, measured it. tests/test_pins.py asserts it on
# every ci run, so an image that moves it turns ci red until this records the new one.
RUNNER_SQLITE = "3.46.1"


@dataclass(frozen=True)
class Step:
    """A run step this command runs."""

    job: str  # the ci.yml job key
    name: str  # the ci.yml step name
    run: str  # the ci.yml run text, verbatim
    cwd: str  # the job's working directory, relative to the repo root ("." for the root)


@dataclass(frozen=True)
class Skip:
    """A run step this command does not run. Keyed on its run text too, so a skip cannot
    outlive the content it excuses."""

    job: str
    name: str
    run: str
    reason: str


@dataclass(frozen=True)
class Setup:
    """A `uses:` step: toolchain or checkout, never run here."""

    job: str
    uses: str
    inputs: tuple[tuple[str, str], ...]  # the step's `with:`, as sorted (key, value) pairs
    reason: str


Entry = Union[Step, Skip, Setup]

_SETUP = "installs a toolchain on a fresh runner; locally the developer's runs, its version not compared"
_SETUP_WARNED = (
    "installs a toolchain on a fresh runner; locally the developer's runs, and a version off this pin "
    "is warned (limits), never failed"
)
_CHECKOUT = "checks the commit out on a fresh runner; locally the working tree is what runs"
_INSTALL = "provisions a fresh runner; would rewrite the developer's environment mid-session"

# The line each ci.yml step that runs psephos's code opens with (Corey, 2026-12-21).
STOP = 'source "$GITHUB_WORKSPACE/.github/stop-commands.sh"\n'

# Every step of ci.yml's python and web jobs, in ci.yml's order.
MIRROR: tuple[Entry, ...] = (
    Setup("python", "actions/checkout@v4", (), _CHECKOUT),
    Setup("python", "actions/setup-python@v5", (("python-version", "3.12.16"),), _SETUP_WARNED),
    Skip("python", "Install dependencies",
         "python -m pip install pip==26.3.1\npip install -r requirements-dev.txt", _INSTALL),
    Step("python", "pytest", STOP + "python -m pytest -q", "."),
    Setup("web", "actions/checkout@v4", (), _CHECKOUT),
    Setup("web", "pnpm/action-setup@v4", (("package_json_file", "web/package.json"),), _SETUP),
    Setup("web", "actions/setup-node@v4",
          (("cache", "pnpm"), ("cache-dependency-path", "web/pnpm-lock.yaml"), ("node-version", "22")),
          _SETUP_WARNED),
    Skip("web", "Install dependencies", "pnpm install --frozen-lockfile", _INSTALL),
    Step("web", "vitest", STOP + "pnpm test", "web"),
    Step("web", "tsc", STOP + "npx tsc --noEmit", "web"),
    Step("web", "assert-casts", STOP + "node scripts/assert-casts.mjs", "web"),
    Step("web", "assert-gates (expiry)", STOP + "node scripts/assert-gates.mjs --expiry-only", "web"),
)

STEPS: tuple[Step, ...] = tuple(e for e in MIRROR if isinstance(e, Step))

# ci.yml jobs this command does not mirror at all -> why.
CI_ONLY_JOBS: dict[str, str] = {
    "actionlint": "downloads a pinned, checksum-verified Linux binary; lints the workflows in CI only",
}


def run_steps(steps: tuple[Step, ...], execute: Callable[[Step], int]) -> list[tuple[Step, int | None]]:
    """Run each job's steps in order; a failing step ends its job, as in CI.

    Returns every step with its exit code, or None for a step its job never reached.
    """
    results: list[tuple[Step, int | None]] = []
    failed_jobs: set[str] = set()
    for step in steps:
        if step.job in failed_jobs:
            results.append((step, None))
            continue
        code = execute(step)
        results.append((step, code))
        if code != 0:
            failed_jobs.add(step.job)
    return results


def bash() -> str:
    """The bash to run steps under, or a refusal. Never cmd.exe, and never WSL's bash, which
    would run the steps against a different filesystem and toolchain."""
    path = shutil.which("bash")
    if path is None:
        raise SystemExit("ci_local: no bash on PATH. ci.yml's steps run under `bash -e`; install Git for Windows' bash.")
    if "system32" in path.lower():
        raise SystemExit(f"ci_local: the bash on PATH is WSL's ({path}). Put Git's bash first on PATH.")
    return path


def venv_scripts(venv: Path = VENV) -> Path:
    """The directory a venv keeps its python, pip and pytest in."""
    return venv / ("Scripts" if os.name == "nt" else "bin")


def require_venv(venv: Path | None = None) -> Path:
    """The `.venv`'s scripts directory, or a refusal: the steps run on its python and nowhere
    else (Corey, 2026-12-23). `venv` is the repo's own by default."""
    venv = VENV if venv is None else venv
    scripts = venv_scripts(venv)
    if not (scripts / ("python.exe" if os.name == "nt" else "python")).is_file():
        raise SystemExit(
            f"ci_local: no venv at {venv}. Its steps run on the repo's .venv; build it as README's "
            f"Quickstart says, on CPython {pinned('python')} with ci.yml's two install lines.")
    return scripts


def step_env(scripts: Path | None = None, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The env a step runs in: GITHUB_WORKSPACE at the repo, as the runner sets it, and
    `scripts` first on PATH."""
    env = dict(os.environ if base is None else base)
    env["GITHUB_WORKSPACE"] = ROOT.as_posix()
    if scripts is not None:
        env["PATH"] = str(scripts) + os.pathsep + env.get("PATH", "")
    return env


def execute(step: Step, shell: str | None = None, env: Mapping[str, str] | None = None) -> int:
    print(f"\n=== {step.job} :: {step.name}   ({step.cwd}) $ {step.run}", flush=True)
    t0 = time.monotonic()
    code = subprocess.run([shell or bash(), "-e", "-c", step.run], cwd=ROOT / step.cwd,
                          env=step_env() if env is None else dict(env)).returncode
    print(f"=== {step.name}: exit {code} in {time.monotonic() - t0:.1f}s", flush=True)
    return code


def _install_line(pattern: str) -> str:
    """The first group of `pattern` on a line of the python job's install step, in MIRROR."""
    for entry in MIRROR:
        if isinstance(entry, Skip) and entry.job == "python":
            found = re.search(pattern, entry.run, re.MULTILINE)
            if found:
                return found.group(1)
    raise KeyError(pattern)


def pinned(tool: str) -> str:
    """The version ci.yml pins for `node` or `python`, read off MIRROR's setup steps, or for
    `pip`, off the python job's install line (Corey, 2026-12-23)."""
    if tool == "pip":
        return _install_line(r"^python -m pip install pip==(\S+)$")
    key = {"node": "node-version", "python": "python-version"}[tool]
    for entry in MIRROR:
        if isinstance(entry, Setup):
            for k, v in entry.inputs:
                if k == key:
                    return v
    raise KeyError(key)


def requirements_file() -> Path:
    """The requirement file the python job installs, off its install line in MIRROR."""
    return ROOT / _install_line(r"^pip install -r (\S+)$")


# Every pin is `name==version`, held so by tests/test_pins.py; `# via X` names its parent.
_PIN = re.compile(r"(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[0-9][0-9A-Za-z.]*)")
_VIA = re.compile(r"#\s*via\s+(?P<parent>[A-Za-z0-9][A-Za-z0-9._-]*)")


def canonical(name: str) -> str:
    """A distribution name in PEP 503 form: freeze writes RapidFuzz, metadata rapidfuzz."""
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_lines(path: Path) -> list[tuple[str, str]]:
    """(requirement text, its trailing comment) for each line that isn't blank or a comment."""
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        text, _, comment = raw.partition("#")
        if text.strip():
            out.append((text.strip(), comment.strip()))
    return out


def read_pins(path: Path) -> dict[str, dict]:
    """Every pin `path` reaches, its `-r` includes followed: canonical name -> {name, version,
    via, file}. A line that isn't `name==version` raises, naming it."""
    pins: dict[str, dict] = {}
    for text, comment in requirement_lines(path):
        if text.startswith("-r "):
            for key, pin in read_pins(path.parent / text[3:].strip()).items():
                if key in pins:
                    raise ValueError(f"{key} is pinned twice ({pins[key]['file']}, {pin['file']})")
                pins[key] = pin
            continue
        m = _PIN.fullmatch(text)
        if m is None:
            raise ValueError(f"{path.name}: {text!r} is no exact pin")
        key = canonical(m["name"])
        if key in pins:
            raise ValueError(f"{key} is pinned twice ({pins[key]['file']}, {path.name})")
        via = _VIA.search("#" + comment) if comment else None
        pins[key] = {"name": m["name"], "version": m["version"], "file": path.name,
                     "via": canonical(via["parent"]) if via else None}
    return pins


# Fed on stdin to the python the steps get: its distributions in sys.path order, and the
# SQLite its stdlib links.
PROBE = """\
import importlib.metadata as md, json, sqlite3
print(json.dumps({"sqlite": sqlite3.sqlite_version,
                  "distributions": [[d.metadata["Name"], d.version] for d in md.distributions()]}))
"""


def parse_probe(out: str) -> dict | None:
    """PROBE's output, or None where it printed something else."""
    try:
        probe = json.loads(out)
        return {"sqlite": str(probe["sqlite"]),
                "distributions": [(name, str(version)) for name, version in probe["distributions"]]}
    except (ValueError, KeyError, TypeError):
        return None


def parse_installed(distributions: list[tuple[str | None, str]]) -> dict[str, str]:
    """Canonical name -> version. Of two copies of a distribution, the first in sys.path order
    is the one an import finds, and is kept."""
    out: dict[str, str] = {}
    for name, version in distributions:
        if name:
            out.setdefault(canonical(name), version)
    return out


def package_warnings(pins: dict[str, dict], installed: dict[str, str],
                     pip_pin: str | None) -> list[str]:
    """A warning for each pin, and pip where its pin was read, that is off its version or not
    installed."""
    wanted = [(pin["name"], pin["version"], pin["file"]) for pin in pins.values()]
    if pip_pin is not None:
        wanted.append(("pip", pip_pin, "ci.yml"))
    out = []
    for name, version, source in wanted:
        have = installed.get(canonical(name))
        if have is None:
            out.append(f"WARNING: {name} is not installed locally; {source} pins {name} {version}.")
        elif have != version:
            out.append(f"WARNING: local {name} is {have}; {source} pins {name} {version}.")
    return out


def sqlite_warning(local: str | None, runner: str = RUNNER_SQLITE) -> str | None:
    """A warning when the stdlib's SQLite here differs from the runner's."""
    if local == runner:
        return None
    return (
        f"WARNING: the local stdlib's SQLite is {local or 'unread'}; ci's runner has {runner} "
        f"(RUNNER_SQLITE). tests/hrana_fake.py and every local-branch test run on the stdlib's."
    )


def installed_warnings(probe: dict | None, path: Path | None = None) -> list[str]:
    """What the steps' python holds against the pins, pip's pin and RUNNER_SQLITE. `path` is the
    requirement file, the python job's own by default. A pin or a file it can't read is warned,
    never raised, so the steps still run (ruled 2026-09-26)."""
    if probe is None:
        return ["WARNING: could not read the local packages or SQLite; ci.yml pins every package "
                f"the python job installs and pip with them, and its runner has SQLite {RUNNER_SQLITE}."]
    out: list[str] = []
    try:
        pins = read_pins(requirements_file() if path is None else path)
    except (OSError, ValueError, KeyError) as exc:
        out.append(f"WARNING: could not read the pins ({exc}); no pinned package is compared.")
        pins = {}
    try:
        pip_pin: str | None = pinned("pip")
    except KeyError:
        out.append("WARNING: could not read pip's pin off ci.yml's install line; pip is not compared.")
        pip_pin = None
    out.extend(package_warnings(pins, parse_installed(probe["distributions"]), pip_pin))
    warning = sqlite_warning(probe["sqlite"])
    if warning:
        out.append(warning)
    return out


def version_warning(tool: str, pin: str, local: str | None) -> str | None:
    """A warning when `local` (a `--version` line) differs from `pin` at the pin's precision."""
    found = re.search(r"\d+(?:\.\d+)*", local or "")
    if found is None:
        return f"WARNING: could not read the local {tool} version; ci.yml pins {tool} {pin}"
    parts = pin.split(".")
    have = found.group(0).split(".")[: len(parts)]
    if have == parts:
        return None
    return (
        f"WARNING: local {tool} is {found.group(0)}; ci.yml pins {tool} {pin}. "
        f"A green here is on {tool} {'.'.join(have)}, not CI's."
    )


def next_types_warning(root: Path = ROOT) -> str | None:
    """A warning when web/.next/types exists: local tsc reads it, CI's checkout has none."""
    if (root / "web" / ".next" / "types").is_dir():
        return (
            "WARNING: web/.next/types exists. web/tsconfig.json includes it, so local tsc reads "
            "this gitignored build output (global PageProps, LayoutProps) and CI's does not."
        )
    return None


def limits(shell: str, env: Mapping[str, str]) -> list[str]:
    """Where this run differs from CI's runner, as printable warnings, read through the shell
    and env the steps run in."""
    out = []
    for tool, cmd in (("node", "node --version"), ("python", "python --version")):
        try:
            local = subprocess.run([shell, "-c", cmd], cwd=ROOT, env=dict(env),
                                   capture_output=True, text=True).stdout
        except OSError:
            local = None
        warning = version_warning(tool, pinned(tool), local)
        if warning:
            out.append(warning)
    try:
        probe = parse_probe(subprocess.run([shell, "-c", "python -"], input=PROBE, cwd=ROOT,
                                           env=dict(env), capture_output=True, text=True).stdout)
    except OSError:
        probe = None
    out.extend(installed_warnings(probe))
    warning = next_types_warning()
    if warning:
        out.append(warning)
    return out


def report(results: list[tuple[Step, int | None]], warnings: list[str]) -> int:
    """Print the summary and return the exit code, which the warnings never change."""
    print("\nci_local summary (ci.yml's python and web jobs; actionlint is CI-only)")
    for step, code in results:
        verdict = "not reached" if code is None else ("ok" if code == 0 else f"FAILED (exit {code})")
        print(f"  {step.job:<7} {step.name:<24} {verdict}")
    for warning in warnings:
        print(f"  {warning}")
    ok = all(code == 0 for _, code in results)
    print("\nOK" if ok else "\nFAILED")
    return 0 if ok else 1


def main() -> int:
    shell = bash()
    env = step_env(require_venv())
    warnings = limits(shell, env)
    for warning in warnings:
        print(warning, flush=True)
    results = run_steps(STEPS, lambda step: execute(step, shell, env))
    return report(results, warnings)


if __name__ == "__main__":
    sys.exit(main())
