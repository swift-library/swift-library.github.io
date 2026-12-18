# SPDX-License-Identifier: Apache-2.0 WITH Swift-exception
"""Exercise publication boundaries and failures in the site checks."""

import importlib.machinery
import importlib.util
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
from site_checks import Links
from site_docc import normalize_extension_hierarchy
from site_support import (
    contributor_names, derive_configuration, latest_release, latest_tag,
    profile_presentation, load_presentation, api_url, SiteError,
)

loader = importlib.machinery.SourceFileLoader("build_site", str(SCRIPTS / "build-site"))
spec = importlib.util.spec_from_loader(loader.name, loader)
build_site = importlib.util.module_from_spec(spec)
loader.exec_module(build_site)


class LinkTests(unittest.TestCase):
    def setUp(self):
        fixtures = SCRIPTS.parent / ".build/test-fixtures"
        fixtures.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=fixtures)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def test_relative_directory_query_and_same_origin_links(self):
        self.write("index.html", '<a href="/guide/?q=a#topic">Guide</a><a href="https://example.org/guide/#topic">Guide</a>')
        self.write("guide/index.html", '<h1 id="topic">Guide</h1><a href="../">Home</a>')
        links = Links(self.root, "https://example.org/")
        self.assertEqual(links.scan(), [])
        self.assertEqual(links.count, 3)

    def test_missing_files_anchors_and_escaping_paths_fail(self):
        self.write("index.html", '<a href="missing/">Missing</a><a href="#missing">Anchor</a><img src="../outside.svg">')
        errors = Links(self.root, "https://example.org/").scan()
        self.assertEqual(len(errors), 3)

    def test_docc_routes_assets_and_client_anchors(self):
        self.write("index.html", '<a href="/package/documentation/module/#usage">Docs</a>')
        self.write("package/documentation/module/index.html", '<script src="/package/js/app.js"></script>')
        self.write("package/js/app.js", "")
        self.write("package/images/logo.svg", "<svg></svg>")
        self.write("package/data/documentation/module.json", json.dumps({
            "sections": [{"anchor": "usage"}],
            "references": {"self": {"url": "/documentation/module#usage"},
                           "image": {"variants": [{"url": "/images/logo.svg"}]}},
        }))
        self.assertEqual(Links(self.root, "https://example.org/").scan(), [])

    def test_broken_docc_json_and_css_assets_fail(self):
        self.write("index.html", "")
        self.write("style.css", 'body { background: url("missing.svg"); }')
        self.write("package/data/documentation/module.json", json.dumps({
            "references": {"missing": {"url": "/documentation/missing"}}
        }))
        self.assertEqual(len(Links(self.root, "https://example.org/").scan()), 2)

    def test_merged_documentation_landing_and_dotted_symbols(self):
        self.write("index.html", '<a href="/package/documentation/">Docs</a>')
        self.write("package/documentation/index.html", "")
        self.write("package/documentation/module/member.name/index.html", "")
        self.write("package/data/documentation.json", json.dumps({
            "references": {"self": {"url": "/documentation"},
                           "symbol": {"url": "/documentation/module/member.name#usage"}}
        }))
        self.write("package/data/documentation/module/member.name.json", json.dumps({"sections": [{"anchor": "usage"}]}))
        self.assertEqual(Links(self.root, "https://example.org/").scan(), [])

    def test_tutorial_chapter_labels_do_not_require_standalone_pages(self):
        self.write("package/tutorials/example/step/index.html", "")
        document = {
            "hierarchy": {"modules": [{"reference": "chapter", "projects": [{"reference": "step"}]}]},
            "references": {"chapter": {"url": "/tutorials/example/chapter"},
                           "step": {"url": "/tutorials/example/step"}},
        }
        path = self.write("package/data/tutorials/example/step.json", json.dumps(document))
        self.assertEqual(Links(self.root, "https://example.org/").scan(), [])
        document["abstract"] = [{"type": "reference", "identifier": "chapter"}]
        path.write_text(json.dumps(document))
        self.assertEqual(len(Links(self.root, "https://example.org/").scan()), 1)

    def extension_document(self):
        return {
            "hierarchy": {"paths": [["module", "module/External", "module/External/Value", "member"]]},
            "references": {
                "module": {"url": "/documentation/module", "role": "collection"},
                "module/External": {"url": "/documentation/module/external", "role": "collection"},
                "module/External/Value": {"url": "/documentation/module/external/value", "role": "symbol",
                                           "fragments": [{"kind": "keyword", "text": "extension"}]},
                "member": {"url": "/documentation/module/member", "role": "symbol"},
            },
        }

    def test_missing_external_containers_are_removed_from_breadcrumbs(self):
        document = self.extension_document()
        path = self.write("package/data/documentation/module/member.json", json.dumps(document))
        self.write("package/documentation/module/index.html", "")
        self.write("package/documentation/module/member/index.html", "")
        self.assertEqual(normalize_extension_hierarchy(self.root / "package"), 1)
        actual = json.loads(path.read_text())
        self.assertEqual(actual["hierarchy"]["paths"], [["module", "member"]])
        self.assertEqual(set(actual["references"]), {"module", "member"})
        self.assertEqual(Links(self.root, "https://example.org/").scan(), [])

    def test_rendered_extension_containers_are_preserved(self):
        document = self.extension_document()
        path = self.write("package/data/documentation/module/member.json", json.dumps(document))
        self.write("package/data/documentation/module/external/value.json", "{}")
        self.assertEqual(normalize_extension_hierarchy(self.root / "package"), 0)
        self.assertEqual(json.loads(path.read_text()), document)

    def test_missing_authored_links_and_regular_ancestors_still_fail(self):
        document = self.extension_document()
        document["abstract"] = [{"type": "reference", "identifier": "module/External/Value"}]
        path = self.write("package/data/documentation/module/member.json", json.dumps(document))
        self.write("package/documentation/module/member/index.html", "")
        normalize_extension_hierarchy(self.root / "package")
        actual = json.loads(path.read_text())
        self.assertIn("module/External/Value", actual["references"])
        errors = Links(self.root, "https://example.org/").scan()
        self.assertEqual(len(errors), 2)
        self.assertTrue(any("/documentation/module/external/value" in error for error in errors))
        self.assertTrue(any(error.endswith("missing target /documentation/module") for error in errors))


class InputTests(unittest.TestCase):
    def test_documentation_traits_follow_tagged_manifest_and_keep_explicit_defaults(self):
        manifest = {"traits": [{"name": "Experimental"}]}
        self.assertEqual(build_site.documentation_traits(manifest, None), [])
        self.assertEqual(build_site.documentation_traits(manifest, ["Experimental", "default"]),
                         ["--traits", "Experimental,default"])

    def test_invalid_trait_selection_fails_before_compilation(self):
        manifest = {"traits": [{"name": "Experimental"}]}
        for selection in [[], "Experimental", [True], ["Missing"],
                          ["Experimental", "Experimental"], ["--disable-sandbox"]]:
            with self.subTest(selection=selection):
                with self.assertRaises(build_site.SiteError):
                    build_site.documentation_traits(manifest, selection)

    def test_first_published_prerelease_enables_documentation(self):
        class API:
            def pages(self, endpoint):
                return [{"tag_name": "v0.2.0", "draft": True, "prerelease": False},
                        {"tag_name": "v0.1.0-beta.1", "draft": False, "prerelease": True}]
        self.assertEqual(latest_release(API(), "example", "repo")["tag_name"], "v0.1.0-beta.1")

    def test_repository_without_public_releases_skips_documentation(self):
        class API:
            def pages(self, endpoint):
                return [{"tag_name": "v0.1.0", "draft": True}]
        self.assertIsNone(latest_release(API(), "example", "repo"))

    def test_contributors_come_from_history_and_exclude_bots_and_emails(self):
        class API:
            def pages(self, endpoint):
                return [
                    {"author": {"type": "User"}, "commit": {"author": {"name": "A Person", "email": "a@example.org"}}},
                    {"author": {"type": "Bot"}, "commit": {"author": {"name": "Automation", "email": ""}}},
                    {"author": None, "commit": {"author": {"name": "robot[bot]", "email": ""}}},
                    {"author": None, "commit": {"author": {"name": "a@example.org", "email": ""}}},
                ]
        self.assertEqual(contributor_names(API(), "example", {"repo": {"size": 1, "default_branch": "master"}}), ["A Person"])

    def test_documentation_targets_follow_the_tagged_public_products(self):
        manifest = {"products": [
            {"type": {"library": ["automatic"]}, "targets": ["One", "Two"]},
            {"type": {"library": ["dynamic"]}, "targets": ["One"]},
            {"type": {"library": ["dynamic"]}, "targets": ["_Internal"]},
            {"type": {"executable": None}, "targets": ["CLI"]},
        ]}
        self.assertEqual(build_site.library_targets(manifest, "library-products"), ["One", "Two"])
        self.assertEqual(build_site.library_targets(manifest, ["_Internal"]), ["_Internal"])
        with self.assertRaises(build_site.SiteError):
            build_site.library_targets(manifest, ["CLI"])

    def test_selected_build_supplies_public_and_extension_graphs(self):
        fixtures = SCRIPTS.parent / ".build/test-fixtures"
        fixtures.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=fixtures) as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "Package.swift").write_text("// fixture manifest\n")
            manifest = {
                "traits": [{"name": "Preview"}],
                "products": [{"type": {"library": ["automatic"]}, "targets": ["Core"]}],
                "targets": [{"name": "Core"}],
            }
            project = {"repository": "example", "documentation": {
                "targets": "library-products", "traits": ["Preview", "default"],
            }}
            builds = []
            converted = []

            def command(arguments, cwd=None, capture=False):
                if arguments[:3] == ["swift", "package", "dump-package"]:
                    return json.dumps(manifest)
                if arguments[:2] == ["swift", "build"]:
                    builds.append(arguments)
                    self.assertEqual(arguments[arguments.index("--traits") + 1], "Preview,default")
                    self.assertIn("-emit-symbol-graph", arguments)
                    self.assertIn("-emit-extension-block-symbols", arguments)
                    level = arguments.index("-symbol-graph-minimum-access-level")
                    self.assertEqual(arguments[level + 2], "public")
                    destination = Path(arguments[arguments.index("-emit-symbol-graph-dir") + 2])
                    for name, module in [("Core", "Core"), ("Core@Foundation", "Core"),
                                         ("Dependency", "Dependency")]:
                        (destination / (name + ".symbols.json")).write_text(
                            json.dumps({"module": {"name": module}}))
                    return ""
                if arguments[:3] == ["xcrun", "docc", "convert"]:
                    symbols = Path(arguments[arguments.index("--additional-symbol-graph-dir") + 1])
                    converted.extend(path.name for path in symbols.glob("*.symbols.json"))
                    Path(arguments[arguments.index("--output-path") + 1]).mkdir(parents=True)
                    return ""
                if arguments[:4] == ["xcrun", "docc", "process-archive", "transform-for-static-hosting"]:
                    destination = Path(arguments[arguments.index("--output-path") + 1])
                    landing = destination / "documentation/core/index.html"
                    landing.parent.mkdir(parents=True)
                    landing.write_text("Core documentation")
                    return ""
                self.fail(f"Unexpected external command: {arguments}")

            output = root / "output"
            output.mkdir()
            with patch.object(build_site, "archive_source", return_value=nullcontext(source)), \
                 patch.object(build_site, "command", side_effect=command), \
                 patch.object(build_site, "add_identity"), \
                 patch.object(build_site, "normalize_extension_hierarchy"), \
                 patch.object(build_site, "identity_records", return_value=[]):
                result = build_site.build_documentation(
                    {"organization": "sample"}, project,
                    {"name": "v1.0.0", "commit": {"sha": "a" * 40}},
                    root / "cache", output, "fixture toolchain", 2, "blue", b"icon")
            self.assertEqual(len(builds), 1)
            self.assertEqual(set(converted), {"Core.symbols.json", "Core@Foundation.symbols.json"})
            self.assertEqual(result["modules"], ["Core"])
            self.assertTrue((output / "example/documentation/core/index.html").is_file())


class PresentationTests(unittest.TestCase):
    def inputs(self):
        profile = {"organization": {"login": "example", "name": "Example", "about": "Packages"},
            "promise": "Packages for apps.", "description": "Packages for apps.",
            "secondary": "Choose the APIs your app needs.",
            "navigation": {name: {"label": name.title(), "url": f"https://example.org/{name}/"}
                           for name in ("documentation", "contributing", "security", "support")},
            "groups": [{"title": "Build apps", "repositories": [{"name": "model"}, {"name": "view"}]}]}
        config = {"organization": "example",
                  "groups": [{"id": "build-apps", "name": "Build apps",
                              "projects": [{"repository": "model"}, {"repository": "view"}]}]}
        return config, profile

    def test_heading_and_description_must_publish_the_same_promise(self):
        config, profile = self.inputs()
        profile["description"] = "Another promise."
        with self.assertRaisesRegex(SiteError, "same promise"):
            profile_presentation(config, profile)

    def test_catalog_order_must_match_the_profile(self):
        config, profile = self.inputs()
        config["groups"][0]["projects"].reverse()
        with self.assertRaisesRegex(SiteError, "groups and order"):
            profile_presentation(config, profile)

    def test_shared_catalog_supplies_flat_promise_and_navigation(self):
        config, profile = self.inputs()
        profile["navigation"]["documentation"]["url"] = "https://github.com/example/model"
        presentation = profile_presentation(config, profile)
        self.assertEqual(presentation, {key: profile[key] for key in
                                      ("promise", "secondary", "description", "navigation")})

    def test_organization_login_must_match(self):
        config, profile = self.inputs()
        profile["organization"]["login"] = "other"
        with self.assertRaisesRegex(SiteError, "Organization login"):
            profile_presentation(config, profile)

    def test_promise_fields_must_be_nonempty_strings(self):
        for key in ("promise", "secondary", "description"):
            for value in (None, "", " ", {}):
                with self.subTest(key=key, value=value):
                    config, profile = self.inputs()
                    profile[key] = value
                    with self.assertRaisesRegex(SiteError, "needs promise"):
                        profile_presentation(config, profile)

    def test_navigation_needs_all_four_labeled_https_links(self):
        for value in ({}, {"url": "https://example.org"}, {"label": "Docs", "url": "/"},
                      {"label": "Docs", "url": "javascript:alert(1)"}):
            with self.subTest(value=value):
                config, profile = self.inputs()
                profile["navigation"]["documentation"] = value
                with self.assertRaisesRegex(SiteError, "navigation links"):
                    profile_presentation(config, profile)
        config, profile = self.inputs()
        del profile["navigation"]["support"]
        with self.assertRaisesRegex(SiteError, "navigation needs"):
            profile_presentation(config, profile)

    def test_catalog_loads_from_the_organization_default_branch(self):
        config, profile = self.inputs()
        api = Mock()
        api.text_file.return_value = json.dumps(profile)
        self.assertEqual(load_presentation(config, api, {".github": {"default_branch": "main"}}),
                         profile_presentation(config, profile))
        api.text_file.assert_called_once_with("example", ".github", "profile/catalog.json", "main")

    def test_latest_tag_sorts_mixed_prefixed_and_bare_semver(self):
        class API:
            def pages(self, endpoint):
                return [
                    {"name": "v0.1.0", "commit": {"sha": "1" * 40}},
                    {"name": "v0.9.0", "commit": {"sha": "2" * 40}},
                    {"name": "0.10.0-beta.1", "commit": {"sha": "3" * 40}},
                    {"name": "0.2.0", "commit": {"sha": "4" * 40}},
                    {"name": "0.10.0", "commit": {"sha": "5" * 40}},
                    {"name": "v0.10.0-rc.1", "commit": {"sha": "6" * 40}},
                ]
        self.assertEqual(latest_tag(API(), "example", "pkg")["name"], "0.10.0")

    def test_derive_configuration_from_profile_and_package_docs(self):
        profile = {
            "organization": {"login": "example", "name": "Example", "about": "Packages"},
            "promise": "Packages for apps.", "description": "Packages for apps.",
            "secondary": "Secondary.", "website": "https://example.github.io/",
            "mark": "https://git.internal.example/example/.github/raw/HEAD/Logo.png",
            "navigation": {name: {"label": name.title(), "url": f"https://example.org/{name}/"}
                           for name in ("documentation", "contributing", "security", "support")},
            "groups": [{"title": "Build apps", "repositories": [
                {"name": "swift-core", "kind": "library", "icon": "https://git.internal.example/example/swift-core/raw/HEAD/Logo.png"},
                {"name": "homebrew-tap", "kind": "distribution", "icon": "https://git.internal.example/example/homebrew-tap/raw/HEAD/Logo.png"},
            ]}],
        }
        api = Mock()
        api.optional_json.side_effect = [
            {"docs": {"targets": ["Core"], "traits": ["Preview"]}},
            None,
        ]
        derived = derive_configuration(
            profile,
            api,
            {"swift-core": {"default_branch": "master"}, "homebrew-tap": {"default_branch": "master"}},
            env={"GITHUB_SERVER_URL": "https://git.internal.example", "GITHUB_REPOSITORY": "example/example.github.io"},
        )
        self.assertEqual(derived["organization"], "example")
        self.assertEqual(derived["groups"][0]["id"], "build-apps")
        self.assertEqual(derived["groups"][0]["projects"][0]["documentation"],
                         {"kind": "docc", "targets": ["Core"], "traits": ["Preview"]})
        self.assertEqual(derived["groups"][0]["projects"][0]["install"], "swift-package")
        self.assertEqual(derived["groups"][0]["projects"][1]["install"], "tap")
        self.assertEqual(api_url({"GITHUB_SERVER_URL": "https://git.internal.example"}),
                         "https://git.internal.example/api/v3")


if __name__ == "__main__":
    unittest.main()
