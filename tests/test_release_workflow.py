"""The image is published only by a tag, after the tests of its commit, and knows its version."""

from pathlib import Path

import allure
import yaml

from lexiflux import __about__ as about

pytestmark = [allure.epic("Deployment"), allure.feature("Release")]

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def test_an_image_is_published_only_by_a_tag_and_only_after_the_gate():
    workflow = yaml.safe_load((WORKFLOWS / "dockerhub.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]

    # YAML 1.1 reads the key `on` as true.
    assert workflow[True] == {"push": {"tags": ["v*.*.*"]}}
    assert jobs["build"]["needs"] == "checks"
    gate = jobs["checks"]["steps"][0]["env"]["TEST_WORKFLOW"]
    assert (WORKFLOWS / gate).is_file()


def test_the_image_and_the_archive_write_the_file_the_version_is_read_from():
    written = f"> {about.RELEASE_FILE.relative_to(ROOT).as_posix()}"

    assert written in (WORKFLOWS / "dockerhub.yml").read_text(encoding="utf-8")
    assert written in (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
