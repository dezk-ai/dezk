"""Bounded adapters for user-authored Hermes skills in persistent guest storage."""

import copy
import importlib
import json
import os
from pathlib import Path
import re
import shutil

try:
    _overlay = (importlib.import_module(".hermes_overlay", __package__) if __package__
                else importlib.import_module("hermes_overlay"))
except ModuleNotFoundError as exc:
    if exc.name != (f"{__package__}.hermes_overlay" if __package__ else "hermes_overlay"):
        raise
    _overlay = None


from .protocol import LOCAL_TOOL_DECLARATIONS


MAX_SKILLS = 64
MAX_LINKED_FILES = 64
MAX_SOURCE_BYTES = 64 * 1024
MAX_RESULT_BYTES = 12 * 1024
MAX_FRONTMATTER_BYTES = 8 * 1024
NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\Z")


def _root():
    return Path(os.environ.get("HERMES_HOME", "/run/workspace/hermes")) / "skills"


# The skill tools also offer the skills that the pinned Hermes source puts in the image.
# The image folder is read-only: a member's own skill of the same name wins, and skill_remove never reaches it.
IMAGE_SKILLS = Path("/opt/hermes-agent/skills")
# Image skills that a Dezk computer does not offer, by folder name, with the reason.
IMAGE_SKILLS_LEFT_OUT = {
    **dict.fromkeys(("apple-notes", "apple-reminders", "findmy", "imessage"), "macOS only"),
    **dict.fromkeys(("claude-code", "codex", "opencode"),
                    "runs a second agent with its own model key, outside the host loop and the host model gate"),
    "hermes-agent": "configures Hermes itself; Dezk runs Hermes with a fixed configuration under the host loop",
    "computer-use": "needs the Hermes computer_use tool, which a Dezk computer does not offer",
    "inspecting-hermes-desktop-dom": "for the Hermes desktop app, which a Dezk computer does not run",
    "hermes-agent-skill-authoring": "writes skills into the store; Dezk drafts them for the member's Save (ADR 0202)",
    "teams-meeting-pipeline": "needs the Hermes Teams gateway and inbound Graph webhooks",
    **dict.fromkeys(("product-price-monitor", "competitor-news-monitor"),
                    "schedules with the Hermes cronjob tool; Dezk routines schedule work"),
}
# The terminal Python does not import the sealed Hermes runtime, which the image skills' scripts need.
IMAGE_SKILL_NOTE = ("This skill comes with the computer image and is read-only. Run its Python scripts as "
                    "HERMES_HOME=/run/workspace/hermes PYTHONPATH=/opt/hermes-agent:/opt/hermes-runtime/site-packages "
                    "/opt/hermes-venv/bin/python <directory>/scripts/<script>.py. Files that a script keeps, such as "
                    "an OAuth token, stay in this computer, and anything that runs here can read them.")


def _failure(message):
    return json.dumps({"success": False, "error": message}, separators=(",", ":"))


class _ScanRefused(Exception):
    """Native policy refused the scanned bundle."""

    def __init__(self, result=None, allowed=False):
        super().__init__("scan refused")
        self.result, self.allowed = result, allowed


SCAN_FINDINGS = 8
SCAN_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,48}\Z")
SCAN_FILE = re.compile(r"[A-Za-z0-9_./-]{1,96}\Z")
SCAN_SEVERITIES = ("critical", "high", "medium", "low")


def _scan_token(value, pattern=SCAN_TOKEN):
    return value if isinstance(value, str) and pattern.fullmatch(value) else "other"


def _scan_refusal(refused):
    """Why the scanner refused, from the scan's closed fields only.

    The matched text and the finding descriptions are left out: they can quote the downloaded files,
    which are untrusted. A file name is kept only when it is a plain relative path.
    """
    result = refused.result
    verdict = getattr(result, "verdict", None)
    trust = getattr(result, "trust_level", None)
    findings = list(getattr(result, "findings", None) or [])
    order = {severity: index for index, severity in enumerate(SCAN_SEVERITIES)}
    findings.sort(key=lambda finding: order.get(getattr(finding, "severity", None), len(order)))
    shown = []
    for finding in findings[:SCAN_FINDINGS]:
        line = getattr(finding, "line", 0)
        shown.append({"severity": _scan_token(getattr(finding, "severity", None)),
                      "category": _scan_token(getattr(finding, "category", None)),
                      "pattern": _scan_token(getattr(finding, "pattern_id", None)),
                      "file": _scan_token(getattr(finding, "file", None), SCAN_FILE),
                      "line": line if type(line) is int and 0 <= line < 10 ** 7 else 0})
    return json.dumps({
        "success": False,
        "error": ("The native skill scanner refused this download. Nothing was installed. "
                  "Tell the user the verdict and the findings; do not fetch or install this skill another way."),
        "scan": {"verdict": verdict if verdict in ("safe", "caution", "dangerous") else "unknown",
                 "trust_level": _scan_token(trust),
                 "decision": "needs confirmation" if refused.allowed is None else "blocked",
                 "finding_count": len(findings), "findings": shown}},
        ensure_ascii=False, separators=(",", ":"))


class _IncompleteDownload(Exception):
    """The native source returned a bundle without all required files."""


class _AlreadyInstalled(Exception):
    """A skill of that name occupies the store; ADR 0088 never replaces one."""


def _instructions(content):
    """The skill's own text, with its front matter removed."""
    lines = content.splitlines()
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                lines = lines[index + 1:]
                break
        else:
            lines = []
    return "\n".join(lines).strip()


class _AliasRefused(ValueError):
    """Skill front matter used a YAML alias."""


def _safe_yaml(text):
    """Safe YAML without aliases: skill text is untrusted.

    `ruamel.yaml` is in both pinned Hermes closures; Hermes 0.22.5 no longer
    ships PyYAML. The event stream is read first, so an alias is refused
    before any node is built.
    """
    from ruamel.yaml import YAML
    from ruamel.yaml.events import AliasEvent
    loader = YAML(typ="safe", pure=True)
    if any(isinstance(event, AliasEvent) for event in loader.parse(text)):
        raise _AliasRefused("aliases are not allowed")
    return loader.load(text)


def _frontmatter(content):
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    for index, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            head = "\n".join(lines[1:index])
            if len(head.encode("utf-8")) > MAX_FRONTMATTER_BYTES:
                return {}
            from ruamel.yaml import YAMLError
            try:
                value = _safe_yaml(head)
            except (YAMLError, _AliasRefused):
                # Not valid YAML: read it line by line, as before an internal issue.
                value = {}
                for item in head.splitlines():
                    key, separator, text = item.partition(":")
                    if separator and text.strip():
                        value.setdefault(key.strip(), text.strip().strip("\"'"))
            return value if isinstance(value, dict) else {}
    return {}


def _metadata(content, fallback):
    """The YAML frontmatter's name and description; a block-scalar description is one line."""
    values = _frontmatter(content)
    name, description = values.get("name"), values.get("description")
    name = name if isinstance(name, str) and NAME.fullmatch(name) else fallback
    description = " ".join(description.split())[:512] if isinstance(description, str) else ""
    return name, description


def _skill_files(root=None):
    image = root is not None
    root = _root() if root is None else root
    if not image:
        root.mkdir(parents=True, exist_ok=True)
    elif not root.is_dir():
        return root, []
    resolved_root = root.resolve()
    found = []
    for skill_file in sorted(root.rglob("SKILL.md")):
        try:
            resolved = skill_file.resolve(strict=True)
            relative = resolved.relative_to(resolved_root)
            if (len(relative.parts) > 4 or any(part.startswith(".") for part in relative.parts)
                    or not NAME.fullmatch(skill_file.parent.name)
                    or image and skill_file.parent.name in IMAGE_SKILLS_LEFT_OUT):
                continue
            if resolved.stat().st_size > MAX_SOURCE_BYTES:
                continue
            found.append((skill_file.parent.name, resolved))
        except (OSError, RuntimeError):
            continue
        if len(found) == MAX_SKILLS:
            break
    return resolved_root, found


def _offered_files():
    """(root, folder name, SKILL.md, read-only) of each offered skill: the member's store, then the image's
    skills whose folder name the store does not use."""
    root, files = _skill_files()
    offered = [(root, fallback, skill_file, False) for fallback, skill_file in files]
    if not getattr(_overlay, "INCLUDE_IMAGE_SKILLS", True):
        return offered
    own = {fallback for fallback, _skill in files}
    image_root, image_files = _skill_files(IMAGE_SKILLS)
    offered += [(image_root, fallback, skill_file, True) for fallback, skill_file in image_files
                if fallback not in own]
    return offered


def bounded_skills_list(arguments):
    """List local persistent skills and the image's skills; no plugins, hubs or scans."""
    if type(arguments) is not dict or arguments:
        return _failure("skills_list accepts no arguments.")
    skills, names = [], set()
    for _root_path, fallback, skill_file, image in _offered_files():
        try:
            content = skill_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        name, description = _metadata(content, fallback)
        if image and name in names:
            continue  # A member's own skill of the same name wins over an image skill.
        names.add(name)
        entry = {"name": name, "description": description}
        if not _instructions(content):
            # An empty SKILL.md is a directory, not a skill: an interrupted or
            # refused install leaves one behind, and reporting it as installed
            # had a bot announce a capability with nothing behind it
            # (the product owner's stocks skill, 2026-09-22).
            entry["unusable"] = "This skill has no instructions; reinstall it."
        skills.append(entry)
    return json.dumps({"success": True, "skills": skills, "count": len(skills)},
                      ensure_ascii=False, separators=(",", ":"))


def _hub_session():
    """One pooled hub client for a whole search or install. Outside it, Hermes opens and closes a
    connection for each request: a ClawHub catalog walk of about 250 pages used 680 guest connections
    and reached the window's connection budget on dev (generation 1219, 2026-11-12)."""
    from contextlib import nullcontext
    try:
        from tools.skills_hub import skills_hub_http_session
    except ImportError:
        # Only a stub has no such name: the seam check (seams.NAMES) requires it at guest start.
        return nullcontext()
    return skills_hub_http_session()


def bounded_skills_search(arguments, *, search=None):
    """Search the pinned Hermes hub while retaining only bounded public metadata."""
    if (type(arguments) is not dict or set(arguments) != {"query"}
            or not isinstance(arguments["query"], str) or not arguments["query"].strip()
            or len(arguments["query"].encode("utf-8")) > 256):
        return _failure("query must be nonempty and at most 256 UTF-8 bytes.")
    if search is None:
        from tools.skills_hub_github import GitHubAuth
        from tools.skills_hub_search import create_source_router, unified_search

        search = lambda query: unified_search(
            query, create_source_router(GitHubAuth()), source_filter="all", limit=10)
    try:
        with _hub_session():
            found = list(search(arguments["query"].strip()))[:10]
        results = []
        for item in found:
            from .skill_identifiers import search_metadata
            results.append(search_metadata(item))
        encoded = json.dumps({"success": True, "results": results, "count": len(results)},
                             ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
            return _failure("Hub search result exceeds the 12 KiB result bound.")
        return encoded
    except Exception:
        return _failure("Hermes skill hub search failed.")


def _native_install(identifier):
    from hermes_cli.skills_hub import _resolve_source_meta_and_bundle, _sources
    from tools.skills_guard import scan_skill, should_allow_install
    from tools.skills_hub import HubLockFile
    from tools.skills_hub_install import install_from_quarantine, quarantine_bundle

    from .skill_identifiers import resolve_native_bundle, require_native_provenance
    bundle, canonical_identifier = resolve_native_bundle(identifier, _sources(), _resolve_source_meta_and_bundle)
    from .skill_bundle import bundle_available
    if bundle is None:
        return None
    if not bundle_available(bundle):
        raise _IncompleteDownload
    require_native_provenance(identifier, bundle)
    root = _root()
    for path in root.rglob("SKILL.md"):
        if path.parent.name != bundle.name:
            continue
        try:
            usable = bool(_instructions(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeError):
            usable = False
        raise _AlreadyInstalled(
            f"A skill named {bundle.name} is already installed." if usable else
            f"An earlier install left an unusable skill named {bundle.name}; "
            "its directory must be removed before installing it again.")
    quarantine = quarantine_bundle(bundle)
    try:
        result = scan_skill(
            quarantine, source="official" if bundle.source == "official" else identifier)
        allowed, _reason = should_allow_install(result, force=False)
        if allowed is not True:
            raise _ScanRefused(result, allowed)
        install_from_quarantine(quarantine, bundle.name, "", bundle, result)
        record = HubLockFile().get_installed(bundle.name)
        return {"name": bundle.name, **record, "identifier": canonical_identifier} if record else None
    finally:
        if quarantine.exists():
            shutil.rmtree(quarantine, ignore_errors=True)


def _native_uninstall(name):
    """Drop the hub's provenance record for a removed skill, if it has one."""
    from tools.skills_hub import HubLockFile
    HubLockFile().record_uninstall(name)


def bounded_skill_remove(arguments, *, uninstall=None):
    """Remove one installed skill directory from the workspace's own store.

    ADR 0088 never replaces an installed skill, so a name stays occupied until
    the workspace releases it, and an interrupted install could hold a name
    forever. The guest's terminal can already delete the directory; this makes
    it one bounded operation that removes exactly one skill of the store, never
    a linked file, a nested path or the hub's own state.
    """
    if (type(arguments) is not dict or set(arguments) != {"name"}
            or not isinstance(arguments["name"], str)
            or NAME.fullmatch(arguments["name"]) is None):
        return _failure("Use one installed skill name from skills_list.")
    root, files = _skill_files()
    matches = []
    for fallback, skill_file in files:
        try:
            content = skill_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            content = ""
        name, _description = _metadata(content, fallback)
        if arguments["name"] in {name, fallback}:
            matches.append((fallback, skill_file.parent))
    if len(matches) != 1:
        return _failure("Local skill was not found or its name is ambiguous.")
    directory_name, directory = matches[0]
    resolved = directory.resolve()
    # Exactly one skill of the store: never the store itself, never the hub's
    # hidden state, never a directory reached through a link out of it.
    if (resolved.parent != root or resolved == root or directory_name.startswith(".")
            or not resolved.is_dir() or resolved.is_symlink()):
        return _failure("That path is not one installed skill of this workspace.")
    try:
        shutil.rmtree(resolved)
    except OSError:
        return _failure("The skill could not be removed.")
    try:
        (uninstall or _native_uninstall)(directory_name)
    except Exception:
        pass  # The directory is gone; a stale provenance record blocks nothing.
    return json.dumps({"success": True, "removed": directory_name},
                      ensure_ascii=False, separators=(",", ":"))


def bounded_skill_install(arguments, *, install=None):
    """Install one full hub identifier without replacement or interactive input."""
    if (type(arguments) is not dict or set(arguments) != {"identifier"}
            or not isinstance(arguments["identifier"], str)
            or len(arguments["identifier"].encode("utf-8")) > 256
            or IDENTIFIER.fullmatch(arguments["identifier"]) is None):
        return _failure("Use one full identifier returned by skills_search.")
    from .skill_identifiers import (install_binding, UnsupportedSkillIdentifier,
                                    SkillLookupUnavailable, SkillIdentityMismatch)
    try:
        with _hub_session():
            install_binding(arguments['identifier'])
            installed = (install or _native_install)(arguments["identifier"])
    except UnsupportedSkillIdentifier:
        return _failure("Use a supported source and publisher identifier returned by skills_search. Do not guess prefixes.")
    except SkillLookupUnavailable:
        return _failure("The selected source could not supply this skill. Nothing was installed; scanning was not reached.")
    except SkillIdentityMismatch:
        return _failure("The download did not match the requested source and publisher. Nothing was installed.")
    except _ScanRefused as refused:
        return _scan_refusal(refused)
    except _IncompleteDownload:
        return _failure("Skill download is incomplete. Nothing was installed. Try again later.")
    except _AlreadyInstalled as existing:
        return _failure(str(existing))
    except Exception:
        return _failure("Hermes skill download, scan, or installation failed.")
    if not installed:
        return _failure("Hermes did not confirm installation of a usable skill.")
    result = {"success": True, "name": str(installed.get("name", ""))[:64],
              "identifier": str(installed.get("identifier", ""))[:256],
              "source": str(installed.get("source", ""))[:32],
              "trust_level": str(installed.get("trust_level", ""))[:32],
              "scan_verdict": str(installed.get("scan_verdict", ""))[:32]}
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def _bounded_result(result):
    encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) <= MAX_RESULT_BYTES:
        return encoded
    content = result["content"]
    suffix = ("\n[skill content omitted to fit the 12 KiB result bound; read the rest with this "
              "skill_view and a larger offset, or open the file at the result's path]")
    keep = max(0, MAX_RESULT_BYTES - len(encoded.encode("utf-8")) + len(content.encode("utf-8"))
               - len(suffix.encode("utf-8")) - 256)
    result["content"] = content.encode("utf-8")[:keep].decode("utf-8", "ignore") + suffix
    encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    while len(encoded.encode("utf-8")) > MAX_RESULT_BYTES and keep:
        keep = max(0, keep - 256)
        result["content"] = content.encode("utf-8")[:keep].decode("utf-8", "ignore") + suffix
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    return encoded


def bounded_skill_view(arguments):
    """Read one local skill or linked file as inert UTF-8 text."""
    if (type(arguments) is not dict or set(arguments) - {"name", "file_path", "offset"}
            or not isinstance(arguments.get("name"), str)
            or NAME.fullmatch(arguments["name"]) is None):
        return _failure("Use a listed local skill name and an optional relative file_path.")
    matches = []
    for root, fallback, skill_file, image in _offered_files():
        try:
            content = skill_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        name, description = _metadata(content, fallback)
        if arguments["name"] in {name, fallback}:
            matches.append((name, description, skill_file, content, root, image))
    # A member's own skill of the same name wins over an image skill.
    matches = [match for match in matches if not match[5]] or matches
    if len(matches) != 1:
        return _failure("Local skill was not found or its name is ambiguous.")
    name, description, skill_file, content, root, image = matches[0]
    if not _instructions(content) and arguments.get("file_path") is None:
        return _failure("That skill has no instructions; remove its directory and install it again.")
    relative = arguments.get("file_path")
    target = skill_file
    offset = arguments.get("offset", 0)
    if type(offset) is not int or offset < 0 or offset > MAX_SOURCE_BYTES:
        return _failure("offset counts bytes from the start of the file, within the 64 KiB source bound.")
    if relative is not None:
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
            return _failure("file_path must be a nonempty relative path inside the skill.")
        try:
            target = (skill_file.parent / relative).resolve(strict=True)
            if not target.is_relative_to(skill_file.parent.resolve()) or not target.is_file():
                raise ValueError
            if target.stat().st_size > MAX_SOURCE_BYTES:
                return _failure("Skill file exceeds the 64 KiB source bound.")
            content = target.read_text(encoding="utf-8")
        except (OSError, UnicodeError, RuntimeError, ValueError):
            return _failure("Skill file is unavailable or outside the skill directory.")
    size = len(content.encode("utf-8"))
    if offset:
        if offset >= size:
            return _failure("offset is past the end of this file.")
        content = content.encode("utf-8")[offset:].decode("utf-8", "ignore")
    linked = []
    if relative is None:
        for candidate in sorted(skill_file.parent.rglob("*")):
            try:
                resolved = candidate.resolve(strict=True)
                if (candidate.is_file() and resolved.is_relative_to(skill_file.parent.resolve())
                        and resolved != skill_file and resolved.is_relative_to(root)):
                    linked.append(str(candidate.relative_to(skill_file.parent)))
            except (OSError, RuntimeError, ValueError):
                continue
            if len(linked) == MAX_LINKED_FILES:
                break
    # The absolute path of the file this read returned. Without it a bot looked
    # for the skill under Hermes's own default home, decided it was not
    # installed, and wrote its own replacement for the script it could not read
    # (the product owner's stocks skill, 2026-09-22). A skill's files are
    # ordinary workspace content the guest's terminal already reaches.
    return _bounded_result({"success": True, "name": name, "description": description,
                            "path": str(target.relative_to(root)), "directory": str(skill_file.parent),
                            "file": str(target), "content": content, "offset": offset,
                            "bytes": size, "linked_files": linked,
                            **({"read_only": True, "note": IMAGE_SKILL_NOTE} if image else {})})


def install_skills_tools():
    """Replace Hermes's broad skill handlers with the bounded local adapters."""
    from tools import skills_tool  # Register the native names before replacing them.
    from tools.registry import registry

    declarations = {item["function"]["name"]: item["function"]
                    for item in LOCAL_TOOL_DECLARATIONS}
    registry.register(name="skills_list", toolset="skills",
                      schema=copy.deepcopy(declarations["skills_list"]),
                      handler=lambda args, **_kw: bounded_skills_list(args),
                      check_fn=skills_tool.check_skills_requirements)
    registry.register(name="skill_view", toolset="skills",
                      schema=copy.deepcopy(declarations["skill_view"]),
                      handler=lambda args, **_kw: bounded_skill_view(args),
                      check_fn=skills_tool.check_skills_requirements)
    registry.register(name="skills_search", toolset="skills",
                      schema=copy.deepcopy(declarations["skills_search"]),
                      handler=lambda args, **_kw: bounded_skills_search(args),
                      check_fn=skills_tool.check_skills_requirements)
    registry.register(name="skill_install", toolset="skills",
                      schema=copy.deepcopy(declarations["skill_install"]),
                      handler=lambda args, **_kw: bounded_skill_install(args),
                      check_fn=skills_tool.check_skills_requirements)
    registry.register(name="skill_remove", toolset="skills",
                      schema=copy.deepcopy(declarations["skill_remove"]),
                      handler=lambda args, **_kw: bounded_skill_remove(args),
                      check_fn=skills_tool.check_skills_requirements)
    # The pinned wheel's skills toolset also carries skill_manage, which edits
    # skill files in place; the bounded profile exposes no skill editing, and
    # the worker refuses any tool surface beyond the pinned local names.
    from tools import skill_manager_tool  # noqa: F401  Registers skill_manage first.
    registry.deregister("skill_manage")
