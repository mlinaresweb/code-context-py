import unittest
import json
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from code_context_py import CallbackFileProvider, ExtractionOptions, GitHubFileProvider, build_context_from_diff
from code_context_py.unified_diff import parse_unified_diff


class CodeContextPyTests(unittest.TestCase):
    def test_parse_unified_diff_changed_lines(self):
        diff = """diff --git a/src/app.ts b/src/app.ts
--- a/src/app.ts
+++ b/src/app.ts
@@ -2,3 +2,3 @@
 const a = 1
-const b = 2
+const b = 3
 export { b }
"""
        files = parse_unified_diff(diff)
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].path, "src/app.ts")
        self.assertEqual(files[0].hunks[0].changed_new_lines, (3,))

    def test_extracts_changed_block_dependency_graph_and_debug(self):
        diff = """diff --git a/src/app.ts b/src/app.ts
--- a/src/app.ts
+++ b/src/app.ts
@@ -4,7 +4,7 @@
 export function renderSeller() {
   const value = 1
-  return value
+  return value + helper()
 }
"""
        files = {
            "src/app.ts": (
                'import { helper } from "./helper"\n\n'
                "export function renderSeller() {\n"
                "  const value = 1\n"
                "  return value + helper()\n"
                "}\n"
            ),
            "src/helper.ts": "export function helper() {\n  return 2\n}\n",
        }
        with TemporaryDirectory() as directory:
            debug_path = str(Path(directory) / "context.json")
            report = build_context_from_diff(
                diff,
                CallbackFileProvider(files.get),
                options=ExtractionOptions(debug=True, debug_path=debug_path),
            )
            prompt = report.to_prompt()
            self.assertIn("File patch", prompt)
            self.assertIn("-  return value", prompt)
            self.assertIn("renderSeller", prompt)
            self.assertIn("src/helper.ts", prompt)
            self.assertIn("Context graph", prompt)
            self.assertTrue(Path(debug_path).is_file())
            debug_data = json.loads(Path(debug_path).read_text(encoding="utf-8"))
            self.assertIn("llm_pack", debug_data)
            self.assertIn("Code Context LLM Pack", debug_data["llm_pack"])

    def test_debug_true_writes_hashed_file_in_debug_dir(self):
        diff = """diff --git a/src/a.py b/src/a.py
--- a/src/a.py
+++ b/src/a.py
@@ -1,2 +1,2 @@
-old_value = 1
+new_value = 1
"""
        with TemporaryDirectory() as directory:
            report = build_context_from_diff(
                diff,
                CallbackFileProvider({"src/a.py": "new_value = 1\n"}.get),
                options=ExtractionOptions(debug=True, debug_dir=directory),
            )
            self.assertTrue(report.files)
            self.assertEqual(len(list(Path(directory).glob("*.json"))), 1)

    def test_keeps_full_large_enclosing_block_by_default(self):
        diff = """diff --git a/src/large.js b/src/large.js
--- a/src/large.js
+++ b/src/large.js
@@ -151,3 +151,3 @@
   const before = true
-  return oldFlow()
+  return newFlow()
   const after = true
"""
        body = "\n".join(f"  const line{index} = {index}" for index in range(1, 300))
        content = f"function hugeFlow() {{\n{body}\n  return newFlow()\n}}\n"
        report = build_context_from_diff(diff, CallbackFileProvider({"src/large.js": content}.get))
        prompt = report.to_prompt()
        self.assertIn("function hugeFlow", prompt)
        self.assertIn("const line1", prompt)
        self.assertIn("const line299", prompt)

    def test_alias_resolution_from_tsconfig(self):
        diff = """diff --git a/src/app.ts b/src/app.ts
--- a/src/app.ts
+++ b/src/app.ts
@@ -3,3 +3,3 @@
 export const value =
-  oldName()
+  newName()
"""
        files = {
            "tsconfig.json": '{"compilerOptions":{"baseUrl":".","paths":{"@lib/*":["src/lib/*"]}}}',
            "src/app.ts": 'import { newName } from "@lib/names"\nexport const value = newName()\n',
            "src/lib/names.ts": "export function newName() {\n  return true\n}\n",
        }
        report = build_context_from_diff(diff, CallbackFileProvider(files.get))
        self.assertIn("src/lib/names.ts", report.to_prompt())

    def test_python_module_resolution_by_file_listing(self):
        diff = """diff --git a/app/main.py b/app/main.py
--- a/app/main.py
+++ b/app/main.py
@@ -1,3 +1,3 @@
 from services.sellers import normalize_seller
-result = normalize_seller(old)
+result = normalize_seller(new)
"""
        files = {
            "app/main.py": "from services.sellers import normalize_seller\nresult = normalize_seller(new)\n",
            "app/services/sellers.py": "def normalize_seller(value):\n    return value\n",
        }
        report = build_context_from_diff(diff, CallbackFileProvider(files.get, file_lister=lambda: list(files)))
        self.assertIn("app/services/sellers.py", report.to_prompt())

    def test_repository_wide_reference_search(self):
        diff = """diff --git a/src/lib/sellers.ts b/src/lib/sellers.ts
--- a/src/lib/sellers.ts
+++ b/src/lib/sellers.ts
@@ -1,3 +1,3 @@
 export function normalizeSellerTable() {
-  return oldLayout()
+  return stableLayout()
 }
"""
        files = {
            "src/lib/sellers.ts": "export function normalizeSellerTable() {\n  return stableLayout()\n}\n",
            "src/screens/mobile.ts": "import { normalizeSellerTable } from '../lib/sellers'\nexport const screen = normalizeSellerTable()\n",
            "node_modules/pkg/index.js": "normalizeSellerTable()\n",
        }
        provider = CallbackFileProvider(files.get, file_lister=lambda: list(files))
        report = build_context_from_diff(diff, provider)
        prompt = report.to_prompt()
        self.assertIn("src/screens/mobile.ts repository reference", prompt)
        self.assertNotIn("node_modules/pkg/index.js repository reference", prompt)

    def test_repository_reference_search_ignores_workflows_and_weak_matches(self):
        diff = """diff --git a/includes/data-insights/dmr-partnerships.php b/includes/data-insights/dmr-partnerships.php
--- a/includes/data-insights/dmr-partnerships.php
+++ b/includes/data-insights/dmr-partnerships.php
@@ -1,3 +1,6 @@
+<?php
+$seller_count = count_users();
+$seller_total = isset( $seller_count['avail_roles']['seller'] ) ? (int) $seller_count['avail_roles']['seller'] : 0;
 <section>
   <h2>DMR Partnerships</h2>
 </section>
"""
        files = {
            "includes/data-insights/dmr-partnerships.php": (
                "<?php\n"
                "$seller_count = count_users();\n"
                "$seller_total = isset( $seller_count['avail_roles']['seller'] ) ? (int) $seller_count['avail_roles']['seller'] : 0;\n"
                "<section>\n  <h2>DMR Partnerships</h2>\n</section>\n"
            ),
            ".github/workflows/deploy.yml": "ssh-keyscan drivemegroup.net\nseller\n",
            "404.php": "<?php echo 'seller';\n",
            "includes/admin/seller-stats.php": "<?php\n$count = count_users();\necho $seller_total;\n",
        }
        provider = CallbackFileProvider(files.get, file_lister=lambda: list(files))
        report = build_context_from_diff(diff, provider)
        prompt = report.to_prompt()
        self.assertNotIn(".github/workflows/deploy.yml repository reference", prompt)
        self.assertNotIn("404.php repository reference", prompt)
        self.assertIn("includes/admin/seller-stats.php repository reference", prompt)

    def test_wordpress_hooks_templates_and_assets(self):
        diff = """diff --git a/wp-content/themes/demo/functions.php b/wp-content/themes/demo/functions.php
--- a/wp-content/themes/demo/functions.php
+++ b/wp-content/themes/demo/functions.php
@@ -1,7 +1,7 @@
 <?php
 add_action('init', 'register_seller_cpt');
 function register_seller_cpt() {
-  register_post_type('seller', ['public' => false]);
+  register_post_type('seller', ['public' => true]);
 }
 get_template_part('template-parts/seller', 'card');
"""
        files = {
            "wp-content/themes/demo/functions.php": (
                "<?php\n"
                "add_action('init', 'register_seller_cpt');\n"
                "function register_seller_cpt() {\n"
                "  register_post_type('seller', ['public' => true]);\n"
                "}\n"
                "get_template_part('template-parts/seller', 'card');\n"
            ),
            "wp-content/themes/demo/template-parts/seller-card.php": "<?php echo get_the_title();\n",
            "wp-content/themes/demo/assets/seller.js": "document.querySelector('.seller-card')\n",
        }
        report = build_context_from_diff(diff, CallbackFileProvider(files.get, file_lister=lambda: list(files)))
        prompt = report.to_prompt()
        self.assertIn("wordpress_hook", prompt)
        self.assertIn("wordpress_cpt", prompt)
        self.assertIn("template-parts/seller-card.php", prompt)

    def test_llm_pack_is_explicitly_budgeted(self):
        diff = """diff --git a/src/a.py b/src/a.py
--- a/src/a.py
+++ b/src/a.py
@@ -20,3 +20,3 @@
 value = 1
-result = old_name()
+result = new_name()
 done = True
"""
        content = "\n".join(f"line_{index} = {index}" for index in range(200))
        report = build_context_from_diff(diff, CallbackFileProvider({"src/a.py": content}.get))
        self.assertGreater(len(report.to_prompt()), 900)
        pack = report.to_llm_pack(max_chars=900, max_block_chars=300)
        self.assertLessEqual(len(pack), 1100)
        self.assertIn("Code Context LLM Pack", pack)
        self.assertIn("Context Manifest", pack)

    def test_github_provider_uses_token_and_commit_tree_sha(self):
        calls = []

        class Response:
            def __init__(self, payload: str):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return self.payload.encode("utf-8")

        def fake_urlopen(request, timeout=30):
            calls.append((request.full_url, dict(request.header_items())))
            if "/commits/abc123" in request.full_url:
                return Response('{"commit":{"tree":{"sha":"tree456"}}}')
            if "/git/trees/tree456" in request.full_url:
                return Response('{"tree":[{"path":"src/app.py","type":"blob"}]}')
            if "raw.githubusercontent.com/owner/private/abc123/src/app.py" in request.full_url:
                return Response("print('ok')\n")
            if "/contents/src/app.py" in request.full_url:
                return Response("print('ok')\n")
            raise AssertionError(request.full_url)

        original = urllib.request.urlopen
        urllib.request.urlopen = fake_urlopen
        try:
            provider = GitHubFileProvider("owner/private", "abc123", token="secret-token")
            self.assertEqual(provider.list_files(), ["src/app.py"])
            self.assertEqual(provider.get_file("src/app.py"), "print('ok')\n")
        finally:
            urllib.request.urlopen = original

        self.assertTrue(any("/git/trees/tree456" in url for url, _ in calls))
        self.assertTrue(all(headers.get("Authorization") == "Bearer secret-token" for _, headers in calls))


if __name__ == "__main__":
    unittest.main()
