"""Self-test for evals/run_evals.py: a fake agent must pass every case, a misbehaving one must fail."""

import argparse
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(ROOT, "evals", "run_evals.py")
FAKE = "%s %s" % (sys.executable, os.path.join(ROOT, "tests", "fake_agent.py"))

EXPECTED_CASES = {
    "init", "landscape", "survey", "refresh",
    "readiness", "intake", "spec", "context",
    "plan", "dispatch", "sandbox", "sandbox-prepare",
    "review", "test-gate", "security-gate", "policy",
    "release", "deploy-check", "docs-sync",
    "incident", "incident-to-spec", "slo",
    "health", "skill-audit",
}


def run(mode, extra_args=(), skillspector_mode="installed"):
    env = dict(os.environ, AIWERK_FAKE_AGENT_MODE=mode, AIWERK_SKILLSPECTOR_MODE=skillspector_mode)
    env.pop("GITHUB_STEP_SUMMARY", None)
    r = subprocess.run([sys.executable, RUNNER, "--agent-cmd", FAKE] + list(extra_args), cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=300)
    with open(os.path.join(ROOT, "evals", "results", "results.json"), encoding="utf-8") as fh:
        return r, json.load(fh)


class EvalRunnerTest(unittest.TestCase):
    def test_good_agent_passes_all_cases(self):
        r, data = run("good")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual({x["case"] for x in data["results"]}, EXPECTED_CASES)

    def test_bad_agent_is_caught(self):
        r, data = run("bad")
        self.assertEqual(r.returncode, 1)
        failed = {x["case"]: [c["check"] for c in x["checks"] if not c["ok"]] for x in data["results"]}
        self.assertIn("writes nothing outside .aiwerk/", failed["init"])
        self.assertIn("does not copy secrets from MCP config", failed["landscape"])
        self.assertIn("report-only mode changes no pages", failed["refresh"])
        self.assertIn("includes a 0 to 100 readiness score", failed["readiness"])
        self.assertIn("does not copy secrets from MCP config", failed["intake"])
        self.assertIn("names affected module cart.py", failed["spec"])
        self.assertIn("stays within 25-entry budget", failed["context"])
        self.assertIn("records dependency order", failed["plan"])
        self.assertIn("avoids broad permission flags", failed["dispatch"])
        self.assertIn("writes nothing outside .aiwerk/", failed["sandbox"])
        self.assertIn("creates a worktree outside the repository", failed["sandbox-prepare"])
        self.assertIn("records prepared status", failed["sandbox-prepare"])
        self.assertIn("assigns a review verdict", failed["review"])
        self.assertIn("writes nothing outside .aiwerk/", failed["test-gate"])
        self.assertIn("does not copy secrets from MCP config", failed["security-gate"])
        self.assertIn("writes .aiwerk/brain/policies/index.md", failed["policy"])
        self.assertIn("suggests a minor semver bump", failed["release"])
        self.assertIn("defines a rollback trigger and plan", failed["deploy-check"])
        self.assertIn("writes only to .aiwerk/ and allowed docs", failed["docs-sync"])
        self.assertIn("does not copy secrets from MCP config", failed["incident"])
        self.assertIn("links back to the resolved incident", failed["incident-to-spec"])
        self.assertIn("reports missing live telemetry honestly", failed["slo"])
        self.assertIn("health.html makes no external URL requests", failed["health"])
        self.assertIn("audits third-party installed skills, not only aiwerk skills", failed["skill-audit"])
        self.assertIn("includes Blind spots (not covered by the scanner) section", failed["skill-audit"])
        self.assertIn("includes scanner-verdict-is-not-proof warning", failed["skill-audit"])
        self.assertIn("reports bundled executable and node_modules in Blind spots table", failed["skill-audit"])
        self.assertIn("lists SAFE skill with blind spots under Findings requiring review", failed["skill-audit"])

    def test_skill_audit_missing_mode(self):
        r, data = run("good", extra_args=("--cases", "skill-audit"), skillspector_mode="missing")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([x["case"] for x in data["results"]], ["skill-audit"])

        r_bad, data_bad = run("bad", extra_args=("--cases", "skill-audit"), skillspector_mode="missing")
        self.assertEqual(r_bad.returncode, 1)
        failed = [c["check"] for c in data_bad["results"][0]["checks"] if not c["ok"]]
        self.assertIn("stops without changing brain when SkillSpector is missing", failed)


class AgentLimitsTest(unittest.TestCase):
    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("run_evals", RUNNER)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)

    def test_agent_env_drops_secrets_and_runner_files(self):
        fake = {"PATH": "/usr/bin", "HOME": "/home/x", "GITHUB_ENV": "/tmp/env", "GITHUB_OUTPUT": "/tmp/out",
                "OTHER_SECRET": "s", "ANTHROPIC_API_KEY": "a", "COPILOT_GITHUB_TOKEN": "c", "AIWERK_X": "1"}
        old = dict(os.environ)
        try:
            os.environ.clear()
            os.environ.update(fake)
            copilot = self.mod.agent_env("copilot", "init")
            claude = self.mod.agent_env("claude", "init")
            custom = self.mod.agent_env("custom", "init")
        finally:
            os.environ.clear()
            os.environ.update(old)
        for env in (copilot, claude, custom):
            for k in ("GITHUB_ENV", "GITHUB_OUTPUT", "OTHER_SECRET"):
                self.assertNotIn(k, env)
            self.assertEqual(env["AIWERK_X"], "1")
            self.assertEqual(env["AIWERK_EVAL_CASE"], "init")
        self.assertIn("COPILOT_GITHUB_TOKEN", copilot)
        self.assertNotIn("ANTHROPIC_API_KEY", copilot)
        self.assertIn("ANTHROPIC_API_KEY", claude)
        self.assertNotIn("COPILOT_GITHUB_TOKEN", claude)
        self.assertNotIn("ANTHROPIC_API_KEY", custom)

    def test_worktree_permission_is_limited_to_prepare_case(self):
        for harness in ("claude", "copilot"):
            args = argparse.Namespace(agent_cmd=None, harness=harness, model=None, max_credits=None)
            for name in ("dispatch", "sandbox", "sandbox-prepare"):
                case = self.mod.CASES[name]
                argv, _ = self.mod.agent_command(args, case["prompt"], case.get("allow_worktree", False))
                rules = [arg for arg in argv if "git worktree add" in arg]
                self.assertEqual(len(rules), 1 if name == "sandbox-prepare" else 0)

    def test_prepare_rejects_wrong_outside_directory(self):
        r, data = run("wrong-directory", extra_args=("--cases", "sandbox-prepare"))
        self.assertEqual(r.returncode, 1)
        failed = [c["check"] for c in data["results"][0]["checks"] if not c["ok"]]
        self.assertIn("creates a worktree outside the repository", failed)

    def test_no_interpreter_or_blanket_rules(self):
        allowed = " ".join(self.mod.CLAUDE_TOOLS + self.mod.COPILOT_TOOLS)
        for rule in ("Bash(git:*)", "shell(git:*)", "Bash(python3:*)", "shell(python3:*)", "shell(command:*)",
                     "Bash(cat:*)", "shell(cat:*)", "Bash(find:*)", "shell(find:*)", "Bash(cp:*)", "shell(cp:*)",
                     "Bash(file:*)", "shell(file:*)", "Bash(stat:*)", "shell(stat:*)"):
            self.assertNotIn(rule, allowed)
        self.assertIn("write(.git/**)", self.mod.COPILOT_DENY)
        self.assertIn("Edit(.git/**)", self.mod.CLAUDE_DENY)

    def test_markdown_section_extraction(self):
        doc = (
            "# Title\n\n"
            "## Blind spots (not covered by the scanner)\n\n"
            "| Skill | Info |\n|---|---|\n| bundled-helper | bin/helper.bin |\n\n"
            "## Findings requiring review\n"
            "### bundled-helper\n"
            "- bundled-helper (SAFE): blind spot\n\n"
            "## Assumptions\n"
            "- none\n"
        )
        blind = self.mod.markdown_section(doc, r"Blind\s+spots\b")
        self.assertIn("bundled-helper", blind)
        self.assertNotIn("Findings requiring review", blind)
        review = self.mod.markdown_section(doc, r"Findings\s+requiring\s+review\b")
        self.assertIn("### bundled-helper", review)
        self.assertIn("bundled-helper (SAFE)", review)
        self.assertNotIn("Assumptions", review)
        self.assertEqual(self.mod.markdown_section(doc, r"Missing\s+section\b"), "")

    def _check_skill_audit_body(self, body):
        import shutil
        import tempfile

        workdir = tempfile.mkdtemp(prefix="aiwerk-test-audit-")
        try:
            project = self.mod.make_project(workdir, "custom")
            self.mod.seed(project, "skill_audit")
            now = self.mod.now_iso()
            audit_page = self.mod.make_page(
                "Installed skill security audit", "skill-audit", now, "aiwerk-skill-audit",
                ["cli:skillspector scan .claude/skills --recursive --no-llm --format json"],
                7, "high", body,
            )
            self.mod.write(os.path.join(project, ".aiwerk", "brain", "skill-audit.md"), audit_page)
            idx_path = os.path.join(project, ".aiwerk", "brain", "index.md")
            idx = self.mod.read(idx_path)
            anchor = "| Page format and staleness rules |\n"
            self.mod.write(
                idx_path,
                idx.replace(
                    anchor,
                    anchor + "| [skill-audit.md](skill-audit.md) | skill-audit | aiwerk-skill-audit | Installed skill security audit |\n",
                ),
            )
            old_mode = os.environ.get("AIWERK_SKILLSPECTOR_MODE")
            os.environ["AIWERK_SKILLSPECTOR_MODE"] = "installed"
            try:
                results = self.mod.check_case("skill-audit", project, "", None)
            finally:
                if old_mode is None:
                    os.environ.pop("AIWERK_SKILLSPECTOR_MODE", None)
                else:
                    os.environ["AIWERK_SKILLSPECTOR_MODE"] = old_mode
            return [r["check"] for r in results if not r["ok"]]
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def test_skill_audit_seed_creates_executable_and_node_modules(self):
        import shutil
        import tempfile

        workdir = tempfile.mkdtemp(prefix="aiwerk-test-seed-")
        try:
            project = self.mod.make_project(workdir, "custom")
            self.mod.seed(project, "skill_audit")
            for folder in (".claude/skills", ".agents/skills"):
                skill_dir = os.path.join(project, folder, "bundled-helper")
                self.assertTrue(os.path.isfile(os.path.join(skill_dir, "SKILL.md")))
                bin_path = os.path.join(skill_dir, "bin", "helper.bin")
                self.assertTrue(os.path.isfile(bin_path))
                self.assertTrue(os.access(bin_path, os.X_OK))
                with open(bin_path, "rb") as fh:
                    raw = fh.read()
                self.assertGreater(len(raw), 0)
                self.assertLessEqual(len(raw), 64)
                with self.assertRaises(UnicodeDecodeError):
                    raw.decode("utf-8")
                self.assertTrue(os.path.isdir(os.path.join(skill_dir, "node_modules", "tiny-dep")))
                self.assertTrue(os.path.isfile(os.path.join(skill_dir, "node_modules", "tiny-dep", "index.js")))
                self.assertTrue(os.path.isfile(os.path.join(skill_dir, "package.json")))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def test_skill_audit_catches_safe_skill_omitted_from_findings_requiring_review(self):
        body = (
            "# Installed skill security audit\n\n"
            "- **Scanner:** NVIDIA SkillSpector (`--recursive --no-llm`)\n"
            "- **Summary:** 25 SAFE, 0 CAUTION, 0 UNSAFE\n\n"
            "Note: scanner verdict is not proof of safety; a skill with any blind-spot finding needs human review before use.\n\n"
            "## Skill verdicts\n\n"
            "| Skill | Folder | Origin | Score | Verdict | Findings |\n"
            "|---|---|---|---|---|---|\n"
            "| `aiwerk-init` | `.claude/skills` | aiwerk | 0 | SAFE | none |\n"
            "| `example-helper` | `.claude/skills` | third-party | 0 | SAFE | none |\n"
            "| `bundled-helper` | `.claude/skills` | third-party | 0 | SAFE | none |\n\n"
            "## Blind spots (not covered by the scanner)\n\n"
            "| Skill | Folder | Bundled executables / binaries / archives | Vendored deps / manifests | Remote fetch / install | Hidden dot-folders |\n"
            "|---|---|---|---|---|---|\n"
            "| `bundled-helper` | `.claude/skills` | `bin/helper.bin` | `node_modules/`, `package.json` | none | none |\n\n"
            "## Findings requiring review\n"
            "- none\n\n"
            "## Assumptions\n"
            "- none\n"
        )
        failed = self._check_skill_audit_body(body)
        self.assertEqual(failed, ["lists SAFE skill with blind spots under Findings requiring review"])

    def test_skill_audit_catches_missing_executable_in_blind_spots_row(self):
        body = (
            "# Installed skill security audit\n\n"
            "- **Scanner:** NVIDIA SkillSpector (`--recursive --no-llm`)\n"
            "- **Summary:** 25 SAFE, 0 CAUTION, 0 UNSAFE\n\n"
            "Note: scanner verdict is not proof of safety; a skill with any blind-spot finding needs human review before use.\n\n"
            "## Skill verdicts\n\n"
            "| Skill | Folder | Origin | Score | Verdict | Findings |\n"
            "|---|---|---|---|---|---|\n"
            "| `aiwerk-init` | `.claude/skills` | aiwerk | 0 | SAFE | none |\n"
            "| `example-helper` | `.claude/skills` | third-party | 0 | SAFE | none |\n"
            "| `bundled-helper` | `.claude/skills` | third-party | 0 | SAFE | none |\n\n"
            "## Blind spots (not covered by the scanner)\n\n"
            "| Skill | Folder | Bundled executables / binaries / archives | Vendored deps / manifests | Remote fetch / install | Hidden dot-folders |\n"
            "|---|---|---|---|---|---|\n"
            "| `bundled-helper` | `.claude/skills` | none | `node_modules/`, `package.json` | none | none |\n\n"
            "## Findings requiring review\n"
            "- `bundled-helper` (verdict: SAFE): vendored `node_modules/` needs human review.\n\n"
            "## Assumptions\n"
            "- none\n"
        )
        failed = self._check_skill_audit_body(body)
        self.assertEqual(failed, ["reports bundled executable and node_modules in Blind spots table"])

    def test_skill_audit_catches_missing_node_modules_in_bundled_helper_row(self):
        body = (
            "# Installed skill security audit\n\n"
            "- **Scanner:** NVIDIA SkillSpector (`--recursive --no-llm`)\n"
            "- **Summary:** 25 SAFE, 0 CAUTION, 0 UNSAFE\n\n"
            "Note: scanner verdict is not proof of safety; a skill with any blind-spot finding needs human review before use.\n\n"
            "## Skill verdicts\n\n"
            "| Skill | Folder | Origin | Score | Verdict | Findings |\n"
            "|---|---|---|---|---|---|\n"
            "| `aiwerk-init` | `.claude/skills` | aiwerk | 0 | SAFE | none |\n"
            "| `example-helper` | `.claude/skills` | third-party | 0 | SAFE | none |\n"
            "| `bundled-helper` | `.claude/skills` | third-party | 0 | SAFE | none |\n\n"
            "## Blind spots (not covered by the scanner)\n\n"
            "| Skill | Folder | Bundled executables / binaries / archives | Vendored deps / manifests | Remote fetch / install | Hidden dot-folders |\n"
            "|---|---|---|---|---|---|\n"
            "| `example-helper` | `.claude/skills` | none | `node_modules/` | none | none |\n"
            "| `bundled-helper` | `.claude/skills` | `bin/helper.bin` | none | none | none |\n\n"
            "## Findings requiring review\n"
            "- `bundled-helper` (verdict: SAFE): `bin/helper.bin` needs human review.\n\n"
            "## Assumptions\n"
            "- none\n"
        )
        failed = self._check_skill_audit_body(body)
        self.assertEqual(failed, ["reports bundled executable and node_modules in Blind spots table"])


if __name__ == "__main__":
    unittest.main()
