"""Checks the Streamlit runtime configuration and deprecated Streamlit APIs.

`.streamlit/config.toml` is not incidental: the Dockerfile copies it into the
runtime stage explicitly, and it carries both the pinned dark theme and the
upload limit. Neither can be set from application code — Streamlit reads server
options before the script starts — so they are pinned down here instead.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.metadata
import re
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version
from starlette.requests import Request

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CONFIG = _REPO_ROOT / ".streamlit" / "config.toml"

# Default upload limit in MB. Overridable through the environment variable
# STREAMLIT_SERVER_MAX_UPLOAD_SIZE or the --server.maxUploadSize startup flag.
EXPECTED_MAX_UPLOAD_SIZE_MB = 250


def _config() -> dict:
    with _CONFIG.open("rb") as fh:
        return tomllib.load(fh)


def test_config_file_exists():
    assert _CONFIG.is_file(), f"{_CONFIG} is missing"


def test_max_upload_size_default():
    """The default is 250 MB rather than Streamlit's own 200 MB."""
    assert _config()["server"]["maxUploadSize"] == EXPECTED_MAX_UPLOAD_SIZE_MB


def test_theme_stays_dark():
    """The custom CSS in app.py assumes a dark theme."""
    assert _config()["theme"]["base"] == "dark"


def test_compose_publishes_the_port_on_localhost_only():
    """The app has no authentication: on 0.0.0.0 anyone who reaches the host
    can run the pipeline. Opening it up is a deliberate edit (see README)."""
    compose = (_REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
    ports = re.findall(r'^\s*-\s*"([^"]*8501[^"]*)"', compose, flags=re.MULTILINE)
    assert ports == ["127.0.0.1:8501:8501"]


def _stages(dockerfile: str) -> dict[str, str]:
    """The Dockerfile split into its stages, by `FROM ... AS <name>`."""
    stages: dict[str, str] = {}
    name = None
    for line in dockerfile.splitlines():
        match = re.match(r"\s*FROM\s+\S+\s+AS\s+(\S+)", line, re.IGNORECASE)
        if match:
            name = match.group(1)
            stages[name] = ""
        elif name is not None:
            stages[name] += line + "\n"
    return stages


def _copied(stage: str) -> set[str]:
    """Sources of every COPY in a stage (the last argument is the target)."""
    sources: set[str] = set()
    for line in stage.splitlines():
        parts = line.split()
        if parts and parts[0].upper() == "COPY":
            sources.update(p.rstrip("/") for p in parts[1:-1] if not p.startswith("--"))
    return sources


def _repo_imports(module: str, seen: set[str] | None = None) -> set[str]:
    """Repo modules `module` imports, transitively (read from the source)."""
    seen = set() if seen is None else seen
    tree = ast.parse((_REPO_ROOT / f"{module}.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        else:
            continue
        for root in (n.split(".")[0] for n in names):
            if root not in seen and (_REPO_ROOT / f"{root}.py").is_file():
                seen.add(root)
                _repo_imports(root, seen)
    return seen


def _missing_in_runtime(dockerfile: str) -> set[str]:
    """What the runtime image needs to run app.py but does not copy."""
    needed = {"app.py", ".streamlit"} | {f"{m}.py" for m in _repo_imports("app")}
    return needed - _copied(_stages(dockerfile).get("runtime", ""))


def test_runtime_stage_ships_the_app():
    """Without its modules the app does not start, without .streamlit/ it runs
    in the light theme with the upload default. The runtime stage is what
    compose builds - CI builds it too, but this names the missing file."""
    dockerfile = (_REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert _missing_in_runtime(dockerfile) == set()


def test_runtime_check_looks_at_the_runtime_stage_only():
    """The earlier check searched the whole file for "COPY .streamlit/" - the
    test stage's copy of it satisfied that on its own (review N3)."""
    dockerfile = (_REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    runtime = _stages(dockerfile)["runtime"]
    stripped = dockerfile.replace(
        runtime, runtime.replace("COPY .streamlit/ ./.streamlit/", "")
    )
    assert "COPY .streamlit/" in stripped  # still there in the test stage
    assert _missing_in_runtime(stripped) == {".streamlit"}
    assert "i18n.py" in _missing_in_runtime(stripped.replace(" i18n.py", ""))


def test_no_deprecated_use_container_width_api():
    """`use_container_width` is deprecated - use `width=` instead.

    Streamlit warns on every session start and drops the parameter in an
    upcoming release; a regression would otherwise only surface in the log.
    """
    sources = ["app.py", "app_helpers.py", "i18n.py", "inlayer.py"]
    hits = [
        name for name in sources
        if "use_container_width" in (_REPO_ROOT / name).read_text(encoding="utf-8")
    ]
    assert not hits, f"deprecated use_container_width in: {hits}"


def _runtime_requirements() -> dict[str, Requirement]:
    return {
        canonicalize_name(req.name): req
        for line in (_REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
        for req in [Requirement(line)]
    }


def test_pillow_security_pin_is_installed_and_accepted_by_streamlit():
    """The pinned Streamlit release must accept the Pillow security fix."""
    requirements = _runtime_requirements()
    assert str(requirements["streamlit"].specifier) == "==1.66.1"
    assert str(requirements["pillow"].specifier) == "==13.0.0"

    installed = {
        name: importlib.metadata.version(name)
        for name in ("streamlit", "pillow")
    }
    assert all(installed[name] in requirements[name].specifier for name in installed)

    streamlit_pillow_constraints = [
        req.specifier
        for requirement in importlib.metadata.requires("streamlit") or []
        for req in [Requirement(requirement)]
        if canonicalize_name(req.name) == "pillow"
    ]
    assert streamlit_pillow_constraints
    assert all(installed["pillow"] in specifier for specifier in streamlit_pillow_constraints)


@pytest.mark.parametrize(
    ("name", "minimum"),
    [("starlette", "1.11.1"), ("python-multipart", "0.0.37"), ("urllib3", "2.8.1")],
)
def test_web_dependency_security_floor_is_declared_and_installed(name, minimum):
    assert str(_runtime_requirements()[name].specifier) == f">={minimum}"
    assert Version(importlib.metadata.version(name)) >= Version(minimum)


def test_multipart_form_decodes_utf8_field():
    """The upgraded parser accepts ordinary UTF-8 form data."""
    value = "ä" * (100 * 1024)
    body = (
        b'--form-boundary\r\nContent-Disposition: form-data; name="label"\r\n\r\n'
        + value.encode("utf-8")
        + b"\r\n--form-boundary--\r\n"
    )

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def parse():
        request = Request(
            {
                "type": "http",
                "headers": [
                    (
                        b"content-type",
                        b"multipart/form-data; boundary=form-boundary; charset=utf-8",
                    ),
                ],
            },
            receive,
        )
        async with request.form() as form:
            assert form["label"] == value

    asyncio.run(parse())
