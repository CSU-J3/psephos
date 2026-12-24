"""The runners and the workstation run the same versions (Corey, 2026-12-21).

setup-python names one exact 3.12 patch in all four workflows, every package the lanes
install is pinned exact at the version ci ran on 4c24cd7 (ci 50871727639), its dependencies
included, and pip is pinned at one version in ci, collect and audit (Corey, 2026-12-23). These
read the requirement files and the workflows as text. The set's closure is read off each
pinned package's own metadata, as installed, with markers evaluated as the runner's Linux.

On ci the run itself is the measurement: the CPython it set up, every package at its pin, and
the stdlib's SQLite. A CPython build carries its own SQLite apart from its patch number, and
tests/hrana_fake.py and every local-branch test run on the stdlib's copy (Corey, 2026-12-23).
RUNNER_SQLITE records the runner's: the toolcache's CPython links the image's libsqlite3, and
the image ubuntu26/20261214.36 lists sqlite3 3.46.1 (libsqlite3-dev 3.46.1-9ubuntu0.5).
"""
from __future__ import annotations

import importlib.metadata as md
import os
import platform
import re
import sqlite3
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

REPO = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = REPO / ".github" / "workflows"
RULED = ("audit.yml", "ci.yml", "collect.yml", "dom-checks.yml")
PIP_LANES = ("audit.yml", "ci.yml", "collect.yml")

RUNNER_SQLITE = "3.46.1"

ON_CI = os.environ.get("GITHUB_ACTIONS") == "true"
on_ci = pytest.mark.skipif(not ON_CI, reason="the runner's own install is read on ci only")

_PIN = re.compile(r"(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[0-9][0-9A-Za-z.]*)")
_VIA = re.compile(r"#\s*via\s+(?P<parent>[A-Za-z0-9][A-Za-z0-9._-]*)")
# A call to an interpreter or its tools in a run line: python, python3, python3.12, pip, pip3,
# pytest, bare or quoted or after a path. `set -o pipefail` isn't one.
_PYTHON_CALL = re.compile(r"""(?:^|[\s;&|(="'`/])(?:python[0-9.]*|pip[0-9.]*|pytest)(?=[\s"'`)]|$)""")
# An install line, read with its whitespace collapsed.
_PIP_INSTALL = re.compile(r"\bpip[0-9.]*\s+install\b")
SETUP_KEYS = {"uses", "with", "id", "name"}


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


# The runner's Linux, for the markers in each package's Requires-Dist. A package's own extras
# are off unless a pin asks for them (`urllib3[socks]`), and then each one asked is read.
LINUX = {"os_name": "posix", "sys_platform": "linux", "platform_system": "Linux",
         "platform_machine": "x86_64", "implementation_name": "cpython",
         "platform_python_implementation": "CPython", "python_version": "3.12"}


def demanded(requires: list[str] | None, python_full: str, platform_env: dict = LINUX,
             extras: frozenset[str] = frozenset()) -> dict[str, set[str]]:
    """The distributions a package's Requires-Dist demands on the runner, each with the extras
    it asks of them. `extras` are the package's own extras some pin asked for."""
    out: dict[str, set[str]] = {}
    for extra in ("", *sorted(extras)):
        env = {**platform_env, "python_full_version": python_full, "extra": extra}
        for line in requires or []:
            req = Requirement(line)
            if req.marker is None or req.marker.evaluate(env):
                out.setdefault(canonical(req.name), set()).update(req.extras)
    return out


def closure_problems(pins: dict[str, dict], requires_of, python_full: str) -> list[str]:
    """What is wrong with the set's closure: a dependency some pin demands that isn't pinned,
    and a `# via X` that X doesn't demand. `requires_of(key)` is the Requires-Dist of the
    distribution installed at its pin, or None where it isn't installed at its pin, and
    those are skipped: the workstation reads the few it holds at their pins, ci all of them."""
    reqs = {key: requires_of(key) for key in pins}
    asked: dict[str, set[str]] = {key: set() for key in pins}
    changed = True
    while changed:  # the extras each pin is asked for, to a fixed point
        changed = False
        for key, req in reqs.items():
            if req is None:
                continue
            for dep, extras in demanded(req, python_full, extras=frozenset(asked[key])).items():
                if dep in asked and not extras <= asked[dep]:
                    asked[dep] |= extras
                    changed = True
    out = []
    for key, req in sorted(reqs.items()):
        if req is None:
            continue
        deps = demanded(req, python_full, extras=frozenset(asked[key]))
        for dep in sorted(set(deps) - set(pins)):
            out.append(f"{pins[key]['name']} {pins[key]['version']} demands {dep}, which no line pins")
    for key, pin in sorted(pins.items()):
        parent = pin["via"]
        if parent is None:
            continue
        if parent not in pins:
            out.append(f"{pin['name']} is marked via {parent}, which no line pins")
        elif reqs[parent] is not None and key not in demanded(
                reqs[parent], python_full, extras=frozenset(asked[parent])):
            out.append(f"{pin['name']} is marked via {parent}, and "
                       f"{pins[parent]['name']} {pins[parent]['version']} doesn't demand it")
    return out


def installed_requires(pins: dict[str, dict]):
    def requires_of(key: str) -> list[str] | None:
        try:
            dist = md.distribution(pins[key]["name"])
        except md.PackageNotFoundError:
            return None
        return dist.requires or [] if dist.version == pins[key]["version"] else None
    return requires_of


def workflows() -> dict[str, dict]:
    return {p.name: yaml.safe_load(p.read_text(encoding="utf-8"))
            for p in sorted(WORKFLOW_DIR.glob("*.y*ml"))}


def _commands(run: str) -> list[str]:
    """A run step's command lines, comments dropped and whitespace collapsed."""
    return [" ".join(ln.split()) for ln in run.splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def python_patch() -> str:
    """The one patch every workflow sets up."""
    versions = {str(step["with"]["python-version"])
                for doc in workflows().values() for spec in doc["jobs"].values()
                for step in spec.get("steps", [])
                if str(step.get("uses", "")).startswith("actions/setup-python")}
    assert len(versions) == 1, versions
    return versions.pop()


DEV = REPO / "requirements-dev.txt"
PROD = REPO / "requirements.txt"


def test_every_requirement_is_pinned_exact():
    dev = requirement_lines(DEV)
    assert dev[0] == ("-r requirements.txt", ""), dev[0]
    assert [t for t, _ in dev[1:] + requirement_lines(PROD) if t.startswith("-")] == []
    pins = read_pins(DEV)  # raises on a line that isn't `name==version`, or a name twice
    assert set(read_pins(PROD)) < set(pins)
    assert all(";" not in t for t, _ in requirement_lines(PROD) + dev), "no markers"


def test_a_line_off_the_form_is_named(tmp_path):
    for bad in ("requests>=2.32", "pytest~=9.2", "pytest", "libsql==0.1.11; sys_platform == 'linux'"):
        (tmp_path / "r.txt").write_text(bad + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="no exact pin"):
            read_pins(tmp_path / "r.txt")
    (tmp_path / "base.txt").write_text("Pygments==2.21.0\n", encoding="utf-8")
    (tmp_path / "r.txt").write_text("-r base.txt\npygments==2.21.0  # via pytest\n", encoding="utf-8")
    with pytest.raises(ValueError, match="pinned twice"):
        read_pins(tmp_path / "r.txt")


def test_every_workflow_sets_up_one_exact_python_patch():
    docs = workflows()
    assert set(RULED) <= set(docs)
    patch = python_patch()
    assert re.fullmatch(r"3\.12\.\d+", patch)
    for name in RULED:
        setups = [step for spec in docs[name]["jobs"].values() for step in spec.get("steps", [])
                  if str(step.get("uses", "")).startswith("actions/setup-python")]
        assert setups, f"{name} sets up no python"
    for name, doc in docs.items():
        for job, spec in doc["jobs"].items():
            seen_setup = False
            for step in spec.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/setup-python"):
                    # Nothing on the step skips it or keeps its python off PATH.
                    assert set(step) <= SETUP_KEYS, (name, job, sorted(set(step) - SETUP_KEYS))
                    assert step.get("with") == {"python-version": patch}, (name, job, step.get("with"))
                    seen_setup = True
                elif "run" in step:
                    for c in _commands(step["run"]):
                        # An interpreter by absolute path runs the image's, whatever is set up.
                        assert not re.search(r"/bin/(?:python|pip)", c), (name, job, step.get("name"), c)
                        # Every call to python or its tools sits below its job's setup-python.
                        if _PYTHON_CALL.search(c):
                            assert seen_setup, (name, job, step.get("name"), c)


def test_the_python_call_reads_every_form():
    for c in ("python -m tools.x", "python3 x.py", "python3.12 -m tools.coverage_audit",
              'python3 "$GITHUB_WORKSPACE/tools/scrub_issue_body.py" f', "pip install -r requirements.txt",
              "pip3 install -U rapidfuzz", "pytest -q", "PYTHONPATH=. python -m x", "x=$(python -c 1)"):
        assert _PYTHON_CALL.search(" ".join(c.split())), c
    for c in ("set -o pipefail", "ls /opt/hostedtoolcache/Python", "node scripts/x.mjs",
              "pnpm install --frozen-lockfile", "echo pythonic"):
        assert not _PYTHON_CALL.search(c), c


def test_pip_is_pinned_at_one_version():
    versions = {}
    for name, doc in workflows().items():
        for spec in doc["jobs"].values():
            for step in spec.get("steps", []):
                for c in _commands(step.get("run", "")):
                    if not _PIP_INSTALL.search(c):
                        continue
                    m = re.fullmatch(r"python -m pip install pip==(\S+)", c)
                    if m:
                        versions.setdefault(name, set()).add(m[1])
                    elif not re.fullmatch(r"pip install -r requirements(?:-dev)?\.txt", c):
                        pytest.fail(f"{name}: {c!r} installs outside the pins")
    assert set(versions) == set(PIP_LANES), versions
    assert len(set().union(*versions.values())) == 1, versions


def test_the_installed_pins_are_closed():
    # Each file alone: collect and audit install requirements.txt by itself.
    for path in (PROD, DEV):
        pins = read_pins(path)
        assert closure_problems(pins, installed_requires(pins), python_patch()) == [], path.name


def _pin(name: str, version: str, via: str | None = None) -> tuple[str, dict]:
    return canonical(name), {"name": name, "version": version, "file": "fixture", "via": via}


# A set the test writes, with each package's Requires-Dist as its wheel declares it.
FIXTURE_PINS = dict([
    _pin("beautifulsoup4", "4.15.0"), _pin("soupsieve", "4.1.6", "beautifulsoup4"),
    _pin("typing-extensions", "4.16.0", "beautifulsoup4"),
    _pin("pytest", "9.2.0"), _pin("iniconfig", "2.3.1", "pytest"),
    _pin("packaging", "26.4", "pytest"), _pin("pluggy", "1.7.0", "pytest"),
    _pin("Pygments", "2.21.0", "pytest"),
    _pin("feedparser", "6.0.14"), _pin("feedparser-sgmllib", "2.2.0", "feedparser"),
    _pin("requests", "2.34.2"), _pin("urllib3", "2.8.1", "requests"),
])
FIXTURE_META = {
    "beautifulsoup4": ["soupsieve>=1.6.1", "typing-extensions>=4.0.0", "lxml; extra == 'lxml'"],
    "pytest": ['colorama>=0.4; sys_platform == "win32"', 'tomli>=2; python_version < "3.11"',
               "iniconfig>=2", "packaging>=24", "pluggy<2,>=1.6", "pygments>=2.15"],
    "feedparser": ["feedparser-sgmllib<3,>=2"],
    "requests": ["urllib3<3,>=1.26", 'PySocks!=1.5.7,>=1.5.6; extra == "socks"'],
    "urllib3": ["pysocks!=1.5.7,<2.0,>=1.5.6; extra == 'socks'"],
}


def test_closure_reads_linux_markers_extras_and_every_via():
    def closed(pins, meta=FIXTURE_META):
        return closure_problems(pins, lambda key: meta.get(key), "3.12.16")

    assert closed(FIXTURE_PINS) == []
    without = {k: v for k, v in FIXTURE_PINS.items() if k != "typing-extensions"}
    assert closed(without) == ["beautifulsoup4 4.15.0 demands typing-extensions, which no line pins"]
    stray = dict([*FIXTURE_PINS.items(), _pin("sgmllib3k", "1.0.0", "feedparser")])
    assert closed(stray) == ["sgmllib3k is marked via feedparser, and feedparser 6.0.14 doesn't demand it"]
    orphan = dict([*FIXTURE_PINS.items(), _pin("certifi", "2026.11.20", "httpx")])
    assert closed(orphan) == ["certifi is marked via httpx, which no line pins"]
    # An extra a pin asks of its dependency is read on that dependency.
    socks = {**FIXTURE_META, "requests": ["urllib3[socks]<3,>=1.26"]}
    assert closed(FIXTURE_PINS, socks) == ["urllib3 2.8.1 demands pysocks, which no line pins"]
    # pytest's colorama is Windows-only, so the runner's set holds none.
    assert "colorama" not in demanded(FIXTURE_META["pytest"], "3.12.16")
    windows = {**LINUX, "os_name": "nt", "sys_platform": "win32", "platform_system": "Windows"}
    assert "colorama" in demanded(FIXTURE_META["pytest"], "3.12.16", windows)


@on_ci
def test_ci_runs_the_pinned_python_and_every_pinned_package():
    assert platform.python_version() == python_patch()
    pins = read_pins(DEV)
    off = {}
    for key, pin in pins.items():
        try:
            have = md.version(pin["name"])
        except md.PackageNotFoundError:
            have = None
        if have != pin["version"]:
            off[pin["name"]] = (pin["version"], have)
    assert off == {}
    # The closure test read every pin's metadata here, none of them skipped.
    requires_of = installed_requires(pins)
    assert [pin["name"] for key, pin in pins.items() if requires_of(key) is None] == []
    assert md.version("pip") == next(iter(_pip_pin()))


def _pip_pin() -> set[str]:
    found = set()
    for doc in workflows().values():
        for spec in doc["jobs"].values():
            for step in spec.get("steps", []):
                for c in _commands(step.get("run", "")):
                    m = re.fullmatch(r"python -m pip install pip==(\S+)", c)
                    if m:
                        found.add(m[1])
    return found


@on_ci
def test_ci_runs_the_recorded_sqlite():
    assert sqlite3.sqlite_version == RUNNER_SQLITE, (
        f"the runner's stdlib SQLite is {sqlite3.sqlite_version}; RUNNER_SQLITE records "
        f"{RUNNER_SQLITE}. Record the runner's, with the image that ran it")
