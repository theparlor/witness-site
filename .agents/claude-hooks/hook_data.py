#!/usr/bin/env python3
# hook_data.py: a helper of the hooks here, carried by the session kit.
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/hook_data.py, kit 55; history lives in the source.
# Never edit it here: a kit update overwrites it.
"""hook_data.py: the one loader for the data files the hooks and gates read. One home per rule.

Why it exists (2026-12-05, QMT-01M935RCW8WYD2AM0FJA7Y2A2H): the same word lists and facts had been
copied into the code of several enforcers. The glyph table sat in four places, the Legatus host names
in two guards, a client's repo path in a third, a client alias table in a fourth. A copy drifts: one
enforcer learns a new glyph or host and the others go on missing it. The rule now: each list or fact
lives in exactly one data file, every enforcer reads it through this module, and no copy stays in code.
Client facts stay in the client's own repo and are read by path; Core holds the mechanism only.

What it loads
  glyph_table()            hooks/glyph-table.json beside this file (the no-dash-glyph rule, WS-DDR-160).
                           HOOK_GLYPH_TABLE names another file (tests).
  fleet()                  the fleet host registry, fleet-hosts.json in the multi-machine-operator
                           bootstrap folder (Core/products/_intake/2026-09-22-multi-machine-operator/
                           bootstrap/). FLEET_HOSTS_FILE names another file (tests).
  fleet_hosts(role)        the host names, short names and addresses of the machines with that role.
  engagement_registry(repo)  <repo>/.agents/engagement-aliases.yaml through the Witness alias reader
                           (Core/products/witness/src/engagement_aliases.py, WS-DDR-153): no second parser.
  engagement_gates(repo)   the gate data file that registry points to with its `gates:` key.

Fail closed: anything missing, unreadable or malformed raises DataUnavailable with the path and the
reason. A caller that blocks must block on it (and say which file to restore); it must never fall back
to a list of its own, because that list would be the copy this module exists to remove.

Where files are looked for: the Workspaces tree that holds this file first (so a hook resolved through
its ~/.claude/hooks symlink, or run from a session worktree, reads the checkout it belongs to), then
WORKSPACES_ROOT, then ~/Workspaces.

Stdlib only and Python 3.9 safe: legatus-recorder-guard.sh runs on Legatus's /usr/bin/python3 3.9.
This module only reads; it reports nothing to Witness itself (the enforcer that acts reports).
Tests: tests/test_one_home_data.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

HOOK_DIR = Path(os.path.dirname(os.path.realpath(__file__)))
GLYPH_TABLE = HOOK_DIR / "glyph-table.json"
FLEET_REL = Path("Core") / "products" / "_intake" / "2026-09-22-multi-machine-operator" / "bootstrap" / "fleet-hosts.json"
ALIAS_REL = Path(".agents") / "engagement-aliases.yaml"
WITNESS_ALIASES_REL = Path("Core") / "products" / "witness" / "src" / "engagement_aliases.py"
GATES_KEY = "gates"


class DataUnavailable(RuntimeError):
    """A data file a hook or gate needs is missing, unreadable or malformed."""


# ---------------------------------------------------------------- where

def workspaces_root() -> Path:
    return Path(os.environ.get("WORKSPACES_ROOT") or Path.home() / "Workspaces")


def _roots():
    """Workspaces roots to look in, in order: the tree holding this file, WORKSPACES_ROOT, ~/Workspaces."""
    out = []
    try:
        own = HOOK_DIR.parents[3]
        if (own / "Core").is_dir():
            out.append(own)
    except IndexError:
        pass
    for r in (workspaces_root(), Path.home() / "Workspaces"):
        if r not in out:
            out.append(r)
    return out


def _find(rel: Path):
    for r in _roots():
        p = r / rel
        if p.is_file():
            return p
    return None


def _read_json(path: Path, what: str):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DataUnavailable(f"{what} missing: {path}")
    except (OSError, UnicodeError, ValueError) as e:
        raise DataUnavailable(f"{what} unreadable: {path} ({type(e).__name__}: {e})")


# ---------------------------------------------------------------- glyph table

def glyph_table(path=None) -> dict:
    """{"path", "banned": {glyph: name} in table order, "bullet_exempt": set, "egress_class": regex class}."""
    p = Path(path or os.environ.get("HOOK_GLYPH_TABLE") or GLYPH_TABLE)
    raw = _read_json(p, "glyph table")
    try:
        banned = {}
        for e in raw["banned"]:
            g, name = e["glyph"], e["name"]
            if not (isinstance(g, str) and len(g) == 1 and isinstance(name, str) and name):
                raise ValueError(f"bad banned entry {e!r}")
            banned[g] = name
        exempt = set(raw["bullet_exempt"])
        if not banned or any(not (isinstance(g, str) and len(g) == 1) for g in exempt):
            raise ValueError("banned is empty or bullet_exempt holds a non-glyph")
        parts = []
        for first, last in raw["egress_ranges"]:
            if not (len(first) == 1 and len(last) == 1 and first <= last):
                raise ValueError(f"bad egress range {first!r}..{last!r}")
            parts.append(re.escape(first) if first == last else re.escape(first) + "-" + re.escape(last))
        if not parts:
            raise ValueError("egress_ranges is empty")
    except (KeyError, TypeError, ValueError) as e:
        raise DataUnavailable(f"glyph table malformed: {p} ({type(e).__name__}: {e})")
    return {"path": str(p), "banned": banned, "bullet_exempt": exempt, "egress_class": "[" + "".join(parts) + "]"}


# ---------------------------------------------------------------- fleet hosts

def fleet_file():
    env = os.environ.get("FLEET_HOSTS_FILE")
    if env:
        return Path(env)
    return _find(FLEET_REL) or (workspaces_root() / FLEET_REL)


def fleet(path=None) -> dict:
    """The fleet registry: {"path", "machines": [{name, role, short, hostnames, local_suffix, addresses}]}."""
    p = Path(path) if path else fleet_file()
    return fleet_from(_read_json(p, "fleet host registry"), p)


def fleet_from(raw, where="<registry text>") -> dict:
    """A registry already loaded from JSON, parsed exactly as fleet() parses the file. A guard that
    compares a registry before and after a write reads both through here, so the two never disagree
    on case, padding or the local suffix."""
    p = where
    try:
        machines = []
        for m in raw["machines"]:
            rec = {
                "name": str(m["name"]),
                "role": str(m["role"]).strip().lower(),
                "short": [str(s).lower() for s in m.get("short", [])],
                "hostnames": [str(h).lower() for h in m.get("hostnames", [])],
                "local_suffix": str(m.get("local_suffix") or ""),
                "addresses": [str(a) for a in m.get("addresses", [])],
            }
            machines.append(rec)
        if not machines:
            raise ValueError("no machines")
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise DataUnavailable(f"fleet host registry malformed: {p} ({type(e).__name__}: {e})")
    return {"path": str(p), "machines": machines}


def fleet_hosts(role: str, path=None, registry=None) -> dict:
    """Every way a command can name the machines with this role.

    {"names": host names, "local": host names with the local suffix, "short": short names,
     "addresses": addresses, "all": the union, lowercased}. Raises DataUnavailable when the registry
    is missing or names no machine with the role. Pass registry (from fleet_from) to read one that is
    not on disk."""
    reg = registry if registry is not None else fleet(path)
    ms = [m for m in reg["machines"] if m["role"] == role.strip().lower()]
    if not ms:
        raise DataUnavailable(f"fleet host registry names no {role} machine: {reg['path']}")
    names = [h for m in ms for h in m["hostnames"]]
    local = [h + m["local_suffix"] for m in ms if m["local_suffix"] for h in m["hostnames"]]
    short = [s for m in ms for s in m["short"]]
    addrs = [a for m in ms for a in m["addresses"]]
    if not (names or addrs):
        raise DataUnavailable(f"fleet host registry gives the {role} machine no host name or address: {reg['path']}")
    return {"path": reg["path"], "names": names, "local": local, "short": short, "addresses": addrs,
            "local_suffixes": sorted({m["local_suffix"] for m in ms if m["local_suffix"]}),
            "all": sorted({x.lower() for x in names + local + short + addrs})}


# ---------------------------------------------------------------- engagement registry and gate data

_ALIASES_MOD = None


def _aliases_module():
    """The Witness engagement alias reader, loaded by path (it is the one parser for the registry)."""
    global _ALIASES_MOD
    if _ALIASES_MOD is not None:
        return _ALIASES_MOD
    p = _find(WITNESS_ALIASES_REL)
    if p is None:
        raise DataUnavailable(f"engagement alias reader missing: {WITNESS_ALIASES_REL} under {', '.join(map(str, _roots()))}")
    try:
        name = "witness_engagement_aliases"
        spec = importlib.util.spec_from_file_location(name, str(p))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod  # its dataclass looks itself up there while it loads
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(name, None)
            raise
        for need in ("parse_alias_file", "AliasFileError", "_KEY_RE", "_scalar"):
            getattr(mod, need)
    except Exception as e:
        raise DataUnavailable(f"engagement alias reader unusable: {p} ({type(e).__name__}: {e})")
    _ALIASES_MOD = mod
    return mod


def engagement_registry(repo) -> dict:
    """<repo>/.agents/engagement-aliases.yaml: canonical, folder, aliases, codenames, plus the gates pointer."""
    repo = Path(repo)
    path = repo / ALIAS_REL
    mod = _aliases_module()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise DataUnavailable(f"engagement registry missing: {path}")
    except (OSError, UnicodeError) as e:
        raise DataUnavailable(f"engagement registry unreadable: {path} ({type(e).__name__})")
    try:
        data = mod.parse_alias_file(text)
        pointer = None
        for n, line in enumerate(text.splitlines(), 1):
            if line[:1].isspace() or line.lstrip().startswith("#"):
                continue
            m = mod._KEY_RE.match(line.strip())
            if m and m.group(1) == GATES_KEY:
                pointer = mod._scalar(m.group(2) or "", n) or None
    except mod.AliasFileError as e:
        raise DataUnavailable(f"engagement registry malformed: {path} ({e})")
    data = dict(data)
    data[GATES_KEY] = pointer
    data["path"] = str(path)
    return data


def engagement_gates(repo) -> dict:
    """The gate data file the registry's `gates:` key points to (a path inside the repo), parsed."""
    repo = Path(repo)
    reg = engagement_registry(repo)
    pointer = reg.get(GATES_KEY)
    if not pointer:
        raise DataUnavailable(f"engagement registry declares no gate data (no `{GATES_KEY}:` key): {reg['path']}")
    target = (repo / pointer).resolve()
    try:
        target.relative_to(repo.resolve())
    except ValueError:
        raise DataUnavailable(f"gate data path leaves the repo: {pointer!r} in {reg['path']}")
    data = _read_json(target, "engagement gate data")
    if not isinstance(data, dict):
        raise DataUnavailable(f"engagement gate data malformed (not an object): {target}")
    data["_path"] = str(target)
    data["_registry"] = reg
    return data
