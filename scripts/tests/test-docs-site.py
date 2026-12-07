#!/usr/bin/env python3
"""Validate the built documentation, including project-subpath link resolution."""
import argparse
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote, urljoin, urlsplit


ROOT = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get("DOCS_SITE_URL", "https://docs.example.test/adlc5/")
BASE_PATH = urlsplit(BASE_URL).path.rstrip("/") + "/"
PAGES = ("downloads/index.html", "configuration/index.html", "index.html", "installation/index.html", "quickstart/index.html",
         "walkthrough/index.html", "lifecycle/index.html", "running/index.html",
         "intelligence/index.html", "support/index.html", "releases/index.html",
         "pulse/index.html", "telemetry/index.html", "reference/index.html")


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = set()
        self.links = []
        self.text = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.add(attrs["id"])
        for attr in ("href", "src"):
            if attrs.get(attr):
                self.links.append(attrs[attr])

    def handle_data(self, data):
        self.text.append(data)


class DocsSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if SITE_DIR:
            cls.site = Path(SITE_DIR).resolve()
        else:
            cls.temp = tempfile.TemporaryDirectory(prefix="adlc5-docs-test-")
            cls.addClassCleanup(cls.temp.cleanup)
            cls.site = Path(cls.temp.name)
            subprocess.run(
                [sys.executable, "-m", "mkdocs", "build", "--strict", "--site-dir", str(cls.site)],
                cwd=ROOT, env={**os.environ, "DOCS_SITE_URL": BASE_URL}, check=True,
            )
        cls.documents = {
            path.relative_to(cls.site).as_posix(): Document(path.read_text(encoding="utf-8"))
            for path in cls.site.rglob("*.html")
        }

    def test_generated_links(self):
        self.assertTrue(self.documents, "No generated HTML")
        for source, doc in self.documents.items():
            for link in doc.links:
                target = urlsplit(urljoin(BASE_URL + source, link))
                if target.netloc != urlsplit(BASE_URL).netloc:
                    continue
                if target.path in ("/_vercel/insights/script.js", "/_vercel/speed-insights/script.js"):
                    continue  # Served by Vercel's analytics routes, not the static build.
                with self.subTest(source=source, link=link):
                    self.assertTrue(target.path.startswith(BASE_PATH), "Escapes configured site path")
                    relative = unquote(target.path.removeprefix(BASE_PATH))
                    if not relative or relative.endswith("/"):
                        relative += "index.html"
                    self.assertTrue((self.site / relative).is_file(), f"Missing {relative}")
                    if target.fragment and relative in self.documents:
                        self.assertIn(unquote(target.fragment), self.documents[relative].ids)

    def test_downloads_cover_four_hosts_and_checksums(self):
        doc = self.documents['downloads/index.html']
        links = set(doc.links)
        version = (ROOT / 'core/VERSION').read_text(encoding='utf-8').strip()
        base = f'https://github.com/dango-tech/adlc5/releases/download/v{version}/'
        for host in ('codex', 'claude-code', 'cursor', 'hermes'):
            for suffix in ('zip', 'tar.gz'):
                self.assertIn(base + f'adlc5-{host}-plugin-{version}.{suffix}', links)
        self.assertIn(base + 'SHA256SUMS', links)

    def test_search(self):
        index = json.loads((self.site / "search/search_index.json").read_text())
        locations = {entry["location"].split("#")[0] for entry in index["docs"]}
        self.assertTrue({"", "installation/", "quickstart/", "walkthrough/", "lifecycle/", "running/", "intelligence/", "support/", "releases/", "pulse/", "telemetry/", "reference/"} <= locations)

    def test_adlc5_cli_references_exist(self):
        surfaces = [ROOT / "README.md", *(ROOT / "docs").rglob("*.md"), *(ROOT / "website/docs").rglob("*.md")]
        help_text = subprocess.run([str(ROOT / "scripts/adlc5"), "--help"], cwd=ROOT,
                                   capture_output=True, text=True, check=True).stdout
        commands = set()
        for path in surfaces:
            text = path.read_text(encoding="utf-8", errors="replace")
            commands.update(re.findall(r"(?<![@\w])adlc5[ \t]+([a-z][a-z0-9-]*)", text))
        declared = set(re.findall(r"^\s{2}([a-z][a-z0-9-]*)(?:\s|$)", help_text, re.M))
        declared.update({"config", "setup", "answer", "version", "transition", "evidence", "state"})
        self.assertFalse(commands - declared, f"unknown adlc5 commands: {sorted(commands - declared)}")

    def test_site_content(self):
        for page in PAGES:
            self.assertIn(page, self.documents)
            html = (self.site / page).read_text()
            for label in ("Home", "Installation", "Quickstart", "Walkthrough", "Lifecycle", "Running agents", "Intelligence", "Troubleshooting", "Releases", "Reference"):
                self.assertIn(label, html)
            self.assertIn('aria-label="Search"', html)
            self.assertIn("__drawer", html)
            self.assertIn("__palette", html)
            self.assertIn("assets/brand/icon.svg", html)
        quickstart = " ".join(self.documents["quickstart/index.html"].text)
        for command in ("init-workspace.sh", "init-feature.sh", "@adlc5 for my-feature"):
            self.assertIn(command, quickstart)
        lifecycle = " ".join(self.documents["lifecycle/index.html"].text)
        for term in ("Specify", "Plan", "Tasks", "Implement", "pr-ready", "deployment", "writable"):
            self.assertIn(term, lifecycle)
        intelligence = " ".join(self.documents["intelligence/index.html"].text)
        for term in ("fifth pillar", "repo-index", "repo-spec", "context packs", "SOUL", "measurements"):
            self.assertIn(term, intelligence)
        for artifact in ("manifest.json", "repo-index.json", "module-map.json", "symbols.json",
                         "dependency-graph.json", "test-map.json"):
            self.assertIn(artifact, intelligence)
        self.assertIn("--with-project-wiki", intelligence)
        installation = " ".join("".join(self.documents["installation/index.html"].text).split())
        for command in ("package-plugin.py", "claude --plugin-dir", "plugin-setup.sh"):
            self.assertIn(command, installation)
        self.assertNotIn("plugin-setup.py", installation)
        pulse = " ".join(" ".join(self.documents["pulse/index.html"].text).split())
        for term in ("on-demand", "offline", "complete_total_usd", "Cursor", "qualification"):
            self.assertIn(term, pulse)
        for page in PAGES:
            self.assertNotIn("dango85", (self.site / page).read_text())
        self.assertTrue((self.site / "assets/brand/icon.svg").is_file())

    def test_vercel_analytics_is_limited_to_root_domain_builds(self):
        enabled = urlsplit(BASE_URL).hostname == "adlc5.dev" and urlsplit(BASE_URL).path == "/"
        self.assertEqual((self.site / "assets/speed-insights.mjs").is_file(), enabled)
        for page in PAGES:
            with self.subTest(page=page):
                scripts = [link for link in self.documents[page].links
                           if link == "/_vercel/insights/script.js"]
                self.assertEqual(len(scripts), int(enabled))
                html = (self.site / page).read_text(encoding="utf-8")
                self.assertEqual("injectSpeedInsights()" in html, enabled)

    def test_workflow_actions_are_sha_pinned(self):
        workflow = (ROOT / ".github/workflows/docs.yml").read_text()
        deploy_workflow = (ROOT / ".github/workflows/deploy-site.yml").read_text()
        release_workflow = (ROOT / ".github/workflows/release-site.yml").read_text()
        actions = re.findall(r"^\s*(?:-\s*)?uses:\s+([^\s]+)", workflow + deploy_workflow + release_workflow, re.MULTILINE)
        self.assertEqual(len(actions), 6)
        for action in actions:
            with self.subTest(action=action):
                self.assertRegex(action, r"^[^@]+@[0-9a-f]{40}$")

    def test_vercel_preview_deploys_main_changes_and_manual_dispatch_only(self):
        config = json.loads((ROOT / "vercel.json").read_text())
        self.assertEqual(config["installCommand"], "npm ci && uv venv .venv-docs && UV_LINK_MODE=copy uv pip install --python .venv-docs/bin/python -r requirements-docs.txt")
        self.assertEqual(config["buildCommand"], "NO_MKDOCS_2_WARNING=true .venv-docs/bin/python -m mkdocs build --strict && cp node_modules/@vercel/speed-insights/dist/index.mjs site/assets/speed-insights.mjs")
        self.assertEqual(config["git"]["deploymentEnabled"], {"main": False})
        workflow = (ROOT / ".github/workflows/deploy-site.yml").read_text()
        self.assertRegex(workflow, r"(?m)^  push:\n    branches: \[main\]$")
        for path in ("assets/brand/**", "mkdocs.yml", "package.json", "package-lock.json", "requirements-docs.txt",
                     "vercel.json", "website/docs/**", "website/overrides/**"):
            self.assertIn(f"- '{path}'", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("pull_request:", workflow)
        self.assertIn("if: github.ref == 'refs/heads/main'", workflow)
        self.assertIn("environment: private-preview", workflow)

    def test_wiki_publisher_preserves_concurrent_edits_and_is_repeatable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            remote, editor, release = (root / name for name in ("wiki.git", "editor", "release"))

            def git(repo, *args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                     "user.email=test@example.com", *args], text=True,
                )

            git(root, "init", "--bare", "-b", "master", str(remote))
            git(root, "clone", str(remote), str(editor))
            git(editor, "commit", "--allow-empty", "-m", "Initialize Wiki")
            git(editor, "push", "origin", "HEAD")
            git(root, "clone", remote.as_uri(), "--depth", "1", str(release))
            (editor / "Overview.md").write_text("Concurrent edit")
            git(editor, "add", "Overview.md")
            git(editor, "commit", "-m", "Edit during release")
            git(editor, "push", "origin", "HEAD")

            publish = ["bash", str(ROOT / "scripts/wiki/publish-site-pages.sh")]
            subprocess.run([*publish, str(release)], check=True)
            for name in ("Home.md", "_Sidebar.md"):
                self.assertEqual(git(remote, "show", f"HEAD:{name}"),
                                 (ROOT / "docs/github-wiki" / name).read_text())
            self.assertEqual(git(remote, "show", "HEAD:Overview.md"), "Concurrent edit")
            tip = git(remote, "rev-parse", "HEAD")
            git(editor, "pull", "--ff-only")
            subprocess.run([*publish, str(editor)], check=True)
            self.assertEqual(git(remote, "rev-parse", "HEAD"), tip)

    def test_production_release_is_manual_and_gated(self):
        workflow = (ROOT / ".github/workflows/release-site.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("  push:", workflow)
        self.assertIn("if: github.ref == 'refs/heads/main' && inputs.preview_verified", workflow)
        self.assertIn("environment: production", workflow)
        self.assertIn("preview_verified:", workflow)
        self.assertIn("vercel deploy --prod --yes", workflow)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-dir", help="Check an existing MkDocs output instead of rebuilding")
    args, unittest_args = parser.parse_known_args()
    SITE_DIR = args.site_dir
    unittest.main(argv=[sys.argv[0], *unittest_args])
