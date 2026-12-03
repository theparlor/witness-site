#!/usr/bin/env python3
"""scan.py - the repo-kit secret scanner (Stage 0 item S0-06, design 30 principle P2).

Standard library only, so it runs unchanged on Aurelius, Faustina, Legatus (no Homebrew) and in
cloud containers. It reads WHOLE objects: no byte cap, no sampling. A large object is streamed in
chunks with an exact overlap rule, never skipped; anything it could not read is listed in the
`unscanned` field with its size and the reason, so a clean result is never a silent partial one.

Two modes:

    scan.py files PATH [PATH ...]                     scan files or folders on disk
    scan.py git REPO --include REF [...] [--exclude REF ...]
                                                     scan every object reachable from the include
                                                     refs and not from the exclude refs: all blobs,
                                                     commit messages and tag messages

Output is one JSON document on stdout. It carries `scanner_id` (the value for the future
Checkpoint-Scanner trailer), `rules_version`, `coverage` (what this scanner can and cannot see),
the counts, the findings and the unscanned list. A finding carries the rule id, its class, the object
id, the byte offset, a short MASKED form and an 8 hex hash prefix of the value. Never the value.

Exit status: 0 nothing found, 1 findings (not accepted), 2 something could not be scanned or an
error. `--report-only` makes findings exit 0 (report mode: the backup path changes nothing yet).

An accepted-findings file (`--allowlist FILE`, JSON {"accepted": [{"rule": ..., "hash": "<hex
prefix of the value's sha256, 8 or more>", "reason": ...}]}) moves a finding to `accepted`: counted,
never hidden.

One Witness event per run (org_design_tooling.repo_scan), fail-open, names and counts only.
"""
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCANNER_VERSION = "1"
DEFAULT_RULES = HERE / "rules.json"
CHUNK = 8 * 1024 * 1024          # read size; a memory choice, not a limit on what is scanned
MAX_MATCH = 4400                 # every rule's match is bounded by this (rules.json max_match_len)
OVERLAP = 2 * MAX_MATCH + 200    # bytes carried to the next chunk
BATCH_FLAGS = ("--batch",)


# ---------------------------------------------------------------- rules

class RuleSet:
    def __init__(self, path=None):
        path = Path(path) if path else DEFAULT_RULES
        raw = path.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
        self.version = doc["rules_version"]
        self.sha8 = hashlib.sha256(raw).hexdigest()[:8]
        self.coverage = list(doc.get("coverage", []))
        self.placeholders = [p.lower().encode() for p in doc.get("placeholders", [])]
        self.max_match = int(doc.get("max_match_len", MAX_MATCH))
        self.rules = []
        for r in doc["rules"]:
            flags = re.IGNORECASE if r.get("icase") else 0
            kws = [k.lower().encode() if r.get("icase") else k.encode() for k in r.get("keywords", [])]
            self.rules.append({
                "id": r["id"], "cls": r["class"], "re": re.compile(r["pattern"].encode(), flags),
                "group": int(r.get("group", 0)), "reveal": int(r.get("reveal", 0)),
                "kws": kws, "icase": bool(r.get("icase")),
                "entropy_min": float(r.get("entropy_min", 0)),
                "ph": bool(r.get("placeholder_filter")),
                "digit_letter": bool(r.get("need_digit_and_letter")),
                "mixed": bool(r.get("need_mixed")),
                "tail": int(r.get("tail_bytes", 0)),
                "skip_suffix": [s.encode() for s in r.get("skip_suffix", [])],
            })

    @property
    def scanner_id(self):
        return f"odt-scan/{SCANNER_VERSION}+rules/{self.version}/{self.sha8}"


def entropy(b):
    if not b:
        return 0.0
    n = len(b)
    counts = {}
    for c in b:
        counts[c] = counts.get(c, 0) + 1
    return -sum((v / n) * math.log2(v / n) for v in counts.values())


def mask(value, reveal):
    """A short masked form: the first `reveal` bytes (a rule's public prefix, never secret bits),
    stars, and the length. Generic values reveal nothing."""
    head = value[:reveal].decode("ascii", "replace") if reveal else ""
    head = "".join(ch if ch.isprintable() else "?" for ch in head)
    return f"{head}****({len(value)})"


def _passes(rule, value, rs):
    if rule["skip_suffix"] and any(value.endswith(s) for s in rule["skip_suffix"]):
        return False
    if rule["entropy_min"] and entropy(value) < rule["entropy_min"]:
        return False
    if rule["digit_letter"]:
        if not (any(48 <= c <= 57 for c in value) and any(65 <= c <= 90 or 97 <= c <= 122 for c in value)):
            return False
    if rule["mixed"]:
        if not (any(48 <= c <= 57 for c in value) and any(65 <= c <= 90 for c in value)
                and any(97 <= c <= 122 for c in value)):
            return False
    if rule["ph"]:
        low = value.lower()
        if any(p in low for p in rs.placeholders):
            return False
        if len(set(value)) < 6:
            return False
    return True


def scan_bytes(data, rs, base=0, drop_end_after=None):
    """Yield raw findings in `data` (bytes). `base` is the absolute offset of data[0].
    A match that ends after `drop_end_after` (an index into data) is deferred to the next chunk."""
    low = None
    for rule in rs.rules:
        if rule["kws"]:
            hay = data
            if rule["icase"]:
                if low is None:
                    low = data.lower()
                hay = low
            if not any(k in hay for k in rule["kws"]):
                continue
        for m in rule["re"].finditer(data):
            if drop_end_after is not None and m.end() > drop_end_after:
                continue
            g = rule["group"]
            value = m.group(g)
            if not _passes(rule, value, rs):
                continue
            start = m.start(g)
            hashed = value
            if rule["tail"]:
                hashed = value + data[m.end(g):m.end(g) + rule["tail"]]
            yield {
                "rule": rule["id"], "class": rule["cls"], "offset": base + start,
                "masked": mask(value, rule["reveal"]),
                "hash": hashlib.sha256(hashed).hexdigest()[:16],
            }


def scan_stream(read, size, rs, chunk=CHUNK, overlap=OVERLAP):
    """Scan `size` bytes obtained through read(n) -> bytes, in chunks, exactly: a match that straddles
    a chunk edge is found once, whole. Needs chunk > overlap."""
    if chunk <= overlap:
        raise ValueError("chunk must exceed overlap")
    margin = rs.max_match
    pos = 0
    tail = b""
    seen = set()
    while pos < size:
        n = min(chunk, size - pos)
        buf = read(n)
        if len(buf) != n:
            raise OSError(f"short read: wanted {n}, got {len(buf)}")
        data = tail + buf
        base = pos - len(tail)
        pos += n
        final = pos >= size
        drop = None if final else len(data) - margin
        for f in scan_bytes(data, rs, base, drop):
            key = (f["rule"], f["offset"])
            if key in seen:
                continue
            seen.add(key)
            yield f
        if not final:
            tail = data[-overlap:]
            floor = pos - overlap
            seen = {k for k in seen if k[1] >= floor}
    return


def scan_buffer(data, rs, **kw):
    pos = [0]

    def read(n):
        b = data[pos[0]:pos[0] + n]
        pos[0] += n
        return b
    return list(scan_stream(read, len(data), rs, **kw))


# ---------------------------------------------------------------- accepted findings

def load_allowlist(path):
    if not path:
        return []
    doc = json.loads(Path(path).read_text())
    return list(doc.get("accepted", []))


def is_accepted(f, allow):
    for a in allow:
        h = str(a.get("hash", "")).lower()
        n = min(len(h), 16)
        if a.get("rule") == f["rule"] and n >= 8 and f["hash"][:n] == h[:n]:
            return True
    return False


# ---------------------------------------------------------------- result

class Result:
    def __init__(self, rs, mode):
        self.rs, self.mode = rs, mode
        self.findings, self.accepted, self.unscanned = [], [], []
        self.objects = 0
        self.bytes = 0
        self.skipped_trees = 0

    def add(self, f, allow):
        (self.accepted if is_accepted(f, allow) else self.findings).append(f)

    def by_class(self):
        out = {}
        for f in self.findings:
            out[f["class"]] = out.get(f["class"], 0) + 1
        return out

    def doc(self):
        return {
            "scanner_id": self.rs.scanner_id, "rules_version": self.rs.version, "mode": self.mode,
            "coverage": self.rs.coverage,
            "objects_scanned": self.objects, "bytes_scanned": self.bytes,
            "tree_objects_not_scanned": self.skipped_trees,
            "findings_count": len(self.findings), "findings_by_class": self.by_class(),
            "accepted_count": len(self.accepted),
            "unscanned_count": len(self.unscanned),
            "findings": self.findings, "accepted": self.accepted, "unscanned": self.unscanned,
        }

    def exit_code(self, report_only=False):
        if self.unscanned:
            return 2
        if self.findings and not report_only:
            return 1
        return 0


# ---------------------------------------------------------------- files mode

def scan_files(paths, rs, allow, chunk=CHUNK, overlap=OVERLAP):
    res = Result(rs, "files")
    todo = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if d != ".git"]
                todo.extend(Path(root) / f for f in sorted(files))
        else:
            todo.append(p)
    for p in todo:
        try:
            size = p.stat().st_size
            with open(p, "rb") as fh:
                for f in scan_stream(fh.read, size, rs, chunk, overlap):
                    f["object"] = "file:" + hashlib.sha256(str(p).encode()).hexdigest()[:8]
                    res.add(f, allow)
            res.objects += 1
            res.bytes += size
        except OSError as e:
            res.unscanned.append({"object": "file:" + hashlib.sha256(str(p).encode()).hexdigest()[:8],
                                  "size": None, "reason": f"read error: {e.__class__.__name__}"})
    return res


# ---------------------------------------------------------------- git mode

def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True)


def scan_git(repo, include, exclude, rs, allow, chunk=CHUNK, overlap=OVERLAP, with_paths=False):
    """Scan every object reachable from `include` and not from `exclude` (ref names or hashes)."""
    res = Result(rs, "git")
    args = ["rev-list", "--objects", *include]
    if exclude:
        args += ["--not", *exclude]
    lst = subprocess.Popen(["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    oids, paths = [], {}
    for line in lst.stdout:
        parts = line.rstrip(b"\n").split(b" ", 1)
        oid = parts[0].decode()
        oids.append(oid)
        if with_paths and len(parts) > 1:
            paths[oid] = parts[1].decode("utf-8", "replace")
    err = lst.stderr.read()
    if lst.wait() != 0:
        res.unscanned.append({"object": "rev-list", "size": None,
                              "reason": "rev-list failed: " + err.decode("utf-8", "replace")[:200]})
        return res
    if not oids:
        return res
    proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1 << 20)

    def feed():
        try:
            for oid in oids:
                proc.stdin.write(oid.encode() + b"\n")
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
    threading.Thread(target=feed, daemon=True).start()
    out = proc.stdout
    for oid in oids:
        header = out.readline()
        if not header:
            res.unscanned.append({"object": oid, "size": None, "reason": "cat-file ended early"})
            break
        hp = header.split()
        if len(hp) == 2 and hp[1] == b"missing":
            res.unscanned.append({"object": oid, "size": None, "reason": "object missing from the store"})
            continue
        otype, size = hp[1].decode(), int(hp[2])
        if otype == "tree":
            _drain(out, size)
            out.read(1)
            res.skipped_trees += 1
            continue
        try:
            for f in scan_stream(out.read, size, rs, chunk, overlap):
                f["object"], f["type"] = oid, otype
                if with_paths and oid in paths:
                    f["path"] = paths[oid]
                res.add(f, allow)
            res.objects += 1
            res.bytes += size
        except OSError as e:
            res.unscanned.append({"object": oid, "size": size, "reason": f"read error: {e}"})
            break
        out.read(1)  # the newline git writes after every object body
    proc.stdout.close()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
    return res


def _drain(out, size):
    left = size
    while left:
        b = out.read(min(left, CHUNK))
        if not b:
            raise OSError("short read draining a tree")
        left -= len(b)


# ---------------------------------------------------------------- witness (fail-open)

def _witness_action():
    try:
        import importlib.util
        bridge = HERE.parent.parent / "src" / "witness_bridge.py"
        spec = importlib.util.spec_from_file_location("odt_witness_bridge_scan", bridge)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.action
    except Exception:
        import contextlib

        @contextlib.contextmanager
        def _noop(event, **kw):
            yield {"outcome": "ok", "target": kw.get("target"), "attrs": {}}
        return _noop


# ---------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rules", help="rule file (default: rules.json beside this script)")
    ap.add_argument("--allowlist", help="accepted-findings JSON")
    ap.add_argument("--report-only", action="store_true", help="findings do not change the exit status")
    ap.add_argument("--with-paths", action="store_true", help="include file paths in findings (client repos: keep the output inside that repo)")
    sub = ap.add_subparsers(dest="mode", required=True)
    f = sub.add_parser("files")
    f.add_argument("paths", nargs="+")
    g = sub.add_parser("git")
    g.add_argument("repo")
    g.add_argument("--include", nargs="+", required=True)
    g.add_argument("--exclude", nargs="*", default=[])
    sub.add_parser("id", help="print the scanner id (the Checkpoint-Scanner trailer value)")
    a = ap.parse_args(argv)
    rs = RuleSet(a.rules)
    if a.mode == "id":
        print(rs.scanner_id)
        return 0
    allow = load_allowlist(a.allowlist)
    with _witness_action()("org_design_tooling.repo_scan", target=a.mode,
                           rules_version=rs.version, report_only=bool(a.report_only)) as ev:
        t0 = time.monotonic()
        try:
            res = scan_files(a.paths, rs, allow) if a.mode == "files" else \
                scan_git(a.repo, a.include, a.exclude, rs, allow, with_paths=a.with_paths)
        except Exception as e:  # a scanner crash is exit 2, never a silent clean
            print(json.dumps({"scanner_id": rs.scanner_id, "error": e.__class__.__name__}))
            ev["outcome"] = "error"
            return 2
        ev["attrs"].update(objects=res.objects, bytes=res.bytes, findings=len(res.findings),
                           accepted=len(res.accepted), unscanned=len(res.unscanned),
                           by_class=res.by_class(), seconds=round(time.monotonic() - t0, 2))
        json.dump(res.doc(), sys.stdout, indent=1)
        sys.stdout.write("\n")
        rc = res.exit_code(a.report_only)
        ev["outcome"] = "ok" if rc == 0 else ("blocked" if rc == 1 else "error")
        return rc


if __name__ == "__main__":
    sys.exit(main())
