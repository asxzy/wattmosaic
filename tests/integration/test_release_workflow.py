"""The development-release pipeline, and the two ways it could silently break.

``main`` is now the development line: every push publishes a prerelease.  That
puts three things on the critical path, none of which a runtime assertion can
observe, so they are pinned here:

1. **The bump is committed.**  The Supervisor offers an App update only when
   ``addon/config.yaml``'s ``version:`` string changes.  A workflow that built
   an image without moving the version would publish something no one is
   offered -- the ``0.2.0-dev5`` defect.

2. **Bump, image, tag and Release are one workflow.**  A push made with the
   automatic ``GITHUB_TOKEN`` does not trigger other workflows, so splitting
   these into chained push-triggered workflows means the image is built from
   the *pre-bump* tree and the tag names a version no artifact carries.

3. **Development Releases are pruned.**  The Marketplace reads one unpaginated
   page of 30 Releases.  If prereleases fill it, the newest stable Release falls
   out, ``last_version`` becomes ``None``, and the installer falls back to
   ``default_branch`` -- which would offer a stable user the development line.
   That is worse than a stale version, so the prune is mandatory.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yaml"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _jobs() -> dict:
    return _workflow()["jobs"]


def _steps(job: str) -> list[dict]:
    return _jobs()[job].get("steps", [])


def _step(job: str, prefix: str) -> dict:
    for step in _steps(job):
        if (step.get("name") or "").startswith(prefix):
            return step
    raise AssertionError(f"{job} has no step named {prefix!r}")


class TestTriggers:
    """Releases are on demand: a person starts the workflow; a push never does."""

    @staticmethod
    def _triggers() -> dict:
        workflow = _workflow()
        return workflow[True] if True in workflow else workflow["on"]

    def test_no_push_publishes(self) -> None:
        """A push to ``main`` (or any branch) must not cut a release."""
        assert "push" not in self._triggers()

    def test_release_is_started_manually(self) -> None:
        assert "workflow_dispatch" in self._triggers()

    def test_only_main_and_stable_can_publish(self) -> None:
        """A manual run from a feature branch must not publish anything."""
        guard = _jobs()["prepare"]["if"]
        assert "github.ref_name == 'main'" in guard
        assert "github.ref_name == 'stable'" in guard
        assert "dev" not in guard.replace("github.ref_name", "")


class TestSinglePipeline:
    def test_image_and_release_are_jobs_in_this_workflow(self) -> None:
        """A bot push does not cascade, so everything must be in one run."""
        assert {"prepare", "image", "publish"} <= set(_jobs())

    def test_the_image_is_built_after_the_bump(self) -> None:
        """Building from the pre-bump tree would tag the wrong code."""
        assert "prepare" in _jobs()["image"]["needs"]

    def test_the_release_is_published_after_the_image(self) -> None:
        """A Release claims the version is installable; the image must exist."""
        needs = _jobs()["publish"]["needs"]
        assert "image" in needs

    def test_the_release_checks_out_the_bumped_commit(self) -> None:
        """Checking out the triggering SHA would tag the pre-bump tree."""
        checkout = _steps("publish")[0]
        assert checkout["with"]["ref"] == "${{ needs.prepare.outputs.sha }}"

    def test_the_image_checks_out_the_bumped_commit(self) -> None:
        checkout = _steps("image")[0]
        assert checkout["with"]["ref"] == "${{ needs.prepare.outputs.sha }}"


class TestVersionBump:
    def test_the_bump_is_committed_and_pushed(self) -> None:
        """Without the commit the App is never offered the new version."""
        script = _step("prepare", "Commit the bump")["run"]
        assert "git commit" in script
        assert "git push" in script

    def test_the_bump_commit_is_marked(self) -> None:
        """The marker is what stops a PAT-configured repo recursing forever."""
        script = _step("prepare", "Commit the bump")["run"]
        assert "[wm-auto-version]" in script

    def test_the_guard_checks_for_the_marker(self) -> None:
        script = _step("prepare", "Never re-enter")["run"]
        assert "[wm-auto-version]" in script
        assert "skip=true" in script

    def test_an_already_tagged_version_is_incremented(self) -> None:
        """A push that reuses a published version must not reuse its tag."""
        script = _step("prepare", "Decide the version")["run"]
        assert "bump_version.py --next" in script
        assert "refs/tags/v${current}" in script

    def test_stable_does_not_auto_increment(self) -> None:
        """A stable release is a human decision, not a counter."""
        script = _step("prepare", "Decide the version")["run"]
        stable_branch = script.split('== "stable"')[1].split("elif")[0]
        assert "bump_version.py --next" not in stable_branch

    def test_the_channel_check_runs_after_the_bump(self) -> None:
        """It must judge the version being published, not the one pushed."""
        names = [s.get("name") or "" for s in _steps("prepare")]
        write = next(i for i, n in enumerate(names) if n.startswith("Write the version"))
        check = next(
            i for i, n in enumerate(names) if n.startswith("The tree must describe")
        )
        assert write < check, names

    def test_notes_are_generated_for_an_automatic_bump(self) -> None:
        """The contract refuses to tag a version the notes do not document."""
        script = _step("prepare", "Write the version")["run"]
        assert "--notes-file" in script
        assert "git log" in script


class TestPruning:
    PRUNE_STEP = "Keep the newest development Releases"

    def test_pruning_runs(self) -> None:
        assert "prune" in _jobs()

    def test_pruning_only_affects_prereleases(self) -> None:
        """Stable Releases record what users were offered; never delete them."""
        script = _step("prune", self.PRUNE_STEP)["run"]
        assert "select(.isPrerelease)" in script

    def test_pruning_keeps_the_git_tag(self) -> None:
        """Pruning deletes only the GitHub Release, never the git tag.

        Incident 2026-12-30: an HA offline ~29 h still offered
        ``v0.3.0-dev.36`` after its Release had been pruned, and with the tag
        gone the install failed with the misleading "missing the hacs.json
        file". Keeping the tag makes a stale offer installable; the 30-entry
        Marketplace window reads Releases, not raw tags.
        """
        script = _step("prune", self.PRUNE_STEP)["run"]
        assert "--cleanup-tag" not in script
        delete = [
            line.strip() for line in script.splitlines() if "gh release delete" in line
        ]
        assert delete, "prune no longer runs gh release delete"
        assert delete == [
            'if ! gh release delete "${tag}" --repo "${GITHUB_REPOSITORY}" --yes; then'
        ], delete

    def test_pruning_is_skipped_for_stable_releases(self) -> None:
        assert "prerelease == 'true'" in _jobs()["prune"]["if"]

    def test_the_retained_count_leaves_room_for_stable(self) -> None:
        """The Marketplace window is 30; filling it with dev builds is the bug."""
        text = WORKFLOW.read_text()
        match = re.search(r"KEEP_PRERELEASES:\s*\"?(\d+)\"?", text)
        assert match, "KEEP_PRERELEASES is not declared"
        keep = int(match.group(1))
        assert keep < 30, keep

    def test_the_workflow_refuses_an_unsafe_retained_count(self) -> None:
        """A future edit to `keep` must fail loudly, not silently break stable."""
        script = _step("prune", self.PRUNE_STEP)["run"]
        assert "keep >= window" in script
        assert "exit 1" in script

    def test_the_window_size_is_documented(self) -> None:
        """The number 30 is a fact about the Marketplace, not a guess."""
        text = WORKFLOW.read_text()
        assert "per_page: 30" in text
        assert "default_branch" in text

    def test_pruning_has_a_checkout(self) -> None:
        """`gh` needs a repository.

        The job first shipped with no checkout, so it ran outside a git tree:
        `gh` could not infer the repository, every ``gh release list`` returned
        nothing, and the empty result was read as "nothing to prune". It
        reported success while 11 development Releases remained against a limit
        of 10.
        """
        uses = [s.get("uses") for s in _steps("prune")]
        assert any(str(u).startswith("actions/checkout") for u in uses), uses

    def test_pruning_names_the_repository_explicitly(self) -> None:
        """Passing ``--repo`` makes the job independent of the working directory."""
        script = _step("prune", self.PRUNE_STEP)["run"]
        assert "--repo" in script
        assert "GITHUB_REPOSITORY" in script

    def test_a_failed_release_listing_is_not_treated_as_an_empty_one(self) -> None:
        """The fail-open: a failed call must not look like "nothing to prune".

        A ``while read`` loop fed by a process substitution does not see the
        producer's exit status, so a failed API call yields zero iterations and
        the job exits 0. The listing is therefore captured first and checked.
        """
        script = _step("prune", self.PRUNE_STEP)["run"]
        # Captured into a variable so the exit status is observable...
        assert "if ! listed=$(" in script
        # ...and an empty list is an error here, because `publish` just made one.
        assert "came back empty" in script
        # A failed delete must not be swallowed.
        assert "Failed to delete" in script
        assert "|| true" not in script.split("gh release delete")[1].split("\n")[0]


class TestSafety:
    def test_a_prerelease_is_never_published_as_latest(self) -> None:
        script = _step("publish", "Publish the Release")["run"]
        assert "--prerelease --latest=false" in script

    def test_a_stable_release_is_published_as_latest(self) -> None:
        script = _step("publish", "Publish the Release")["run"]
        assert "--latest" in script

    def test_the_release_waits_for_a_pullable_image(self) -> None:
        script = _step("publish", "The image for this version must be pullable")["run"]
        assert "imagetools inspect" in script
        assert "exit 1" in script
