#!/usr/bin/env python3
"""Tests for tools/site_check.py, the lint that runs before every land.

Each test builds a small site in a temp folder, breaks one thing, and asserts
that the check refuses it and names the cause. Together they prove the gate
can fail: a gate that only ever passes protects nothing.

Standard library only (unittest). Nothing here calls a model, the network or
Witness, and nothing is written outside the temp folder.

Run it: python3 tests/test_site_check.py
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "site_check.py"

sys.dont_write_bytecode = True  # no __pycache__ left in the repo by a test run
_spec = importlib.util.spec_from_file_location("site_check", SCRIPT)
site_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(site_check)

# The banned marks, built from code points so this file passes the check it tests.
EM_DASH = chr(0x2014)
EN_DASH = chr(0x2013)
ELLIPSIS = chr(0x2026)
RIGHT_ARROW = chr(0x2192)
LONG_ARROW = chr(0x27F6)

GOOD_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="robots" content="noindex, nofollow">
<title>A page</title>
<style>.a:before{content:"\\00b7"}</style>
</head>
<body><p>Plain words, a hyphen-ated one, and a middle dot.</p></body>
</html>
"""
GOOD_ROBOTS = "User-agent: *\nDisallow: /\n"


class SiteCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "index.html").write_text(GOOD_PAGE, encoding="utf-8")
        (self.root / "robots.txt").write_text(GOOD_ROBOTS, encoding="utf-8")
        (self.root / "README.md").write_text("# A site\n\nPlain words.\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def findings(self):
        return site_check.check(self.root)[0]

    def write_page(self, text):
        (self.root / "index.html").write_text(text, encoding="utf-8")

    def assert_one_finding(self, *words):
        found = self.findings()
        self.assertEqual(len(found), 1, found)
        for word in words:
            self.assertIn(word, found[0])


class TestCleanSite(SiteCase):
    # Guards against a check so strict that it refuses a correct site, which
    # would teach people to route around the gate.
    def test_a_correct_site_has_no_findings(self):
        self.assertEqual(self.findings(), [])

    # Guards against the check misreading allowed marks (a hyphen, a middle
    # dot, a CSS escape of an allowed code point) as banned ones.
    def test_allowed_marks_are_not_flagged(self):
        (self.root / "README.md").write_text("v0 \u00b7 a well-made thing - plain.\n", encoding="utf-8")
        self.assertEqual(self.findings(), [])


class TestRobotsMeta(SiteCase):
    # Guards against a wording or layout edit that drops the robots tag, so
    # the unlisted page becomes indexable with nothing to stop the land.
    def test_missing_tag_is_refused(self):
        self.write_page(GOOD_PAGE.replace('<meta name="robots" content="noindex, nofollow">\n', ""))
        self.assert_one_finding("index.html", "no <meta name=\"robots\"> tag")

    # Guards against a tag that is still in the file but switched off inside
    # an HTML comment, which a plain text search would count as present.
    def test_commented_out_tag_is_refused(self):
        self.write_page(GOOD_PAGE.replace(
            '<meta name="robots" content="noindex, nofollow">',
            '<!-- <meta name="robots" content="noindex, nofollow"> -->'))
        self.assert_one_finding("no <meta name=\"robots\"> tag")

    # Guards against the tag being flipped to say the page may be indexed.
    def test_index_follow_is_refused(self):
        self.write_page(GOOD_PAGE.replace("noindex, nofollow", "index, follow"))
        self.assert_one_finding("noindex and nofollow")

    # Guards against half the promise being dropped: noindex kept, nofollow lost.
    def test_noindex_without_nofollow_is_refused(self):
        self.write_page(GOOD_PAGE.replace("noindex, nofollow", "noindex"))
        found = self.findings()
        self.assertEqual(len(found), 1, found)
        self.assertIn("nofollow", found[0])
        self.assertNotIn("noindex and", found[0])

    # Guards against a second robots tag, pasted in with a new head block,
    # that contradicts the first. Crawlers may take either.
    def test_second_tag_that_says_less_is_refused(self):
        self.write_page(GOOD_PAGE.replace(
            "<title>", '<meta name="robots" content="all">\n<title>'))
        self.assert_one_finding("a robots meta tag says all")

    # Guards against the tag being moved into the body, where crawlers do not read it.
    def test_tag_outside_head_is_refused(self):
        page = GOOD_PAGE.replace('<meta name="robots" content="noindex, nofollow">\n', "")
        page = page.replace("<body>", '<body><meta name="robots" content="noindex, nofollow">')
        self.write_page(page)
        self.assert_one_finding("outside <head>")

    # Guards against a spelling the first version of a check would miss:
    # upper case, no space after the comma, self-closing.
    def test_other_spellings_of_a_correct_tag_pass(self):
        self.write_page(GOOD_PAGE.replace(
            '<meta name="robots" content="noindex, nofollow">',
            '<META NAME="ROBOTS" CONTENT="NOFOLLOW,NOINDEX" />'))
        self.assertEqual(self.findings(), [])

    # Guards against the page being deleted or renamed: with no page the tag
    # cannot be seen, and "nothing to check" must not read as a pass.
    def test_missing_page_is_refused(self):
        (self.root / "index.html").unlink()
        self.assert_one_finding("index.html", "missing")


class TestRobotsTxt(SiteCase):
    def write_robots(self, text):
        (self.root / "robots.txt").write_text(text, encoding="utf-8")

    # Guards against an empty Disallow, which looks like a rule and lets
    # every crawler in.
    def test_empty_disallow_is_refused(self):
        self.write_robots("User-agent: *\nDisallow:\n")
        self.assert_one_finding("robots.txt", "does not say Disallow: /")

    # Guards against an Allow line that opens a path back up.
    def test_allow_line_is_refused(self):
        self.write_robots("User-agent: *\nDisallow: /\nAllow: /index.html\n")
        self.assert_one_finding("robots.txt:3", "Allow line opens /index.html")

    # Guards against a group that lets one named crawler in while the
    # catch-all group still looks closed.
    def test_open_group_for_one_crawler_is_refused(self):
        self.write_robots("User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nDisallow: /private\n")
        self.assert_one_finding("robots.txt:4", "googlebot")

    # Guards against the catch-all group being replaced by named crawlers only.
    def test_no_group_for_every_crawler_is_refused(self):
        self.write_robots("User-agent: Googlebot\nDisallow: /\n")
        self.assert_one_finding("no group for every crawler")

    # Guards against the file being deleted, which tells crawlers nothing.
    def test_missing_file_is_refused(self):
        (self.root / "robots.txt").unlink()
        self.assert_one_finding("robots.txt", "missing")

    # Guards against the check refusing a correct file that carries a comment,
    # a shared group and mixed case.
    def test_comments_shared_groups_and_case_pass(self):
        self.write_robots("# keep out\nUSER-AGENT: Googlebot\nuser-agent: *\ndisallow: /  # all of it\n")
        self.assertEqual(self.findings(), [])


class TestBannedMarks(SiteCase):
    # Guards against the marks returning to the page as typed characters,
    # which a past commit had to remove by hand.
    def test_typed_marks_in_the_page_are_refused_with_the_line(self):
        for mark, name in ((EM_DASH, "em dash"), (EN_DASH, "en dash"),
                           (ELLIPSIS, "ellipsis character"), (RIGHT_ARROW, "arrow glyph"),
                           (LONG_ARROW, "arrow glyph")):
            with self.subTest(name=name, code=hex(ord(mark))):
                self.write_page(GOOD_PAGE.replace("Plain words,", f"Plain words {mark}"))
                self.assert_one_finding("index.html:9", name)

    # Guards against the same marks slipping in as HTML entities, which a
    # search for the typed character never sees and a browser still draws.
    def test_entities_in_the_page_are_refused(self):
        for entity, name in (("&mdash;", "em dash"), ("&ndash;", "en dash"), ("&hellip;", "ellipsis character"),
                             ("&rarr;", "arrow glyph"), ("&#8212;", "em dash"), ("&#x2192;", "arrow glyph")):
            with self.subTest(entity=entity):
                self.write_page(GOOD_PAGE.replace("Plain words,", f"Plain words {entity}"))
                self.assert_one_finding("index.html:9", name)

    # Guards against the marks being drawn from the style block with a CSS escape.
    def test_css_escape_in_the_page_is_refused(self):
        self.write_page(GOOD_PAGE.replace('content:"\\00b7"', 'content:"\\2192"'))
        self.assert_one_finding("index.html:7", "arrow glyph (escape)")

    # Guards against the front-page README or any other note carrying a mark:
    # the README of this repo did, on its second line, until 2026-12-16.
    def test_mark_in_a_markdown_file_is_refused(self):
        (self.root / "README.md").write_text(f"# A site\nRecall {EM_DASH} local.\n", encoding="utf-8")
        self.assert_one_finding("README.md:2", "em dash")

    # Guards against a mark in a nested folder being missed because only the
    # top level was read.
    def test_mark_in_a_nested_file_is_refused(self):
        (self.root / "notes").mkdir()
        (self.root / "notes" / "page.html").write_text(f"<p>more{ELLIPSIS}</p>\n", encoding="utf-8")
        self.assert_one_finding("notes/page.html:1", "ellipsis character")

    # Guards against the check stopping the robots that write the session kit
    # and the retirement ledger: a mark there is fixed at its source, never
    # by refusing an unrelated land here.
    def test_kit_and_record_folders_are_left_alone(self):
        for folder in (".agents", ".intent", ".git"):
            (self.root / folder).mkdir()
            (self.root / folder / "note.md").write_text(f"a {EM_DASH} b\n", encoding="utf-8")
        self.assertEqual(self.findings(), [])

    # Guards against several broken things being reported as one: a person
    # fixing the land needs every line that is wrong.
    def test_every_finding_is_reported(self):
        self.write_page(GOOD_PAGE.replace("noindex, nofollow", "index").replace("Plain words,", f"Plain{EM_DASH}"))
        (self.root / "robots.txt").write_text("User-agent: *\nDisallow:\n", encoding="utf-8")
        found = self.findings()
        self.assertEqual(len(found), 3, found)


class TestEntryPoint(SiteCase):
    def run_script(self, root):
        return subprocess.run([sys.executable, str(SCRIPT), str(root)],
                              capture_output=True, text=True, timeout=30)

    # Guards against findings that are printed and then ignored: session land
    # reads only the exit status, so a broken site must exit 1.
    def test_a_broken_site_exits_1_and_names_the_cause(self):
        self.write_page(GOOD_PAGE.replace("noindex, nofollow", "index, follow"))
        done = self.run_script(self.root)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("site check FAILED: 1 finding(s)", done.stdout)
        self.assertIn("noindex", done.stdout)

    # Guards against the gate failing every land: a correct site must exit 0.
    def test_a_correct_site_exits_0(self):
        done = self.run_script(self.root)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("site check ok", done.stdout)

    # Guards against a wrong folder argument reading as a pass.
    def test_a_folder_that_does_not_exist_exits_1(self):
        done = self.run_script(self.root / "nowhere")
        self.assertEqual(done.returncode, 1)
        self.assertIn("is not a folder", done.stderr)


class TestThisRepo(unittest.TestCase):
    # Guards against this repo itself drifting: the real page, the real
    # robots.txt and every note here must pass the same check the land runs.
    def test_the_real_site_passes(self):
        found, count = site_check.check(REPO)
        self.assertEqual(found, [])
        self.assertGreaterEqual(count, 3)


if __name__ == "__main__":
    unittest.main(verbosity=1)
