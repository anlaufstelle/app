"""The app image carries the license texts of the Go code compiled into it (Refs #3593).

``scripts/collect-go-licenses.sh`` runs in the build stages of supercronic and Caddy. It takes the modules from the
compiled program and their texts from the module cache, and it ends the build if a module has none. Here it runs with
a stub of ``go`` and a small module cache.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "collect-go-licenses.sh"
GO_STUB = """#!/bin/sh
case "$*" in
    "env GOROOT") echo "$STUB_ROOT/go" ;;
    "env GOMODCACHE") echo "$STUB_ROOT/cache" ;;
    "version -m "*)
        [ -f "$3" ] || { echo "go: cannot read $3" >&2; exit 1; }
        cat "$STUB_ROOT/buildinfo" ;;
    *) exit 64 ;;
esac
"""
BUILDINFO = """{program}: go1.27.5
\tpath\texample.org/tool
\tmod\texample.org/tool\t(devel)\t
\tdep\texample.org/plain\tv1.0.0\th1:abc=
"""


class Build:
    """A build stage: program, module cache, Go installation and source folder of the main module."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.program = root / "out" / "tool"
        self.licenses = root / "out" / "licenses" / "tool"
        self.write("out/tool", "program")
        self.write("bin/go", GO_STUB).chmod(0o755)
        self.write("go/LICENSE", "Copyright The Go Authors")
        self.write("go/PATENTS", "patent grant")
        self.write("go/src/cmd/vendor/example.org/x/LICENSE", "not compiled into the program")
        self.write("cache/example.org/plain@v1.0.0/LICENSE", "plain license")
        self.write("cache/example.org/plain@v1.0.0/plain.go", "package plain")
        self.write("buildinfo", BUILDINFO.format(program=self.program))

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def compiled(self, *lines: str) -> None:
        with (self.root / "buildinfo").open("a", encoding="utf-8") as stream:
            stream.writelines(f"\t{line}\n" for line in lines)

    def run(self, *main_module: str) -> subprocess.CompletedProcess[str]:
        environment = {
            **os.environ,
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "STUB_ROOT": str(self.root),
        }
        command = ["sh", str(SCRIPT), str(self.program), str(self.licenses.parent), *main_module]
        return subprocess.run(command, env=environment, capture_output=True, text=True, check=False, timeout=60)

    def collected(self) -> dict[str, str]:
        files = (path for path in self.licenses.rglob("*") if path.is_file())
        return {str(path.relative_to(self.licenses)): path.read_text(encoding="utf-8") for path in files}


@pytest.fixture
def build(tmp_path: Path) -> Build:
    return Build(tmp_path)


class TestCollect:
    def test_module_and_go_itself(self, build: Build) -> None:
        result = build.run()
        assert result.returncode == 0, result.stderr
        assert build.collected() == {
            "example.org/plain@v1.0.0/LICENSE": "plain license",
            "go@1.27.5/LICENSE": "Copyright The Go Authors",
            "go@1.27.5/PATENTS": "patent grant",
        }

    def test_every_module_of_the_program_and_no_other(self, build: Build) -> None:
        build.compiled("dep\texample.org/second/v2\tv2.1.0\th1:abc=")
        build.write("cache/example.org/second/v2@v2.1.0/COPYING", "second license")
        build.write("cache/example.org/tests-only@v1.0.0/LICENSE", "not compiled into the program")
        assert build.run().returncode == 0
        assert {name.split("@")[0] for name in build.collected()} == {
            "example.org/plain",
            "example.org/second/v2",
            "go",
        }

    @pytest.mark.parametrize(
        "stem",
        ["LICENSE", "LICENCE", "License", "license", "UNLICENSE", "COPYING", "MIT-LICENSE", "LICENSE-MIT"]
        + ["LICENSE.Apache-2.0", "APLv2", "GPLv3"],
    )
    @pytest.mark.parametrize("suffix", ["", ".txt", ".md", ".rst"])
    def test_spellings_of_a_license_file(self, build: Build, stem: str, suffix: str) -> None:
        name = stem + suffix
        build.compiled("dep\texample.org/second\tv1.0.0\th1:abc=")
        build.write(f"cache/example.org/second@v1.0.0/{name}", "second license")
        result = build.run()
        assert result.returncode == 0, result.stderr
        assert build.collected()[f"example.org/second@v1.0.0/{name}"] == "second license"

    def test_notices_come_along(self, build: Build) -> None:
        names = ("NOTICE", "NOTICE.txt", "COPYRIGHT", "PATENTS", "THIRD-PARTY", "ATTRIB")
        for name in names:
            build.write(f"cache/example.org/plain@v1.0.0/{name}", f"text of {name}")
        assert build.run().returncode == 0
        collected = build.collected()
        assert {name: collected[f"example.org/plain@v1.0.0/{name}"] for name in names} == {
            name: f"text of {name}" for name in names
        }

    def test_bundled_code_keeps_its_folder(self, build: Build) -> None:
        build.write("cache/example.org/plain@v1.0.0/internal/third party/LICENSE.txt", "bundled license")
        build.write("cache/example.org/plain@v1.0.0/testdata/LICENSE", "test data")
        build.write("cache/example.org/plain@v1.0.0/internal/license.go", "package internal")
        build.write("cache/example.org/plain@v1.0.0/internal/license_check.py", "import sys")
        build.write("cache/example.org/plain@v1.0.0/notice.py", "import sys")
        build.write("cache/example.org/plain@v1.0.0/templates/attribute.go.tmpl", "package templates")
        assert build.run().returncode == 0
        plain = {name: text for name, text in build.collected().items() if name.startswith("example.org/plain@")}
        assert plain == {
            "example.org/plain@v1.0.0/LICENSE": "plain license",
            "example.org/plain@v1.0.0/internal/third party/LICENSE.txt": "bundled license",
        }

    def test_capital_letters_have_another_spelling_in_the_cache(self, build: Build) -> None:
        build.compiled("dep\tgithub.com/BurntSushi/toml\tv1.0.0-RC1\th1:abc=")
        build.write("cache/github.com/!burnt!sushi/toml@v1.0.0-!r!c1/COPYING", "toml license")
        result = build.run()
        assert result.returncode == 0, result.stderr
        assert build.collected()["github.com/BurntSushi/toml@v1.0.0-RC1/COPYING"] == "toml license"

    def test_replaced_module_is_the_one_that_was_compiled(self, build: Build) -> None:
        # ``go version -m`` writes the replacement below the module, and an empty line after it.
        build.compiled("dep\texample.org/old\tv1.0.0", "=>\texample.org/Fork\tv1.0.1\th1:abc=", "")
        build.compiled("dep\texample.org/last\tv1.0.0\th1:abc=")
        build.write("cache/example.org/old@v1.0.0/LICENSE", "old license")
        build.write("cache/example.org/!fork@v1.0.1/LICENSE", "fork license")
        build.write("cache/example.org/last@v1.0.0/LICENSE", "last license")
        result = build.run()
        assert result.returncode == 0, result.stderr
        collected = build.collected()
        assert collected["example.org/Fork@v1.0.1/LICENSE"] == "fork license"
        assert collected["example.org/last@v1.0.0/LICENSE"] == "last license"
        assert "example.org/old@v1.0.0/LICENSE" not in collected

    def test_main_module_from_a_source_archive(self, build: Build) -> None:
        build.write("src/LICENSE.md", "tool license")
        build.write("src/cronexpr/APLv2", "bundled license")
        result = build.run(str(build.root / "src"), "v0.2.52")
        assert result.returncode == 0, result.stderr
        collected = build.collected()
        assert collected["example.org/tool@v0.2.52/LICENSE.md"] == "tool license"
        assert collected["example.org/tool@v0.2.52/cronexpr/APLv2"] == "bundled license"

    def test_texts_are_readable_for_everybody(self, build: Build) -> None:
        for path in (build.root / "cache").rglob("LICENSE"):
            path.chmod(0o400)
        build.write("src/LICENSE", "tool license").chmod(0o600)
        assert build.run(str(build.root / "src"), "v1").returncode == 0
        for path in build.licenses.rglob("*"):
            assert path.stat().st_mode & 0o005 == (0o005 if path.is_dir() else 0o004), path


class TestStop:
    @pytest.mark.parametrize(
        "name",
        ["license_check.py", "LICENSE.csv", "licenses.toml", "license-tool", "tool-LICENSE", "LICENSE.md.py"],
    )
    def test_unrelated_file_is_neither_a_license_nor_copied(self, build: Build, name: str) -> None:
        build.compiled("dep\texample.org/second\tv1.0.0\th1:abc=")
        path = f"example.org/second@v1.0.0/{name}"
        build.write(f"cache/{path}", "import sys")
        result = build.run()
        assert result.returncode == 1
        assert "example.org/second@v1.0.0 has no license text" in result.stderr
        assert path not in build.collected()

    @pytest.mark.parametrize(
        "files",
        [
            {"README.md": "MIT"},
            {"NOTICE": "a notice is no license"},
            {"LICENSE": ""},
            {"LICENSE": " \n\n"},
            {"internal/other/LICENSE": "license of bundled code only"},
            {"license.go": "package license"},
        ],
        ids=["none", "notice", "empty", "blank", "bundled", "source"],
    )
    def test_module_without_a_license_text(self, build: Build, files: dict[str, str]) -> None:
        build.compiled("dep\tgithub.com/Some/module\tv1.2.3\th1:abc=")
        for name, text in files.items():
            build.write(f"cache/github.com/!some/module@v1.2.3/{name}", text)
        result = build.run()
        assert result.returncode == 1
        assert "github.com/Some/module@v1.2.3 has no license text" in result.stderr

    @pytest.mark.parametrize("line", ["=>\t../fork\t(devel)\t", "=>\texample.org/missing\tv1.0.0\th1:abc="])
    def test_module_that_is_not_in_the_cache(self, build: Build, line: str) -> None:
        build.compiled("dep\texample.org/old\tv1.0.0", line)
        build.write("cache/example.org/old@v1.0.0/LICENSE", "old license")
        result = build.run()
        assert result.returncode == 1
        assert line.split("\t")[1] in result.stderr

    def test_main_module_without_a_license_text(self, build: Build) -> None:
        build.write("src/main.go", "package main")
        result = build.run(str(build.root / "src"), "v0.2.52")
        assert result.returncode == 1
        assert "example.org/tool@v0.2.52 has no license text" in result.stderr

    def test_go_without_a_license_text(self, build: Build) -> None:
        (build.root / "go" / "LICENSE").unlink()
        result = build.run()
        assert result.returncode == 1
        assert "go@1.27.5 has no license text" in result.stderr

    def test_program_that_go_cannot_read(self, build: Build) -> None:
        build.program.unlink()
        result = build.run()
        assert result.returncode != 0
        assert f"go: cannot read {build.program}" in result.stderr
        assert not build.licenses.exists()

    def test_program_without_modules(self, build: Build) -> None:
        build.write("buildinfo", f"{build.program}: go1.27.5\n")
        result = build.run()
        assert result.returncode == 1
        assert "names no modules" in result.stderr


class TestDockerfile:
    """Every Go program of the image goes through the script, and its texts reach the final stage."""

    @staticmethod
    def _stages() -> dict[str, str]:
        text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        text = re.sub(r"^#.*\n", "", text, flags=re.MULTILINE).replace("\\\n", " ")
        return {
            match.group(1): match.group(0)
            for match in re.finditer(r"^FROM [^\n]* AS (\w+)\n.*?(?=^FROM |\Z)", text, re.MULTILINE | re.DOTALL)
        }

    def test_texts_of_every_program_are_in_the_image(self) -> None:
        stages = self._stages()
        programs = {
            name: re.findall(r" -o /out/(\S+) ", stage) for name, stage in stages.items() if "go build" in stage
        }
        assert programs == {"supercronic": ["supercronic"], "caddy": ["caddy"]}
        for name, stage in ((name, stages[name]) for name in programs):
            # The script comes after the compiler, so a change of it does not compile the program again.
            _, _, after_build = stage.partition(f" -o /out/{name} ")
            assert "\nCOPY scripts/collect-go-licenses.sh " in after_build, name
            assert f"collect-go-licenses.sh /out/{name} /out/licenses" in after_build, name
            assert f"\nCOPY --from={name} /out/licenses/ /usr/share/licenses/\n" in stages["final"], name

    def test_source_archive_is_named_as_the_main_module(self) -> None:
        """supercronic is built from its archive, so its own license is in no module folder."""
        stage = self._stages()["supercronic"]
        assert 'collect-go-licenses.sh /out/supercronic /out/licenses /src "$SUPERCRONIC_VERSION"\n' in stage

    def test_script_reaches_the_build(self) -> None:
        ignored = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        assert [line for line in ignored if line.startswith(("scripts", "*.sh"))] == []
