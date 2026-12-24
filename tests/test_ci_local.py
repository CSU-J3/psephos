"""tools/ci_local.py must mirror ci.yml's python and web jobs, step for step.

The entry point's list is a copy, and a copy drifts: that is how "verify with the command
CI runs" was breached twice. This test is the drift alarm. It reads ci.yml and fails when
the two jobs' steps and tools.ci_local.MIRROR disagree in any way -- a step added, removed,
renamed, reordered, its run text, `with:` inputs or working directory changed, a skipped
step's content changed -- and when ci.yml uses a key MIRROR does not model (a step's `if`,
`env`, `shell`, `working-directory` or `continue-on-error`; a job's `env`, `strategy` or
`defaults.run.shell`; a workflow-level `env` or `defaults`). It also fails on a ci.yml job
that is neither mirrored nor declared CI-only.

The first version compared run steps only, and an adversarial review (2026-09-26) showed
five kinds of drift it passed: a new `uses:` step, a step- or workflow-level working
directory, `if:`/`env:`/`shell:`/matrix keys, and work added under a skipped step's name.
"""

import importlib.metadata as md
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tools import ci_local
from tools.ci_local import (
    CI_ONLY_JOBS,
    MIRROR,
    PROBE,
    ROOT,
    RUNNER_SQLITE,
    STEPS,
    Setup,
    Skip,
    Step,
    bash,
    canonical,
    execute,
    installed_warnings,
    limits,
    next_types_warning,
    package_warnings,
    parse_installed,
    parse_probe,
    pinned,
    read_pins,
    report,
    require_venv,
    requirements_file,
    run_steps,
    sqlite_warning,
    step_env,
    venv_scripts,
    version_warning,
)

CI_YML = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"
MIRRORED = ("python", "web")

STEP_KEYS = {"name", "run", "uses", "with"}
JOB_KEYS = {"runs-on", "timeout-minutes", "defaults", "steps"}


def _ci():
    return yaml.safe_load(CI_YML.read_text(encoding="utf-8"))


def _key(entry):
    """What a MIRROR entry asserts about ci.yml; reasons are this file's, not ci.yml's."""
    if isinstance(entry, Setup):
        return ("setup", entry.job, entry.uses, entry.inputs)
    if isinstance(entry, Skip):
        return ("skip", entry.job, entry.name, entry.run)
    return ("run", entry.job, entry.name, entry.run, entry.cwd)


def _keys_from_ci() -> list[tuple]:
    ci = _ci()
    assert not {"env", "defaults"} & set(ci), "a workflow-level env or defaults changes every step; ci_local does not model it"
    skipped = {(e.job, e.name) for e in MIRROR if isinstance(e, Skip)}
    out: list[tuple] = []
    for job in MIRRORED:
        spec = ci["jobs"][job]
        assert set(spec) <= JOB_KEYS, (job, set(spec) - JOB_KEYS)
        defaults = spec.get("defaults", {})
        assert defaults in ({}, {"run": {"working-directory": defaults.get("run", {}).get("working-directory")}}), (job, defaults)
        cwd = defaults.get("run", {}).get("working-directory", ".")
        for step in spec["steps"]:
            assert set(step) <= STEP_KEYS, (job, step.get("name") or step.get("uses"), set(step) - STEP_KEYS)
            if "uses" in step:
                inputs = tuple(sorted((k, str(v)) for k, v in (step.get("with") or {}).items()))
                out.append(("setup", job, step["uses"], inputs))
            elif (job, step.get("name")) in skipped:
                out.append(("skip", job, step["name"], step["run"].strip()))
            else:
                out.append(("run", job, step["name"], step["run"].strip(), cwd))
    return out


def test_mirror_is_ci_ymls_two_jobs_step_for_step():
    assert [_key(e) for e in MIRROR] == _keys_from_ci()


def test_every_setup_and_skip_says_why():
    assert all(e.reason.strip() for e in MIRROR if isinstance(e, (Setup, Skip)))


def test_every_ci_job_is_mirrored_or_declared_ci_only():
    assert set(_ci()["jobs"]) == set(MIRRORED) | set(CI_ONLY_JOBS)
    assert all(reason.strip() for reason in CI_ONLY_JOBS.values())


def test_the_mirrored_jobs_run_in_ci_ymls_order():
    assert [j for j in _ci()["jobs"] if j in MIRRORED] == list(MIRRORED)
    assert [s.job for s in STEPS] == sorted((s.job for s in STEPS), key=MIRRORED.index)


# The control flow, on a fake executor: two independent jobs, each ending at its first
# failing step, as a GitHub Actions job does.
def test_a_failing_step_ends_its_job_and_not_the_other():
    steps = (
        Step("python", "pytest", "p", "."),
        Step("web", "vitest", "v", "web"),
        Step("web", "tsc", "t", "web"),
        Step("web", "assert-casts", "c", "web"),
    )
    codes = {"p": 0, "v": 0, "t": 2, "c": 0}
    ran: list[str] = []

    def fake(step: Step) -> int:
        ran.append(step.run)
        return codes[step.run]

    results = run_steps(steps, fake)
    assert ran == ["p", "v", "t"]
    assert [code for _, code in results] == [0, 0, 2, None]


# The shell, for real: a multi-line step runs every line under `bash -e` and stops at the
# first failure, as CI's does. Under cmd.exe the first version ran line one and reported 0.
def test_a_multi_line_step_runs_under_bash_e_and_fails_like_ci():
    assert execute(Step("t", "multi", "true\nexit 7\nexit 0", ".")) == 7
    assert execute(Step("t", "errexit", "false\nexit 0", ".")) == 1
    assert execute(Step("t", "ok", "true\ntrue", ".")) == 0


def test_the_steps_run_in_their_jobs_directory():
    assert execute(Step("t", "cwd", "test -f package.json", "web")) == 0
    assert execute(Step("t", "cwd", "test -f package.json", ".")) == 1


# ci_local states its limits (ruled 2026-09-26): warnings, never failures.
def test_the_pins_it_warns_against_are_ci_ymls():
    jobs = _ci()["jobs"]
    node = next(s for s in jobs["web"]["steps"] if s.get("uses", "").startswith("actions/setup-node"))
    python = next(s for s in jobs["python"]["steps"] if s.get("uses", "").startswith("actions/setup-python"))
    assert pinned("node") == str(node["with"]["node-version"])
    assert pinned("python") == str(python["with"]["python-version"])
    # pip's pin and the requirement file, off the python job's install line (2026-12-23).
    install = next(s for s in jobs["python"]["steps"] if s.get("name") == "Install dependencies")
    lines = install["run"].strip().splitlines()
    assert f"python -m pip install pip=={pinned('pip')}" in lines
    assert f"pip install -r {requirements_file().relative_to(ROOT).as_posix()}" in lines


# The steps run on the repo's .venv, and nowhere else (Corey, 2026-12-23).
def test_without_a_venv_it_refuses(tmp_path):
    venv = tmp_path / ".venv"
    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
    assert venv_scripts(venv) == scripts
    with pytest.raises(SystemExit, match="no venv at"):
        require_venv(venv)
    scripts.mkdir(parents=True)
    with pytest.raises(SystemExit, match="no venv at"):  # the directory, with no python in it
        require_venv(venv)
    (scripts / ("python.exe" if os.name == "nt" else "python")).write_text("", encoding="utf-8")
    assert require_venv(venv) == scripts


def _stub_venv(scripts: Path, sqlite: str, distributions: list) -> Path:
    """A scripts directory whose `python` answers --version with 0.0.1, PROBE with the given
    reading, and anything else with `venv-python`: a .venv the tests can tell from any other."""
    import json
    scripts.mkdir(parents=True)
    stub = scripts / "python"
    probe = json.dumps({"sqlite": sqlite, "distributions": distributions})
    stub.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  --version) echo "Python 0.0.1" ;;\n'
        f"  -) cat >/dev/null; echo '{probe}' ;;\n"
        "  *) echo venv-python ;;\n"
        "esac\n", encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    return scripts


def test_the_steps_find_the_venvs_python_first(tmp_path):
    scripts = _stub_venv(tmp_path / "scripts", RUNNER_SQLITE, [])
    env = step_env(scripts)
    assert env["PATH"].split(os.pathsep)[0] == str(scripts)
    assert env["GITHUB_WORKSPACE"] == ROOT.as_posix()
    assert execute(Step("t", "which", 'test "$(python -c 1)" = venv-python', "."), env=env) == 0
    assert execute(Step("t", "which", 'test "$(python -c 1)" = venv-python', ".")) != 0


def test_the_version_reads_go_through_the_steps_env(tmp_path):
    other = RUNNER_SQLITE + ".9"
    first = next(iter(read_pins(requirements_file()).values()))
    scripts = _stub_venv(tmp_path / "scripts", other, [[first["name"], "0.0.1"]])
    warnings = limits(bash(), step_env(scripts))
    name = first["name"]
    assert f"WARNING: local {name} is 0.0.1; {first['file']} pins {name} {first['version']}." in warnings
    assert sqlite_warning(other) in warnings
    assert f"WARNING: pip is not installed locally; ci.yml pins pip {pinned('pip')}." in warnings
    assert [w for w in warnings if w.startswith("WARNING: local python is 0.0.1; ci.yml pins python")]


def test_main_runs_the_steps_and_its_reads_on_the_venv(tmp_path, monkeypatch, capsys):
    scripts = _stub_venv(tmp_path / "scripts", RUNNER_SQLITE + ".9", [])
    monkeypatch.setattr(ci_local, "require_venv", lambda: scripts)
    monkeypatch.setattr(ci_local, "STEPS",
                        (Step("python", "pytest", 'test "$(python -c 1)" = venv-python', "."),))
    assert ci_local.main() == 0
    out = capsys.readouterr().out
    assert "SQLite is " + RUNNER_SQLITE + ".9" in out
    assert "local python is 0.0.1" in out


def test_main_refuses_before_any_step_without_a_venv(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(ci_local, "VENV", tmp_path / ".venv")
    monkeypatch.setattr(ci_local, "run_steps", lambda *a: ran.append(a) or [])
    with pytest.raises(SystemExit, match="no venv at"):
        ci_local.main()
    assert ran == []


# What the steps' python holds, named against the pins (Corey, 2026-12-23).
def _pins(*rows):
    return {canonical(n): {"name": n, "version": v, "file": f, "via": None} for n, v, f in rows}


def test_a_package_off_its_pin_is_named():
    pins = _pins(("rapidfuzz", "4.0.1", "requirements.txt"),
                 ("charset-normalizer", "3.5.3", "requirements.txt"),
                 ("soupsieve", "4.1.6", "requirements.txt"),
                 ("feedparser-sgmllib", "2.2.0", "requirements.txt"),
                 ("pytest", "9.2.0", "requirements-dev.txt"))
    installed = parse_installed([("RapidFuzz", "4.0.1"), ("charset_normalizer", "3.5.3"),
                                 ("soupsieve", "2.8.3"), ("pytest", "9.2.0"), ("lxml", "6.0.0"),
                                 ("colorama", "0.4.6"), ("pip", "26.0.1")])
    assert package_warnings(pins, installed, "26.3.1") == [
        "WARNING: local soupsieve is 2.8.3; requirements.txt pins soupsieve 4.1.6.",
        "WARNING: feedparser-sgmllib is not installed locally; requirements.txt pins feedparser-sgmllib 2.2.0.",
        "WARNING: local pip is 26.0.1; ci.yml pins pip 26.3.1.",
    ]
    installed.update({"soupsieve": "4.1.6", "feedparser-sgmllib": "2.2.0", "pip": "26.3.1"})
    assert package_warnings(pins, installed, "26.3.1") == []
    assert package_warnings({}, {}, "26.3.1") == [
        "WARNING: pip is not installed locally; ci.yml pins pip 26.3.1."]
    assert package_warnings({}, {}, None) == []


def test_the_pins_follow_the_include(tmp_path):
    (tmp_path / "base.txt").write_text("beautifulsoup4==4.15.0    # UW tracker\n", encoding="utf-8")
    (tmp_path / "dev.txt").write_text("# the runner\n-r base.txt\n\npytest==9.2.0  # via x\n",
                                      encoding="utf-8")
    pins = read_pins(tmp_path / "dev.txt")
    assert {k: (p["version"], p["file"], p["via"]) for k, p in pins.items()} == {
        "beautifulsoup4": ("4.15.0", "base.txt", None), "pytest": ("9.2.0", "dev.txt", "x")}


def test_the_installed_read_keeps_the_first_copy():
    assert parse_installed([("Pygments", "2.21.0"), ("pygments", "2.21.1"), ("pip", "26.3.1"),
                            (None, "1.0")]) == {"pygments": "2.21.0", "pip": "26.3.1"}


def test_the_probe_reads_the_python_it_runs_on():
    out = subprocess.run([sys.executable, "-"], input=PROBE, cwd=ROOT, capture_output=True,
                         text=True).stdout
    probe = parse_probe(out)
    assert probe["sqlite"] == sqlite3.sqlite_version
    installed = parse_installed(probe["distributions"])
    assert installed["pytest"] == md.version("pytest")
    assert installed["pip"] == md.version("pip")
    for garbled in ("", "Python 3.12.10", '{"sqlite": "3.46.1"}', '{"sqlite": "3", "distributions": [1]}'):
        assert parse_probe(garbled) is None, garbled


def test_a_sqlite_off_the_runners_is_named():
    other = RUNNER_SQLITE + ".9"
    assert sqlite_warning(RUNNER_SQLITE) is None
    warning = sqlite_warning(other)
    assert warning.startswith("WARNING:") and other in warning and RUNNER_SQLITE + " " in warning
    assert "unread" in sqlite_warning(None)


def test_the_live_pins_are_compared_against_what_the_probe_reads():
    pins = read_pins(requirements_file())
    rows = [(p["name"], p["version"]) for p in pins.values()] + [("pip", pinned("pip"))]
    assert installed_warnings({"sqlite": RUNNER_SQLITE, "distributions": rows}) == []
    # Every pin the python job's file reaches, and pip, named when none is installed.
    assert len(installed_warnings({"sqlite": RUNNER_SQLITE, "distributions": []})) == len(pins) + 1
    named = installed_warnings({"sqlite": RUNNER_SQLITE + ".9", "distributions": rows[1:]})
    assert len(named) == 2 and named[0].startswith(f"WARNING: {rows[0][0]} is not installed")
    assert installed_warnings(None)[0].startswith("WARNING: could not read")


def test_a_pin_it_cannot_read_is_warned_and_pip_still_compared(tmp_path):
    (tmp_path / "r.txt").write_text("pytest>=9\n", encoding="utf-8")
    probe = {"sqlite": RUNNER_SQLITE + ".9", "distributions": [("pip", "26.0.1")]}
    warnings = installed_warnings(probe, tmp_path / "r.txt")
    assert len(warnings) == 3
    assert warnings[0].startswith("WARNING: could not read the pins (r.txt: 'pytest>=9' is no exact pin)")
    assert warnings[1] == f"WARNING: local pip is 26.0.1; ci.yml pins pip {pinned('pip')}."
    assert warnings[2] == sqlite_warning(RUNNER_SQLITE + ".9")
    assert installed_warnings(probe, tmp_path / "missing.txt")[0].startswith("WARNING: could not read the pins")


@pytest.mark.parametrize(
    "tool, pin, local, warns",
    [
        ("node", "22", "v25.5.0\n", True),  # this machine, 2026-09-26
        ("node", "22", "v22.11.0\n", False),  # the pin names a major: any 22.x matches
        ("python", "3.12", "Python 3.12.7\n", False),
        ("python", "3.12", "Python 3.13.1\n", True),  # a "3.12" pin names a minor
        ("python", "3.12", "Python 3.1.2\n", True),
        ("python", "3.12.16", "Python 3.12.10\n", True),  # the exact patch ci.yml pins, 2026-12-23
        ("python", "3.12.16", "Python 3.12.16\n", False),
        ("node", "22", "", True),  # unreadable: said, not guessed
    ],
)
def test_a_version_off_the_pin_warns(tool, pin, local, warns):
    warning = version_warning(tool, pin, local)
    assert (warning is not None) is warns
    if warns:
        assert warning.startswith("WARNING:") and pin in warning


def test_next_types_warns_only_when_it_exists(tmp_path):
    assert next_types_warning(tmp_path) is None
    (tmp_path / "web" / ".next" / "types").mkdir(parents=True)
    assert "web/.next/types" in next_types_warning(tmp_path)


def test_warnings_never_change_the_exit_code(capsys):
    ok = [(Step("python", "pytest", "p", "."), 0)]
    failed = [(Step("python", "pytest", "p", "."), 1)]
    assert report(ok, ["WARNING: local node is 25.5.0; ci.yml pins node 22."]) == 0
    assert "WARNING: local node is 25.5.0" in capsys.readouterr().out
    assert report(failed, []) == 1
