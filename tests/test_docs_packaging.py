"""Verification tests for docs-pack deliverables (SKILL.md, packaging spec, README, CI, and CLI/MCP consistency)."""

from __future__ import annotations

import ast
import os
import tempfile
import unittest
from pathlib import Path

import yaml

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

import translate_epub
import sumiwataru
from sumiwataru.config import PROVIDER_PRESETS, STYLE_PRESETS, load_env_file
from sumiwataru.mcp_server import SERVER_VERSION, TOOLS_SPEC

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestDocsAndPackaging(unittest.TestCase):
    def test_three_skill_files_identical_and_match_real_tools_and_cli(self) -> None:
        skill_paths = [
            REPO_ROOT / "skills" / "sumiwataru-translate" / "SKILL.md",
            REPO_ROOT / ".claude" / "skills" / "sumiwataru-translate" / "SKILL.md",
            REPO_ROOT / ".agents" / "skills" / "sumiwataru-translate" / "SKILL.md",
        ]
        for p in skill_paths:
            self.assertTrue(p.is_file(), f"Missing skill file: {p}")
        contents = [p.read_bytes().decode("utf-8").replace("\r\n", "\n") for p in skill_paths]
        self.assertEqual(contents[0], contents[1])
        self.assertEqual(contents[0], contents[2])

        # Verify old skill directories were removed cleanly
        for legacy_dir in (
            REPO_ROOT / "skills" / "shioriflow-translate",
            REPO_ROOT / ".claude" / "skills" / "shioriflow-translate",
            REPO_ROOT / ".agents" / "skills" / "shioriflow-translate",
        ):
            self.assertFalse(legacy_dir.exists(), f"Legacy skill dir should be removed: {legacy_dir}")

        text = contents[0]
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("name: sumiwataru-translate", text)
        self.assertIn("sumiwataru.mcp_server", text)
        self.assertIn("sumiwataru-mcp", text)
        self.assertIn("translate_epub.py agent", text)
        self.assertIn("清澄灵气流", text)
        self.assertNotIn("shioriflow", text.lower())

        for tool in TOOLS_SPEC:
            self.assertIn(tool["name"], text, f"SKILL.md missing MCP tool {tool['name']}")
        for preset_id in STYLE_PRESETS:
            self.assertIn(preset_id, text, f"SKILL.md missing preset {preset_id}")
        for subcmd in ("init", "lookup-lore", "update-glossary", "next", "submit", "status", "pack"):
            self.assertIn(subcmd, text, f"SKILL.md missing agent subcommand {subcmd}")

    def test_readme_and_agent_docs_match_real_flags_and_modules(self) -> None:
        readme_path = REPO_ROOT / "README.md"
        workflow_doc_path = REPO_ROOT / "docs" / "AGENT_WORKFLOW.md"
        self.assertTrue(readme_path.is_file())
        self.assertTrue(workflow_doc_path.is_file())

        readme = readme_path.read_text(encoding="utf-8")
        workflow_doc = workflow_doc_path.read_text(encoding="utf-8")

        self.assertIn("澄渡 · Sumiwataru", readme)
        self.assertIn("清澄灵气流日语轻小说 EPUB 翻译器", readme)
        self.assertIn("sgsjsgzy-commits/sumiwataru", readme)
        self.assertIn("Sumiwataru.exe", readme)
        self.assertIn("sumiwataru/", readme)
        self.assertNotIn("shioriflow", readme.lower())
        self.assertNotIn("shioriflow", workflow_doc.lower())

        for rel_module in (
            "gui_main.py",
            "translate_epub.py",
            "config.yaml",
            "sumiwataru/config.py",
            "sumiwataru/epub_io.py",
            "sumiwataru/state.py",
            "sumiwataru/prompts.py",
            "sumiwataru/postprocess.py",
            "sumiwataru/lore_search.py",
            "sumiwataru/llm_client.py",
            "sumiwataru/pipeline.py",
            "sumiwataru/agent_workflow.py",
            "sumiwataru/mcp_server.py",
        ):
            self.assertTrue((REPO_ROOT / rel_module).is_file(), f"Missing {rel_module}")
            self.assertIn(Path(rel_module).name, readme)

        # Verify documented CLI flags exist in real translate_epub.py parser
        t_parser = translate_epub._build_translate_parser()
        real_opt_strings = {opt for action in t_parser._actions for opt in action.option_strings}
        for flag in (
            "--mode",
            "--concurrency",
            "--preset",
            "--chapters",
            "--extract-only",
            "--bilingual",
            "--no-web-search",
            "--no-horizontal",
            "--critic-mode",
            "--no-polish",
            "--no-critic",
            "--profile",
            "--api-key",
            "--base-url",
            "--protocol",
            "--model",
            "--proxy",
            "--rps",
            "--version",
            "-V",
        ):
            self.assertIn(flag, real_opt_strings)
            self.assertIn(flag, readme)

        for tool in TOOLS_SPEC:
            self.assertIn(tool["name"], workflow_doc)
        self.assertIn("sumiwataru.mcp_server", workflow_doc)
        self.assertIn("--translations-file", workflow_doc)

    def test_packaging_spec_pyproject_ci_env_and_gitignore(self) -> None:
        spec_path = REPO_ROOT / "packaging" / "sumiwataru.spec"
        cli_spec_path = REPO_ROOT / "packaging" / "sumiwataru_cli.spec"
        ps1_path = REPO_ROOT / "packaging" / "build_exe.ps1"
        gh_path = REPO_ROOT / ".github" / "workflows" / "build-windows-exe.yml"
        pyproj_path = REPO_ROOT / "pyproject.toml"
        req_path = REPO_ROOT / "requirements.txt"
        env_ex_path = REPO_ROOT / ".env.example"
        gi_path = REPO_ROOT / ".gitignore"
        ga_path = REPO_ROOT / ".gitattributes"
        lic_path = REPO_ROOT / "LICENSE"
        changelog_path = REPO_ROOT / "CHANGELOG.md"

        self.assertFalse((REPO_ROOT / "packaging" / "shioriflow.spec").exists())
        self.assertFalse((REPO_ROOT / "shioriflow").exists())

        for p in (spec_path, cli_spec_path, ps1_path, gh_path, pyproj_path, req_path, env_ex_path, gi_path, ga_path, lic_path, changelog_path):
            self.assertTrue(p.is_file(), f"Missing packaging/project file: {p}")

        changelog_text = changelog_path.read_text(encoding="utf-8")
        self.assertIn(f"v{sumiwataru.__version__}", changelog_text)

        ga_text = ga_path.read_text(encoding="utf-8")
        self.assertIn("*.py text eol=lf", ga_text)
        self.assertIn("*.md text eol=lf", ga_text)
        self.assertIn("*.ps1 text eol=crlf", ga_text)

        lic_text = lic_path.read_text(encoding="utf-8")
        self.assertIn("MIT License", lic_text)
        self.assertIn("Copyright (c) 2026 sgsj / Sumiwataru Contributors", lic_text)

        spec_text = spec_path.read_text(encoding="utf-8")
        ast.parse(spec_text)
        self.assertIn('name="Sumiwataru"', spec_text)
        self.assertIn('collect_submodules("sumiwataru")', spec_text)
        self.assertIn("gui_main.py", spec_text)
        self.assertIn("config.yaml", spec_text)
        self.assertIn("PyQt6", spec_text)
        self.assertIn("lxml", spec_text)
        self.assertIn("filelock", spec_text)
        self.assertNotIn("shioriflow", spec_text.lower())
        for excluded in ("PyQt6.QtWebEngine", "matplotlib", "torch", "numpy", "pandas", "tkinter"):
            self.assertIn(excluded, spec_text)

        cli_spec_text = cli_spec_path.read_text(encoding="utf-8")
        ast.parse(cli_spec_text)
        self.assertIn('name="Sumiwataru-CLI"', cli_spec_text)
        self.assertIn("translate_epub.py", cli_spec_text)
        self.assertIn("console=True", cli_spec_text)
        self.assertIn("config.yaml", cli_spec_text)
        self.assertIn("filelock", cli_spec_text)
        self.assertIn('"PyQt6"', cli_spec_text)

        pyproj = tomllib.loads(pyproj_path.read_text(encoding="utf-8"))
        self.assertEqual(pyproj["project"]["name"], "sumiwataru")
        self.assertEqual(pyproj["project"]["version"], sumiwataru.__version__)
        self.assertEqual(SERVER_VERSION, sumiwataru.__version__)
        self.assertEqual(pyproj["project"]["scripts"]["sumiwataru-mcp"], "sumiwataru.mcp_server:main")
        self.assertEqual(pyproj["project"]["gui-scripts"]["sumiwataru-gui"], "sumiwataru.gui.app:run_gui")
        self.assertEqual(pyproj["tool"]["setuptools"]["packages"]["find"]["include"], ["sumiwataru*"])

        gh_text = gh_path.read_text(encoding="utf-8")
        gh_yaml = yaml.safe_load(gh_text)
        self.assertIsInstance(gh_yaml, dict)
        self.assertIn("jobs", gh_yaml)
        self.assertIn("Sumiwataru.exe", gh_text)
        self.assertIn("Sumiwataru-CLI.exe", gh_text)
        self.assertIn("Sumiwataru-Windows-x64", gh_text)

        req_text = req_path.read_text(encoding="utf-8")
        for pkg in ("PyQt6", "lxml", "PyYAML", "requests"):
            self.assertIn(pkg, req_text)

        with tempfile.TemporaryDirectory() as tmp:
            old_env = dict(os.environ)
            try:
                parsed = load_env_file(env_ex_path, override=False)
                self.assertIn("LLM_PROVIDER", parsed)
                self.assertIn("LLM_API_KEY", parsed)
            finally:
                os.environ.clear()
                os.environ.update(old_env)
            _ = tmp

        gi_text = gi_path.read_text(encoding="utf-8")
        for pat in (".venv/", "work/", "dist/", "build/", ".env", "profiles.json", "*.epub", "__pycache__/"):
            self.assertIn(pat, gi_text)

        ps1_text = ps1_path.read_text(encoding="utf-8")
        self.assertIn("sumiwataru.spec", ps1_text)
        self.assertIn("sumiwataru_cli.spec", ps1_text)
        self.assertIn("Sumiwataru.exe", ps1_text)
        self.assertIn("Sumiwataru-CLI.exe", ps1_text)
        self.assertGreaterEqual(len(PROVIDER_PRESETS), 13)


if __name__ == "__main__":
    unittest.main()
