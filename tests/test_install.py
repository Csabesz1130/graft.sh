"""install.sh, the install hints in error messages, and the install instructions in the docs.

install.sh runs here against stand-ins for uv, pipx, git and Python that only record how they were called, so
nothing is downloaded or installed.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from graft import extras
from graft.cli import _parser

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.sh"
BASH = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")   # macOS: the system bash 3.2
SETTING = re.compile(r'^(RELEASE|SHA256)=(\S+)$', re.M)


def release() -> tuple[str, str]:
    found = dict(SETTING.findall(INSTALL.read_text(encoding="utf-8")))
    return found["RELEASE"], found["SHA256"]


def wheel(version: str, sha: str | None = None) -> str:
    url = (f"https://github.com/Csabesz1130/graft.sh/releases/download/{version}/"
           f"graft_sh-{version.lstrip('v')}-py3-none-any.whl")
    return url + (f"#sha256={sha}" if sha else "")


class Installer(unittest.TestCase):
    """Each test builds a PATH with only the tools it names, plus mkdir, dirname and ln."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.log = self.tmp / "calls.log"
        self.log.touch()
        for tool in ("mkdir", "dirname", "ln"):
            (self.bin / tool).symlink_to(shutil.which(tool))

    def stub(self, name: str, body: str = "") -> None:
        path = self.bin / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{body}\nexit 0\n', encoding="utf-8")
        path.chmod(0o755)

    def python(self, name: str, minor: int) -> None:
        """A Python 3.<minor> that can make a venv whose python records `-m pip ...`."""
        venv_python = (f'#!/bin/sh\necho "venv-python $*" >> "{self.log}"\n'
                       'case "$1" in -c) exit 0 ;; esac\nexit 0\n')
        self.stub(name, f"""
case "$1" in
  -c) [ {minor} -ge 11 ] || exit 1 ;;
  --version) echo "Python 3.{minor}.0" ;;
  -m) if [ "$2" = venv ]; then
        for arg; do dir="$arg"; done
        {shutil.which('mkdir')} -p "$dir/bin"
        printf '%s' '{venv_python}' > "$dir/bin/python"
        {shutil.which('chmod')} 755 "$dir/bin/python"
        printf '#!/bin/sh\\necho graft {release()[0][1:]}\\n' > "$dir/bin/graft"
        {shutil.which('chmod')} 755 "$dir/bin/graft"
        : > "$dir/pyvenv.cfg"
      fi ;;
esac""")

    def run_installer(self, **env: str) -> subprocess.CompletedProcess:
        full = {"PATH": str(self.bin), "HOME": str(self.home), **env}
        return subprocess.run([BASH, str(INSTALL)], env=full, capture_output=True, text=True, timeout=60)

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()

    def uv_tools(self, checker="sha256sum", valid=True):
        self.stub("uv")
        self.stub("curl", "echo input-bytes")
        for tool in ("rm", "mktemp"):
            (self.bin / tool).symlink_to(shutil.which(tool))
        if checker:
            sha = release()[1] if valid else "0" * 64
            self.stub(checker, f'read -r input && [ "$input" = input-bytes ] || exit 1\necho "{sha}  -"')

    def test_default_is_the_pinned_wheel_even_with_git(self):
        version, _ = release()
        self.stub("git")
        self.uv_tools()
        done = self.run_installer(TMPDIR=str(self.tmp))
        self.assertEqual(done.returncode, 0, done.stderr)
        curl, checksum, uv = self.calls()
        self.assertEqual(curl, f"curl -q -fsSL --proto =https {wheel(version)}")
        self.assertEqual(checksum.strip(), "sha256sum")
        self.assertTrue(uv.startswith("uv tool install --force --python >=3.11 graft-sh @ file://"), uv)
        local = Path(uv.split("file://", 1)[1])
        self.assertEqual(local.name, wheel(version).split("/")[-1])
        self.assertFalse(local.parent.exists(), "must remove the temporary directory")

    def test_strange_tmpdir_cannot_change_the_wheel_uri(self):
        strange = self.tmp / "file#1 ?%20"
        strange.mkdir()
        self.uv_tools()
        done = self.run_installer(TMPDIR=str(strange))
        self.assertEqual(done.returncode, 0, done.stderr)
        uri = self.calls()[-1].split(" @ ", 1)[1]
        self.assertRegex(uri, r"^file:///[^ #?%]+/graft_sh-[^/]+\.whl$")

    def test_stale_command_on_path_is_not_success(self):
        self.uv_tools()
        self.stub("graft", "echo graft 0.9.1")
        done = self.run_installer()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Check your PATH", done.stderr)

    def test_wrong_hash_never_reaches_uv(self):
        self.uv_tools(valid=False)
        done = self.run_installer(TMPDIR=str(self.tmp))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("SHA-256 mismatch", done.stderr)
        self.assertFalse(any(c.startswith("uv ") for c in self.calls()))
        self.assertEqual(sorted(self.tmp.iterdir()), [self.bin, self.log, self.home])

    def test_no_checker_never_reaches_uv(self):
        self.uv_tools(checker=None)
        done = self.run_installer()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("sha256sum or shasum", done.stderr)
        self.assertFalse(any(c.startswith("uv ") for c in self.calls()))

    def test_main_is_an_explicit_opt_in_and_needs_git(self):
        self.stub("uv")
        done = self.run_installer(GRAFT_REF="main")
        self.assertEqual(done.returncode, 1)
        self.assertIn("needs Git", done.stderr)
        self.assertEqual(self.calls(), [])
        self.stub("git")
        done = self.run_installer(GRAFT_REF="main")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("uv tool install --force --python >=3.11 "
                      "graft-sh @ git+https://github.com/Csabesz1130/graft.sh@main", self.calls())

    def test_extras_go_into_the_requirement(self):
        self.uv_tools(checker="shasum")
        done = self.run_installer(GRAFT_EXTRAS="train,sign")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.calls()[1], "shasum -a 256")
        uv = self.calls()[2]
        self.assertTrue(uv.startswith("uv tool install --force --python >=3.11 graft-sh[train,sign] @ file://"), uv)
        self.assertTrue(uv.endswith("/" + wheel(release()[0]).split("/")[-1]), uv)
        self.assertEqual(self.run_installer(GRAFT_EXTRAS="train; rm -rf /").returncode, 1)

    def test_without_uv_or_pipx_it_makes_its_own_venv_not_a_user_install(self):
        # PEP 668 (Debian 12, Ubuntu 24.04) refuses `pip install --user` outside a venv, which 0.9.1 ran here.
        version, sha = release()
        self.python("python3", 12)
        done = self.run_installer()
        self.assertEqual(done.returncode, 0, done.stderr)
        venv = self.home / ".local/share/graft/venv"
        self.assertIn(f"python3 -m venv {venv}", self.calls())
        self.assertIn(f"venv-python -m pip install --upgrade graft-sh @ {wheel(version, sha)}", self.calls())
        self.assertFalse(any("--user" in call for call in self.calls()), self.calls())
        link = self.home / ".local/bin/graft"
        self.assertEqual(os.readlink(link), str(venv / "bin/graft"))
        self.assertIn("export PATH", done.stdout)     # ~/.local/bin is not on this PATH

    def test_a_half_made_venv_is_made_again(self):
        # Debian/Ubuntu without python3-venv: `python3 -m venv` writes bin/python and pyvenv.cfg, then fails at
        # ensurepip, so the venv has no pip. On 94809af the next run saw bin/python, skipped `-m venv` and failed
        # with "No module named pip" on every run after.
        venv = self.home / ".local/share/graft/venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        broken = venv / "bin/python"
        broken.write_text(f'#!/bin/sh\necho "no-pip-python $*" >> "{self.log}"\nexit 1\n', encoding="utf-8")
        broken.chmod(0o755)
        self.python("python3", 12)
        done = self.run_installer()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"python3 -m venv --clear {venv}", self.calls())
        self.assertTrue(any(c.startswith("venv-python -m pip install --upgrade") for c in self.calls()), self.calls())
        # a working venv is kept as it is
        self.log.write_text("", encoding="utf-8")
        self.assertEqual(self.run_installer().returncode, 0)
        self.assertFalse(any("-m venv" in c for c in self.calls()), self.calls())

    def test_graft_home_picks_the_venv(self):
        self.python("python3", 12)
        target = self.tmp / "elsewhere"
        self.assertEqual(self.run_installer(GRAFT_HOME=str(target)).returncode, 0)
        self.assertIn(f"python3 -m venv {target}", self.calls())

    def test_old_python_gets_a_plain_error(self):
        self.python("python3", 10)
        done = self.run_installer()
        self.assertEqual(done.returncode, 1)
        self.assertIn("Python 3.11 or newer", done.stderr)
        self.assertIn("Python 3.10.0", done.stderr)
        self.assertFalse(any("pip" in call or "venv" in call for call in self.calls()), self.calls())

    def test_pipx_gets_a_new_enough_python(self):
        self.python("python3", 10)
        self.python("python3.12", 12)
        self.stub("pipx")
        done = self.run_installer()
        self.assertEqual(done.returncode, 0, done.stderr)
        pipx = [c for c in self.calls() if c.startswith("pipx ")]
        self.assertEqual(len(pipx), 1)
        self.assertIn(f"--python {self.bin / 'python3.12'} graft-sh @ ", pipx[0])

    def test_release_and_hash_are_written_once(self):
        version, sha = release()
        text = INSTALL.read_text(encoding="utf-8")
        self.assertEqual(text.count(sha), 1)
        self.assertEqual(text.count(version), 1)
        self.assertRegex(sha, r"^[0-9a-f]{64}$")


class Packaging(unittest.TestCase):
    def test_feature_groups_cover_all_public_extras(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        groups = project["optional-dependencies"]
        # A product installation must include every non-training runtime dependency.
        def requirements(group):
            return {requirement.partition(">=")[0] for requirement in groups[group]}

        for feature in ("ifc", "sign", "studio", "payguard", "policy", "postgres", "smt", "nullspace"):
            self.assertLessEqual(requirements(feature), requirements("product"), feature)
        for feature in set(groups) - {"verification", "all"}:
            self.assertLessEqual(requirements(feature), requirements("all"), feature)


class Hints(unittest.TestCase):
    @mock.patch.object(extras, "__version__", release()[0][1:])
    def test_hint_names_the_release_wheel_of_this_version(self):
        # graft-sh is not on PyPI: `pip install 'graft-sh[train]'` fails, and the name is not ours.
        hint = extras.install_hint("train")
        self.assertIn(f"'graft-sh[train] @ {wheel(release()[0])}'", hint)
        self.assertIn("GRAFT_EXTRAS=train bash", hint)

    @mock.patch.object(extras, "__version__", release()[0][1:])
    def test_the_installer_hint_installs_this_version(self):
        # on 94809af the hint ran install.sh with its own pin (v0.9.1), which replaced a 0.9.2 graft with 0.9.1
        self.assertIn(f"GRAFT_REF=v{release()[0][1:]} GRAFT_EXTRAS=sign bash", extras.install_hint("sign"))

    @mock.patch.object(extras, "__version__", release()[0][1:])
    def test_a_uv_tool_environment_is_told_to_use_uv(self):
        # uv tool environments have no pip, so `python -m pip install` fails there
        with tempfile.TemporaryDirectory() as prefix, mock.patch.object(sys, "prefix", prefix):
            (Path(prefix) / "uv-receipt.toml").write_text("[tool]\n", encoding="utf-8")
            hint = extras.install_hint("sign")
        self.assertTrue(hint.startswith("uv tool install --force --python '>=3.11' 'graft-sh[sign] @ "), hint)
        with mock.patch("importlib.util.find_spec", return_value=None):
            self.assertTrue(extras.install_hint("sign").startswith(f"uv pip install --python {sys.executable} "))

    @mock.patch.object(extras, "__version__", "0.10.0.dev1")
    def test_development_extra_does_not_invent_release_url(self):
        hint = extras.install_hint("studio")
        self.assertIn("'.[studio]'", hint)
        self.assertNotIn("releases/download/", hint)

    def test_no_message_or_doc_points_at_pypi(self):
        bare = re.compile(r"pip install '?graft-sh(\[[a-z,]+\])?'?(?!\S* @ )")
        files = [*ROOT.glob("graft/*.py"), ROOT / "README.md", *ROOT.glob("docs/*.md"), ROOT / "docs/index.html",
                 *ROOT.glob("examples/*/README.md")]
        found = [f"{path.relative_to(ROOT)}: {m.group(0)}" for path in files
                 for m in bare.finditer(path.read_text(encoding="utf-8"))]
        self.assertEqual(found, [])


class Docs(unittest.TestCase):
    def test_install_blocks_use_the_installers_release(self):
        version, sha = release()
        for name in ("README.md", "docs/user-guide.md", "docs/standalone.md", "docs/index.html"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn(wheel(version, sha), text, name)
            self.assertIn("python3 -m venv", text, name)
            self.assertNotIn("csabesz1130/graft.sh/main/install.sh", text, name)   # the 0.9.1 docs' unpinned one-liner
            urls = set(re.findall(r"releases/download/(v[0-9.]+)/graft_sh-[0-9.]+-py3-none-any\.whl#sha256=(\w+)",
                                  text))
            self.assertEqual(urls, {(version, sha)}, name)

    def test_cli_reference_lists_every_option(self):
        text = (ROOT / "docs/cli.md").read_text(encoding="utf-8")
        sections: dict[str, str] = {}
        for head, body in re.findall(r"^### `graft ([a-z-]+)[^\n]*\n(.*?)(?=^##)", text + "\n##", re.M | re.S):
            sections[head] = sections.get(head, "") + body
        missing = []
        commands = next(a for a in _parser()._actions if isinstance(a, argparse._SubParsersAction))
        for name, parser in commands.choices.items():
            subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
            parsers = [(f"{name} {k}", p, name) for k, p in subs[0].choices.items()] if subs else [(name, parser, name)]
            for label, sub, head in parsers:
                body = sections.get(head)
                if body is None:
                    missing.append(f"no section for graft {head}")
                    continue
                for action in sub._actions:
                    for flag in action.option_strings:
                        if flag.startswith("--") and flag != "--help" and not re.search(
                                re.escape(flag) + r"(?![\w-])", body):
                            missing.append(f"graft {label} {flag}")
        self.assertEqual(missing, [])
        contents = text.split("## Contents", 1)[1].split("\n## ", 1)[0]
        for heading in re.findall(r"^## (.+)$", text, re.M):
            if heading not in ("Conventions", "Contents"):
                self.assertIn(heading, contents)


if __name__ == "__main__":
    unittest.main()
