import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

import yaml

from ftc import common


ROOT = Path(common.__file__).resolve().parents[1]
SETTINGS = ROOT / "deploy/ftc.yaml"


class SettingsTests(unittest.TestCase):
    def load(self, settings):
        with patch("builtins.open", mock_open(read_data=yaml.safe_dump(settings))):
            return common.load_config(SETTINGS)

    def test_defaults(self):
        self.assertEqual(self.load({}).get("per_document_timeout"), 7200)

    def test_shipped_settings(self):
        cfg = common.load_config(SETTINGS)
        self.assertFalse(cfg["config_errors"])
        self.assertEqual(cfg.get("per_document_timeout"), 7200)
        self.assertEqual(yaml.safe_load(SETTINGS.read_text("utf-8")).get("per_document_timeout"), 7200)

    def test_invalid_settings(self):
        bad = {
            "workers": [0, 9],
            "per_file_timeout": [9, 7201],
            "per_document_timeout": [59, 86401],
            "ocr.dpi": [99, 601],
            "ocr.min_chars": [-1, 10001],
            "ocr.low_confidence": [-1, 101],
            "ocr_daytime_max_pages": [-1],
            "scan_minutes": [0],
            "settle_seconds": [-1],
            "max_attempts": [0],
            "retire_guard_min": [-1],
            "retire_guard_max": [-1],
            "max_unzipped_mb": [0],
            "health_max_age_minutes": [0],
        }
        for values in bad.values():
            values.append(100.5)
        bad.update({
            "max_file_mb": [0, 2000.1, float("nan")],
            "retire_guard_ratio": [float("inf")],
        })
        for values in bad.values():
            values.extend([True, "true", "100"])
            if -1 not in values:
                values.append(-1)
        bad.update({
            "require_mounts": ["true", "false", 1],
            "ocr.languages": ["", "eng ara", "eng1", "+", "eng+", False],
            "ocr": ["eng", None],
            "timezone": ["Unknown/Zone", "/UTC", None, 1],
        })
        for name, values in bad.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    key, _, field = name.partition(".")
                    with self.assertRaises(SystemExit) as error:
                        self.load({key: {field: value} if field else value})
                    message = str(error.exception)
                    self.assertIn(name, message)
                    self.assertIn(repr(value), message)
                    self.assertIn("Use ", message)

    def test_limits(self):
        for seconds, size in [(60, 0.5), (86400, 2000)]:
            cfg = self.load({"per_document_timeout": seconds, "max_file_mb": size, "settle_seconds": 0})
            self.assertEqual(cfg["per_document_timeout"], seconds)
            self.assertEqual(cfg["max_file_mb"], size)
            self.assertEqual(cfg["settle_seconds"], 0)
        with self.assertRaises(SystemExit):
            self.load({"per_document_timeout": 86401, "max_file_mb": 2000})


class DeploymentTests(unittest.TestCase):
    def test_service_limits(self):
        for filename in ("compose.yaml", "install-limited.yaml"):
            services = yaml.safe_load((ROOT / "deploy" / filename).read_text("utf-8"))["services"]
            for name, limit in (("worker", 1024), ("web", 256)):
                service = services[name]
                with self.subTest(filename=filename, service=name, setting="pids_limit"):
                    self.assertEqual(service.get("pids_limit"), limit)
                with self.subTest(filename=filename, service=name, setting="deploy pids"):
                    # 1.11.1: newer Docker Compose stops when the two PID limits differ, and a missing one differs
                    self.assertEqual(service["deploy"]["resources"]["limits"].get("pids"), limit)
                with self.subTest(filename=filename, service=name, setting="init"):
                    self.assertIs(service.get("init"), True)
                with self.subTest(filename=filename, service=name, setting="logging"):
                    self.assertEqual(service.get("logging"), {
                        "driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}
                    })

    def test_workflows_discover_all_tests(self):
        for filename in ("tests.yml", "release.yml"):
            with self.subTest(filename=filename):
                path = ROOT / ".github/workflows" / filename
                self.assertTrue(path.is_file())
                workflow = yaml.load(path.read_text("utf-8"), Loader=yaml.BaseLoader)
                if filename == "tests.yml":
                    self.assertEqual(workflow["on"]["push"]["branches"], ["**"])
                    self.assertIn("pull_request", workflow["on"])
                commands = [step.get("run", "") for job in workflow["jobs"].values()
                            for step in job["steps"]]
                if filename == "release.yml":
                    self.assertTrue(any("docker run --rm --init" in cmd for cmd in commands))
                self.assertTrue(any("python3 -m unittest discover -s tests -p 'test_*.py'" in cmd
                                    for cmd in commands))


class StableChannelTests(unittest.TestCase):
    """1.11.0: install-limited.yaml follows the tag "stable", so TrueNAS can show Update available. The build moves it
    only to the newest version."""

    def step(self):
        workflow = yaml.load((ROOT / ".github/workflows/release.yml").read_text("utf-8"), Loader=yaml.BaseLoader)
        steps = workflow["jobs"]["release"]["steps"]
        self.assertEqual(steps[-1]["name"], "Move stable to the newest version")   # last, after every check passed
        return steps[-1]["run"]

    def test_install_follows_stable(self):
        self.assertEqual(yaml.safe_load((ROOT / "deploy/install.yaml").read_text("utf-8"))["x-image"],
                         "ghcr.io/OWNER/docweb:stable")
        self.assertEqual(yaml.safe_load((ROOT / "deploy/install-limited.yaml").read_text("utf-8"))["x-image"],
                         "ghcr.io/OWNER/docweb:stable")

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "needs bash")
    def test_only_the_newest_moves_stable(self):
        run = self.step()
        tags = "v1.9.0\nv1.10.8\nv1.11.0-rc1\nv1.11.0\nlatest\n"
        for version, moved in (("1.11.0", True), ("1.10.8", False), ("1.11.0-rc1", False)):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                for name, body in (("gh", f"printf '{tags}'"), ("docker", 'echo "$@" >> "$LOG"')):
                    tool = Path(tmp, name)
                    tool.write_text("#!/bin/sh\n" + body + "\n")
                    tool.chmod(0o755)
                log = Path(tmp, "log")
                env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], LOG=str(log), VERSION=version,
                           REPO="someone/docweb", IMAGE=f"ghcr.io/someone/docweb:{version}", GITHUB_REPOSITORY="someone/docweb")
                subprocess.run(["bash", "-c", run], env=env, check=True, capture_output=True)
                pushed = log.read_text() if log.exists() else ""
                self.assertEqual("push ghcr.io/someone/docweb:stable" in pushed, moved)


class ReleaseApprovalTests(unittest.TestCase):
    """1.15.0: nothing is published before the owner approved. GitHub holds back a job that names a protected environment."""

    def test_every_job_that_can_publish_waits(self):
        jobs = yaml.load((ROOT / ".github/workflows/release.yml").read_text("utf-8"), Loader=yaml.BaseLoader)["jobs"]
        self.assertEqual({name: job.get("environment") for name, job in jobs.items()}, {"release": "release"})
        for file in (ROOT / ".github/workflows").glob("*.yml"):
            if file.name != "release.yml":
                self.assertNotRegex(file.read_text("utf-8"), r"(packages|contents): write|docker push|gh release (create|upload)")

    @unittest.skipUnless(shutil.which("awk"), "needs awk")
    def test_notes_are_this_version_only(self):
        steps = yaml.load((ROOT / ".github/workflows/release.yml").read_text("utf-8"), Loader=yaml.BaseLoader)["jobs"]["release"]["steps"]
        run = next(s["run"] for s in steps if s.get("name") == "Publish release")
        lines = "\n".join(line for line in run.splitlines() if "notes.md" in line and "gh release" not in line)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "CHANGELOG.md").write_text("# Changelog\n\n## 1.2.10 (x)\n\nten\n\n## 1.2.1 (x)\n\none\n\n## 1.2.0 (x)\n\nzero\n", "utf-8")
            for version, expected in (("1.2.1", "one"), ("1.2.10", "ten"), ("9.9.9", "Changes: see CHANGELOG.md.")):
                subprocess.run(["sh", "-ec", lines], cwd=tmp, check=True, env=dict(os.environ, VERSION=version))
                self.assertEqual(Path(tmp, "notes.md").read_text("utf-8").split("To install")[0].strip(), expected)


class InstallFormReleaseTests(unittest.TestCase):
    """1.12.0: the install form is attached to a release and shown as a web page only after the release was built."""

    def workflow(self, name):
        return yaml.load((ROOT / ".github/workflows" / name).read_text("utf-8"), Loader=yaml.BaseLoader)

    def test_release_puts_the_text_into_the_form(self):
        run = next(s["run"] for s in self.workflow("release.yml")["jobs"]["release"]["steps"] if s.get("name") == "Publish release")
        command = next(line for line in run.splitlines() if line.startswith("python3 -c"))
        self.assertIn("upload \"$GITHUB_REF_NAME\" install-form.html install.yaml install-limited.yaml", run)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "deploy").mkdir()
            shutil.copy(ROOT / "deploy/install-form.html", Path(tmp, "deploy"))
            text = (ROOT / "deploy/install-limited.yaml").read_text("utf-8").replace("ghcr.io/OWNER/", "ghcr.io/someone/")
            Path(tmp, "install-limited.yaml").write_text(text, "utf-8")
            subprocess.run(["sh", "-c", command], cwd=tmp, check=True)
            page = Path(tmp, "install-form.html").read_text("utf-8")
        self.assertNotIn("__INSTALL_YAML__", page)
        self.assertNotIn("</script", text.lower())
        self.assertIn(text, page)

    def test_page_waits_for_a_complete_release_and_stays_off_when_private(self):
        job = self.workflow("pages.yml")["jobs"]["page"]
        self.assertIn("workflow_run.conclusion == 'success'", job["if"])
        self.assertIn("!github.event.repository.private", job["if"])


class LineEndingTests(unittest.TestCase):
    """1.11.0: a file saved with Windows line endings stopped the release build, because grep on Linux did not
    match the line end. Every text file of the package ends its lines with LF only."""

    def test_no_windows_line_endings(self):
        crlf = [str(f.relative_to(ROOT)) for f in ROOT.rglob("*")
                if f.is_file() and f.suffix not in (".png", ".pdf", ".woff2", ".ico", ".pyc") and ".git" not in f.parts
                and b"\r\n" in f.read_bytes()]
        self.assertEqual(crlf, [])
