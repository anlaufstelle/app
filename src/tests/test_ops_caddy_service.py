"""The ``caddy`` service runs a Caddy that is compiled into the app image (Refs #3593).

The vendor image carried a Go standard library with known vulnerabilities. Caddy is therefore built in its
own stage of the ``Dockerfile``, from the module in ``deploy/caddy``, and all four stacks start it from the
image of ``web``. The service keeps the rights, paths and volumes it had with the vendor image.
"""

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.architecture

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE = REPO_ROOT / "deploy" / "caddy"
ALL_STACKS = ("prod", "staging", "dev", "demo")
# The public snapshot ships only the production stack (Refs #1047, #2478).
STACKS = tuple(name for name in ALL_STACKS if (REPO_ROOT / f"docker-compose.{name}.yml").exists())
APP_SERVICES = ("web", "maintenance", "cron")
# Lowest versions with a fix for the findings that blocked the vendor image.
FIXED_MODULES = {"golang.org/x/net": (0, 64, 0), "github.com/klauspost/compress": (1, 20, 2)}


def _services(stack: str) -> dict:
    return yaml.safe_load((REPO_ROOT / f"docker-compose.{stack}.yml").read_text(encoding="utf-8"))["services"]


def _dockerfile() -> str:
    lines = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.startswith("#"))


def _stage(name: str) -> str:
    match = re.search(rf"^FROM [^\n]* AS {name}\n.*?(?=^FROM |\Z)", _dockerfile(), re.MULTILINE | re.DOTALL)
    assert match is not None, f"Dockerfile has no stage '{name}'"
    return match.group(0)


def _requirements() -> dict[str, str]:
    text = (MODULE / "go.mod").read_text(encoding="utf-8")
    return dict(re.findall(r"^(?:require |\t)([\w.~/-]+) (v\S+)", text, re.MULTILINE))


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


class TestBuild:
    def test_compiler_is_the_one_of_supercronic(self) -> None:
        assert _stage("caddy").splitlines()[0].replace(" AS caddy", "") == _stage("supercronic").splitlines()[
            0
        ].replace(" AS supercronic", "")

    def test_go_mod_refuses_a_compiler_with_the_known_vulnerabilities(self) -> None:
        compiler = re.search(r"golang:(\d+\.\d+\.\d+)-", _stage("caddy"))
        oldest = re.search(r"^go (\d+\.\d+\.\d+)$", (MODULE / "go.mod").read_text(encoding="utf-8"), re.MULTILINE)
        assert compiler is not None and oldest is not None
        assert (1, 27, 5) <= _version(oldest.group(1)) <= _version(compiler.group(1))

    def test_build_takes_versions_and_checksums_only_from_the_repository(self) -> None:
        stage = _stage("caddy")
        assert "COPY deploy/caddy/go.mod deploy/caddy/go.sum deploy/caddy/main.go ./" in stage
        assert "go build -mod=readonly -trimpath " in stage
        for switch in (
            "go get",
            "go mod ",
            "GOFLAGS",
            "GONOSUM",
            "GONOSUMDB",
            "GOINSECURE",
            "GOPRIVATE",
            "GOTOOLCHAIN",
        ):
            assert switch not in stage, switch

    def test_build_uses_the_tags_of_the_vendor(self) -> None:
        assert " -tags nobadger,nomysql,nopgx " in _stage("caddy")

    def test_every_required_module_has_a_checksum(self) -> None:
        sums = set((MODULE / "go.sum").read_text(encoding="utf-8").splitlines())
        known = {tuple(line.split()[:2]) for line in sums if line.split()[2].startswith("h1:")}
        requirements = _requirements()
        assert len(requirements) > 100
        assert [name for name, version in requirements.items() if (name, version) not in known] == []

    @pytest.mark.parametrize(("module", "fixed"), FIXED_MODULES.items())
    def test_modules_with_a_published_fix_are_raised(self, module: str, fixed: tuple[int, ...]) -> None:
        assert _version(_requirements()[module]) >= fixed

    def test_main_adds_nothing_to_the_standard_modules(self) -> None:
        source = (MODULE / "main.go").read_text(encoding="utf-8")
        assert re.findall(r'"(github\.com/[^"]+)"', source) == [
            "github.com/caddyserver/caddy/v2/cmd",
            "github.com/caddyserver/caddy/v2/modules/standard",
        ]

    def test_program_carries_no_file_capability(self) -> None:
        """Everybody in ``web`` could start it; without a capability it is an ordinary program there."""
        assert "COPY --from=caddy /out/caddy /usr/local/bin/caddy" in _stage("final")
        assert "setcap" not in _dockerfile()


def test_every_stack_of_the_repository_is_checked() -> None:
    assert (ALL_STACKS if (REPO_ROOT / "dev-ops").exists() else ("prod",)) == STACKS


@pytest.mark.parametrize("stack", STACKS)
class TestService:
    def test_runs_the_image_of_web(self, stack: str) -> None:
        services = _services(stack)
        caddy, web = services["caddy"], services["web"]
        assert caddy["image"] == web["image"]
        # deploy-dev.sh tells the app services from third-party images by this line.
        assert caddy.get("pull_policy") == web.get("pull_policy")

    def test_starts_caddy_instead_of_the_application(self, stack: str) -> None:
        caddy = _services(stack)["caddy"]
        # Without a path: an own image that an operator sets in an override keeps working.
        assert caddy["entrypoint"] == ["caddy"]
        assert caddy["command"] == ["run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
        assert caddy["working_dir"] == "/srv"
        assert caddy["healthcheck"] == {"disable": True}

    def test_has_the_rights_it_had_with_the_vendor_image(self, stack: str) -> None:
        caddy = _services(stack)["caddy"]
        assert caddy["user"] == "0:0"
        assert caddy["cap_drop"] == ["ALL"] and caddy["cap_add"] == ["NET_BIND_SERVICE"]
        assert caddy["security_opt"] == ["no-new-privileges:true"]
        assert caddy["read_only"] is True and "privileged" not in caddy
        assert "env_file" not in caddy

    def test_finds_the_certificates_of_existing_volumes(self, stack: str) -> None:
        caddy = _services(stack)["caddy"]
        assert {"XDG_DATA_HOME=/data", "XDG_CONFIG_HOME=/config"} <= set(caddy["environment"])
        targets = {volume.split(":")[1]: volume.split(":")[0] for volume in caddy["volumes"]}
        assert targets["/data"].startswith("caddy_data")
        assert targets["/config"].startswith("caddy_config")
        assert targets["/var/log/caddy"].startswith("caddy_logs")

    def test_new_data_volume_does_not_take_the_owner_from_the_image(self, stack: str) -> None:
        """``/data`` belongs to ``appuser`` in the image; root without DAC_OVERRIDE could not write there."""
        assert re.search(r"chown -R appuser:appuser [^\n]*/data\b", _dockerfile())
        (volume,) = [v for v in _services(stack)["caddy"]["volumes"] if v.split(":")[1] == "/data"]
        assert volume.split(":")[2:] == ["nocopy"]

    def test_the_other_app_services_gain_no_right(self, stack: str) -> None:
        services = _services(stack)
        for name in (name for name in APP_SERVICES if name in services):
            assert services[name]["cap_drop"] == ["ALL"], name
            assert "cap_add" not in services[name] and "user" not in services[name], name
            assert services[name]["security_opt"] == ["no-new-privileges:true"], name
