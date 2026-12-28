# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for rules of the GitHub workflows that zizmor doesn't check."""

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"

pytestmark = pytest.mark.skipif(
    not WORKFLOWS.is_dir(), reason="the sdist leaves out .github"
)


def _jobs(workflow: str) -> dict[str, str]:
    """Split a workflow into its jobs.

    Args:
        workflow: The workflow's file name.

    Returns:
        The text of each job, by job ID.
    """
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    _, jobs = text.split("\njobs:\n")
    _, *parts = re.split(r"^  ([\w-]+):\n", jobs, flags=re.MULTILINE)
    return dict(zip(parts[::2], parts[1::2], strict=True))


def _needs(job: str) -> set[str]:
    """Read a job's ``needs``, in either YAML list style.

    Args:
        job: The job's text.

    Returns:
        The IDs of the jobs that it needs.
    """
    match = re.search(r"^    needs:(.*(?:\n      - .*)*)", job, flags=re.MULTILINE)
    return set(re.findall(r"[\w-]*\w", match[1])) if match else set()


def test_ci_passed_needs_every_other_job() -> None:
    """A job that isn't listed could fail without blocking a merge."""
    jobs = _jobs("test.yml")

    assert _needs(jobs.pop("ci-passed")) == set(jobs)


def test_unlocked_dependencies_cannot_change_the_release() -> None:
    """Only a job that can't pass files on installs the wheel's dependencies."""
    jobs = _jobs("release.yml")

    installers = {name for name, job in jobs.items() if "uv pip install" in job}
    assert installers == {"smoke-test"}
    assert "upload-artifact" not in jobs["smoke-test"]
    assert _needs(jobs["github-release"]) == {"build", "smoke-test"}
