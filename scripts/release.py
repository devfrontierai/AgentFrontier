"""Prepare an AgentFrontier release, or check one.

Prepare (on a clean main that matches origin/main):

    python scripts/release.py 0.5.0 [--capabilities 0.1.1] [--synth 0.1.1] [--floor] [--push]

sets the version of the core (and of an extension given one) in pyproject.toml and __init__.py (with --floor, the
extensions then require that core version: use it when they use something new in it), turns the
changelog's "## Unreleased" heading into "## 0.5.0 (date)" with the spec tag from scripts/spec.lock, opens a new
empty Unreleased section, compares the vendored spec with that tag in the sibling agentfrontier-spec checkout, commits
"Release 0.5.0" and makes the annotated tag v0.5.0. With --push it pushes main and the tag, which starts
.github/workflows/release.yml. Without it, it prints the push command.

Check (what the release workflow runs on the tagged commit):

    python scripts/release.py --check v0.5.0 --notes notes.md

fails unless the tag names the core version, every __version__ matches its pyproject.toml, each extension's
agentfrontier floor is at most the core version, and the changelog has the section with the spec tag of
scripts/spec.lock. It writes the release notes and prints version= and prerelease= lines for GITHUB_OUTPUT.
"""
from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/devfrontierai/AgentFrontier"
# name, pyproject.toml, __init__.py
DISTS = [
    ("agentfrontier", ROOT / "pyproject.toml", ROOT / "src/agentfrontier/__init__.py"),
    ("agentfrontier-capabilities", ROOT / "extensions/capabilities/pyproject.toml",
     ROOT / "extensions/capabilities/src/agentfrontier_capabilities/__init__.py"),
    ("agentfrontier-synth", ROOT / "extensions/synth/pyproject.toml",
     ROOT / "extensions/synth/src/agentfrontier_synth/__init__.py"),
]
CHANGELOG = ROOT / "CHANGELOG.md"
VERSION = re.compile(r"^\d+\.\d+\.\d+((a|b|rc)\d+)?$")
PYPROJECT_VERSION = re.compile(r'^version = "([^"]+)"$', re.M)
INIT_VERSION = re.compile(r'^__version__ = "([^"]+)"$', re.M)
FLOOR = re.compile(r'"agentfrontier(?:\[[^\]]*\])?>=([^",]+)"')


def fail(msg: str) -> None:
    sys.exit("release: " + msg)


def key(v: str) -> tuple:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$", v)
    if not m:
        fail("not a version: " + v)
    major, minor, patch, pre, n = m.groups()
    return int(major), int(minor), int(patch), (pre or "z"), int(n or 0)  # a final release sorts after its rcs


def write_text_lf(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write with LF line ends, as the repository keeps them, also on Windows."""
    with open(path, "w", encoding=encoding, newline="\n") as f:
        f.write(text)


def read_version(path: Path, pattern: re.Pattern) -> str:
    m = pattern.search(path.read_text(encoding="utf-8"))
    if not m:
        fail("no version in " + str(path.relative_to(ROOT)))
    return m.group(1)


def set_version(path: Path, pattern: re.Pattern, version: str) -> None:
    text = path.read_text(encoding="utf-8")
    m = pattern.search(text)
    write_text_lf(path, text[:m.start(1)] + version + text[m.end(1):], encoding="utf-8")


def spec_ref() -> str:
    return re.search(r"^ref=(\S+)$", (ROOT / "scripts/spec.lock").read_text(encoding="utf-8"), re.M).group(1)


def git(*args: str, capture: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=capture)
    if r.returncode:
        fail("git " + " ".join(args) + " failed: " + (r.stderr or "").strip())
    return (r.stdout or "").strip()


def section(version: str) -> str:
    """The changelog section of a version, without its heading."""
    text = CHANGELOG.read_text(encoding="utf-8")
    m = re.search(r"^## " + re.escape(version) + r" \(.*$", text, re.M)
    if not m:
        fail("CHANGELOG.md has no section '## " + version + " (...)'")
    nxt = re.search(r"^## ", text[m.end():], re.M)
    return text[m.end():m.end() + nxt.start() if nxt else len(text)].strip()


def unwrap(markdown: str) -> str:
    """Join the changelog's wrapped lines: a GitHub release page shows every line break."""
    out: list[str] = []
    fenced = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        joins = (not fenced and out and out[-1].strip() and line.strip() and not out[-1].startswith(("```", "|", "#"))
                 and not line.lstrip().startswith(("* ", "- ", "#", "|", "```")))
        if joins:
            out[-1] += " " + line.strip()
        else:
            out.append(line)
    return "\n".join(out)


def check(tag: str, notes: Path | None) -> None:
    versions = {}
    for name, pyproject, init in DISTS:
        v, iv = read_version(pyproject, PYPROJECT_VERSION), read_version(init, INIT_VERSION)
        if v != iv:
            fail(f"{name}: pyproject.toml says {v}, __version__ says {iv}")
        versions[name] = v
    core = versions["agentfrontier"]
    if tag != "v" + core:
        fail(f"the tag {tag} does not name the core version {core}")
    for name, pyproject, _ in DISTS[1:]:
        floors = FLOOR.findall(pyproject.read_text(encoding="utf-8"))
        if not floors:
            fail(name + " does not name its agentfrontier floor")
        if any(key(f) > key(core) for f in floors):
            fail(f"{name} needs agentfrontier>={max(floors, key=key)}, newer than {core}")
    body = section(core)
    ref = spec_ref()
    if "**" + ref + "**" not in body:
        fail(f"the changelog section of {core} does not name the spec tag of scripts/spec.lock ({ref})")
    prerelease = "true" if re.search(r"(a|b|rc)\d+$", core) else "false"
    if notes:
        install = "\n".join(f'pip install "{n} @ {REPO}/releases/download/{tag}/{n.replace("-", "_")}-{v}-py3-none-any.whl"'
                            for n, v in versions.items())
        body = re.sub(r"\]\((?!https?:|#)([^)]+)\)", lambda m: f"]({REPO}/blob/{tag}/{m.group(1)})", unwrap(body))
        write_text_lf(notes, body + "\n\n## Distributions\n\n"
                      + "\n".join(f"* `{n}` {v}" for n, v in versions.items())
                      + "\n\nFrom PyPI:\n\n```bash\npip install "
                      + " ".join(f"{n}=={v}" for n, v in versions.items()) + "\n```\n\n"
                      + "Or from the files of this release (the extensions need the core first):\n\n```bash\n"
                      + install + "\n```\n\n"
                      + f"Or from the tag: `pip install \"agentfrontier @ git+{REPO}.git@{tag}\"`. "
                      + "`SHA256SUMS` lists the checksums of the files.\n")
    print("version=" + core)
    print("prerelease=" + prerelease)


def prepare(version: str, ext: dict[str, str | None], floor: bool, push: bool) -> None:
    for v in [version, *[x for x in ext.values() if x]]:
        if not VERSION.match(v):
            fail("not a version: " + v)
    if git("status", "--porcelain"):
        fail("the working tree has changes; commit or stash them first")
    if git("rev-parse", "--abbrev-ref", "HEAD") != "main":
        fail("release from main")
    git("fetch", "--quiet", "--tags", "origin")
    if git("rev-parse", "HEAD") != git("rev-parse", "origin/main"):
        fail("main is not the same as origin/main; pull or push first")
    tag = "v" + version
    if git("tag", "--list", tag):
        fail(tag + " exists already")
    current = read_version(DISTS[0][1], PYPROJECT_VERSION)
    if key(version) <= key(current) and git("tag", "--list", "v" + current):
        fail(f"{version} is not newer than the released {current}")

    text = CHANGELOG.read_text(encoding="utf-8")
    m = re.search(r"^## Unreleased(.*)$", text, re.M)
    if not m:
        fail("CHANGELOG.md has no '## Unreleased' section")
    nxt = re.search(r"^## ", text[m.end():], re.M)
    body = text[m.end():m.end() + nxt.start() if nxt else len(text)]
    if not body.strip():
        fail("the Unreleased section is empty")
    ref = spec_ref()
    spec = Path(ROOT.parent / "agentfrontier-spec")
    if not spec.is_dir():
        fail(f"{spec} is missing; the vendored spec has to be compared with {ref} before a release")
    r = subprocess.run([sys.executable, str(ROOT / "scripts/sync_spec.py"), str(spec), "--ref", ref, "--check"],
                       cwd=ROOT)
    if r.returncode:
        fail(f"the vendored spec differs from {ref}; run scripts/sync_spec.py")

    heading = f"## {version} ({datetime.date.today().isoformat()}){m.group(1)}\n"
    if "**" + ref + "**" not in body:
        heading += f"\nImplements **{ref}**.\n"
    text = text[:m.start()] + "## Unreleased\n\n" + heading + text[m.end() + 1:]
    write_text_lf(CHANGELOG, text, encoding="utf-8")

    set_version(DISTS[0][1], PYPROJECT_VERSION, version)
    set_version(DISTS[0][2], INIT_VERSION, version)
    for (name, pyproject, init), new in zip(DISTS[1:], [ext["capabilities"], ext["synth"]]):
        if new:
            set_version(pyproject, PYPROJECT_VERSION, new)
            set_version(init, INIT_VERSION, new)
        if floor:
            text = pyproject.read_text(encoding="utf-8")
            write_text_lf(pyproject, FLOOR.sub(lambda f: f.group(0).replace(">=" + f.group(1), ">=" + version), text),
                                 encoding="utf-8")

    check(tag, None)  # the tagged commit has to pass what the workflow checks
    git("commit", "--quiet", "-am", "Release " + version)
    git("tag", "-a", tag, "-m", "AgentFrontier " + version)
    if push:
        git("push", "origin", "main", tag, capture=False)
        print(f"pushed {tag}; the release workflow builds it: {REPO}/actions/workflows/release.yml")
    else:
        print(f"made {tag}. Push it to publish:  git push origin main {tag}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("version", nargs="?", help="the new core version, e.g. 0.5.0")
    ap.add_argument("--capabilities", help="a new agentfrontier-capabilities version")
    ap.add_argument("--synth", help="a new agentfrontier-synth version")
    ap.add_argument("--floor", action="store_true", help="make the extensions require the new core version")
    ap.add_argument("--push", action="store_true", help="push main and the tag")
    ap.add_argument("--check", metavar="TAG", help="check the tagged tree instead of preparing a release")
    ap.add_argument("--notes", type=Path, help="with --check: write the release notes here")
    a = ap.parse_args()
    if a.check:
        check(a.check, a.notes)
    elif a.version:
        prepare(a.version, {"capabilities": a.capabilities, "synth": a.synth}, a.floor, a.push)
    else:
        ap.error("give a version, or --check TAG")


if __name__ == "__main__":
    main()
