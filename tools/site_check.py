#!/usr/bin/env python3
"""Site check: the lint that runs before every land of this repo.

It refuses a land when one of three things is true of the tree that would land.

1. `index.html` no longer tells search engines to stay away. The page is an
   unlisted pressure test, and the robots meta tag is one of the two things
   that keep it out of search results. A wording or layout edit can drop the
   tag without anyone meaning to.
2. `robots.txt` no longer tells every crawler to stay out. It is the other
   half of the same promise, and the two files are changed together or not
   at all.
3. A page or note the house wrote carries an em dash, an en dash, an arrow
   or an ellipsis character, typed directly, as an HTML entity or as a CSS
   escape. Readers take those marks as a sign of machine-written text.

Making the page public is a decision, not an edit. When it is made, this
check is changed in the same commit as the two robots files.

Standard library only. No network call, no model call, runs in under a
second. Exit 0 when the tree is clean, exit 1 with one line per finding
when it is not.

Run it: python3 tools/site_check.py [folder]
"""
from __future__ import annotations

import html
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

# The marks the house writing rule bans. Written as code points so this file
# passes its own check.
BANNED_SINGLE = {
    chr(0x2014): "em dash",
    chr(0x2013): "en dash",
    chr(0x2026): "ellipsis character",
}
# Arrow blocks: Arrows, dingbat arrows, Supplemental Arrows A and B.
ARROW_RANGES = (
    (0x2190, 0x21FF),
    (0x2794, 0x27BF),
    (0x27F0, 0x27FF),
    (0x2900, 0x297F),
)

# A CSS escape such as content:"\2014", or a script escape with a u after
# the backslash, draws the same mark on the page.
CSS_ESCAPE = re.compile(r"\\u?0{0,2}([0-9a-fA-F]{4})(?![0-9a-fA-F])")

# Files a person reads or that shape what a person reads.
SCANNED_SUFFIXES = {".html", ".htm", ".md", ".txt", ".css", ".py"}

# Folders the check leaves alone. `.agents` is written by the session kit
# installer and `.intent` holds machine-written records (the retirement
# ledger); a mark in either is fixed at its source, and refusing a land here
# for one would stop the robots that write them. `.git` and `.claude` are
# never repo content.
SKIPPED_DIRS = {".git", ".agents", ".intent", ".claude", "node_modules", "__pycache__"}

REQUIRED_ROBOTS_TOKENS = ("noindex", "nofollow")


def banned_name(ch: str) -> str | None:
    """The plain name of a banned mark, or None when the character is allowed."""
    if ch in BANNED_SINGLE:
        return BANNED_SINGLE[ch]
    cp = ord(ch)
    for lo, hi in ARROW_RANGES:
        if lo <= cp <= hi:
            return "arrow glyph"
    return None


def glyph_findings(text: str, label: str, decode_entities: bool) -> list[str]:
    """One finding per line that shows a banned mark.

    With `decode_entities`, each line is read the way a browser shows it, so
    `&mdash;` and `&#8212;` count the same as the typed character, and a CSS
    escape of a banned code point counts too.
    """
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        shown = html.unescape(line) if decode_entities else line
        names = []
        for ch in shown:
            name = banned_name(ch)
            if name and name not in names:
                names.append(name)
        if decode_entities:
            for m in CSS_ESCAPE.finditer(line):
                name = banned_name(chr(int(m.group(1), 16)))
                if name and name + " (escape)" not in names:
                    names.append(name + " (escape)")
        if names:
            out.append(f"{label}:{n}: banned mark: {', '.join(names)}")
    return out


class _RobotsMeta(HTMLParser):
    """Collects every <meta name="robots"> tag and whether it sits in <head>.

    A tag inside an HTML comment is not seen, which is the point: a
    commented-out tag protects nothing.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.tags: list[tuple[bool, set[str]]] = []

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.in_head = True
        elif tag == "meta":
            a = {k.lower(): (v or "") for k, v in attrs}
            if a.get("name", "").strip().lower() == "robots":
                tokens = {t.strip().lower() for t in a.get("content", "").split(",") if t.strip()}
                self.tags.append((self.in_head, tokens))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False


def robots_meta_findings(page: str, label: str = "index.html") -> list[str]:
    """The page must carry a robots meta tag in its head that says both
    noindex and nofollow, and no second robots tag that says less."""
    parser = _RobotsMeta()
    parser.feed(page)
    parser.close()
    if not parser.tags:
        return [f"{label}: no <meta name=\"robots\"> tag, so search engines may index the page"]
    out = []
    if not any(in_head for in_head, _ in parser.tags):
        out.append(f"{label}: the robots meta tag is outside <head>, where crawlers do not read it")
    for _, tokens in parser.tags:
        missing = [t for t in REQUIRED_ROBOTS_TOKENS if t not in tokens]
        if missing:
            said = ", ".join(sorted(tokens)) or "nothing"
            out.append(f"{label}: a robots meta tag says {said}; it must say {' and '.join(missing)} as well")
    return out


def robots_txt_findings(text: str, label: str = "robots.txt") -> list[str]:
    """Every group in robots.txt must shut the whole site (`Disallow: /`),
    one group must speak to every crawler (`User-agent: *`), and no line may
    open a path back up (`Allow:`)."""
    groups: list[dict] = []
    current: dict | None = None
    last_was_agent = False
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, value = (p.strip() for p in line.split(":", 1))
        field = field.lower()
        if field == "user-agent":
            if current is None or not last_was_agent:
                current = {"agents": [], "disallow": [], "line": n}
                groups.append(current)
            current["agents"].append(value.lower())
            last_was_agent = True
            continue
        last_was_agent = False
        if field == "allow" and value:
            out.append(f"{label}:{n}: an Allow line opens {value} to crawlers")
        elif field == "disallow" and current is not None:
            current["disallow"].append(value)
    if not any("*" in g["agents"] for g in groups):
        out.append(f"{label}: no group for every crawler (User-agent: *)")
    for g in groups:
        if "/" not in g["disallow"]:
            who = ", ".join(g["agents"])
            out.append(f"{label}:{g['line']}: the group for {who} does not say Disallow: /")
    return out


def scanned_files(root: Path) -> list[Path]:
    """Every file under the folder that a reader sees, skipping the folders
    named in SKIPPED_DIRS."""
    found = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIPPED_DIRS for part in rel.parts):
            continue
        if path.is_file() and path.suffix.lower() in SCANNED_SUFFIXES:
            found.append(path)
    return found


def check(root: Path) -> tuple[list[str], int]:
    """All findings for one folder, and how many files were read for marks."""
    findings: list[str] = []

    page = root / "index.html"
    if page.is_file():
        findings += robots_meta_findings(page.read_text(encoding="utf-8", errors="replace"))
    else:
        findings.append("index.html: missing, so the robots tag cannot be checked")

    robots = root / "robots.txt"
    if robots.is_file():
        findings += robots_txt_findings(robots.read_text(encoding="utf-8", errors="replace"))
    else:
        findings.append("robots.txt: missing, so crawlers are told nothing")

    files = scanned_files(root)
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            findings.append(f"{path.relative_to(root)}: not valid UTF-8, so it cannot be read for banned marks")
            continue
        decode = path.suffix.lower() in {".html", ".htm", ".css"}
        findings += glyph_findings(text, str(path.relative_to(root)), decode)
    return findings, len(files)


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path(__file__).resolve().parent.parent
    if not root.is_dir():
        print(f"site check: {root} is not a folder", file=sys.stderr)
        return 1
    findings, count = check(root)
    if findings:
        for line in findings:
            print(line)
        print(f"site check FAILED: {len(findings)} finding(s) in {root.name}")
        return 1
    print(f"site check ok: robots tag and robots.txt keep crawlers out; {count} file(s) carry no banned mark")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
