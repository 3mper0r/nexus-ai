"""Production images run the toolchain the project is locked and tested on.

Regression (post-M6 CI): a Dependabot base-image bump to Node 26 passed CI although
package.json allows only Node 24, because web.Dockerfile ran `npm ci` without the app's
.npmrc (engine-strict). A Python 3.15 bump was refused by `uv sync --locked`, as it must be.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
DEPLOY = ROOT / "deploy"


def _base_image_versions(dockerfile: str, image: str) -> list[str]:
    text = (DEPLOY / dockerfile).read_text()
    versions = re.findall(rf"^FROM {image}:(\d+\.\d+\.\d+)-\S+@sha256:[0-9a-f]{{64}}", text, re.M)
    assert versions, f"no digest-pinned {image} base image in deploy/{dockerfile}"
    return versions


def _major_minor(version: str) -> tuple[int, int]:
    major, minor = version.split(".")[:2]
    return int(major), int(minor)


def test_api_images_use_the_locked_python_minor() -> None:
    locked = _major_minor((ROOT / ".python-version").read_text().strip())
    pyproject = (ROOT / "apps/api/pyproject.toml").read_text()
    major, minor = locked
    assert f'requires-python = ">={major}.{minor},<{major}.{minor + 1}"' in pyproject
    for version in _base_image_versions("api.Dockerfile", "python"):
        assert _major_minor(version) == locked, f"python:{version} is not Python {locked}"


def test_web_images_use_the_locked_node_major() -> None:
    locked_major = int((ROOT / ".nvmrc").read_text().strip().split(".")[0])
    package = (ROOT / "apps/web/package.json").read_text()
    assert f'"node": ">={locked_major}.' in package
    assert f'<{locked_major + 1}"' in package
    for version in _base_image_versions("web.Dockerfile", "node"):
        major = _major_minor(version)[0]
        assert major == locked_major, f"node:{version} is not Node {locked_major}"


def test_web_image_install_enforces_the_node_engine() -> None:
    assert re.search(r"^engine-strict=true$", (ROOT / "apps/web/.npmrc").read_text(), re.M)
    lines = (DEPLOY / "web.Dockerfile").read_text().splitlines()
    install = next(i for i, line in enumerate(lines) if line.startswith("RUN npm ci"))
    copied_before = " ".join(line for line in lines[:install] if line.startswith("COPY "))
    assert "apps/web/.npmrc" in copied_before, "npm ci in the image must run with .npmrc"
