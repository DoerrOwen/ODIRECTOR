#!/usr/bin/env python3
"""
director.py — Universal Film Production Pipeline
Usage:
  python3 director.py <ProjectName>                    Process ungenerated shots
  python3 director.py <ProjectName> new                Create a new shot note interactively
  python3 director.py <ProjectName> new --from-text    Claude-assisted single shot from description
  python3 director.py <ProjectName> new --sequence     Claude-assisted multi-shot sequence
  python3 director.py <ProjectName> animate            Image-to-video workflow for approved shots

<ProjectName> must match a subdirectory of your vault root containing a bible.md.
Vault root is read from the ODIRECTOR_VAULT environment variable (default: ~/Documents/ODSIDIAN).
Set ODIRECTOR_VAULT in your shell or in a .env file inside the project directory.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sys
import subprocess
import platform
import tempfile
import urllib.request
from pathlib import Path

# ── Dependencies ───────────────────────────────────────────────────────────────
try:
    import fal_client
except ImportError:
    print("ERROR: fal-client not installed. Run: python3 -m pip install fal-client")
    sys.exit(1)

try:
    import anthropic
except ImportError:
    print("ERROR: anthropic not installed. Run: python3 -m pip install anthropic")
    sys.exit(1)

try:
    import yaml
except ImportError:
    print("ERROR: PyYAML not installed. Run: python3 -m pip install pyyaml")
    sys.exit(1)

try:
    from dotenv import load_dotenv
except ImportError:
    print("ERROR: python-dotenv not installed. Run: python3 -m pip install python-dotenv")
    sys.exit(1)


# ── Colours (needed before _configure) ────────────────────────────────────────
RESET   = "\033[0m"
BOLD    = "\033[1m"
DIM     = "\033[2m"
CYAN    = "\033[36m"
YELLOW  = "\033[33m"
GREEN   = "\033[32m"
RED     = "\033[31m"
MAGENTA = "\033[35m"
BLUE    = "\033[34m"

def c(colour: str, text: str) -> str:
    return f"{colour}{text}{RESET}"

def hr(char: str = "─", width: int = 72) -> str:
    return c(DIM, char * width)


# ── Bible parser ───────────────────────────────────────────────────────────────
_BIBLE_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _bible_section(text: str, heading: str) -> str:
    """Extract the body of a ## Heading section from markdown text."""
    pattern = re.compile(
        r"^##\s+" + re.escape(heading) + r"\s*\n(.*?)(?=^##\s|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    m = pattern.search(text)
    return m.group(1).strip() if m else ""


def load_bible(project_dir: Path) -> dict:
    """Parse the project bible (*_bible.md or bible.md) and return a config dict.

    Search order:
      1. Story Documents/*_bible.md
      2. <project_dir>/*_bible.md  (legacy root location)
      3. Story Documents/bible.md
      4. <project_dir>/bible.md
    """
    story_docs = project_dir / "Story Documents"
    candidates = sorted(story_docs.glob("*_bible.md")) + sorted(project_dir.glob("*_bible.md"))
    if candidates:
        bible_path = candidates[0]
    elif (story_docs / "bible.md").exists():
        bible_path = story_docs / "bible.md"
    else:
        bible_path = project_dir / "bible.md"

    if not bible_path.exists():
        print(f"ERROR: No bible file found in {project_dir}. "
              f"Expected Story Documents/*_bible.md or *_bible.md.")
        sys.exit(1)

    raw = bible_path.read_text(encoding="utf-8")
    m   = _BIBLE_FM_RE.match(raw)
    if not m:
        print(f"ERROR: {bible_path} has no YAML frontmatter (--- block).")
        sys.exit(1)

    try:
        cfg = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        print(f"ERROR: {bible_path.name} YAML error: {e}")
        sys.exit(1)

    body = raw[m.end():]
    cfg["_gen"]  = _bible_section(body, "Generation Prompt")
    cfg["_rev"]  = _bible_section(body, "Revision Prompt")
    cfg["_char"] = _bible_section(body, "Character Prompt")

    for key, label in [
        ("_gen",  "Generation Prompt"),
        ("_rev",  "Revision Prompt"),
        ("_char", "Character Prompt"),
    ]:
        if not cfg.get(key):
            print(f"ERROR: bible.md is missing '## {label}' section.")
            sys.exit(1)

    # optional animation sections — absence is fine, defaults used instead
    cfg["_anim"]     = _bible_section(body, "Animation Prompt")
    cfg["_anim_rev"] = _bible_section(body, "Animation Revision Prompt")

    return cfg


# ── Module-level globals (set by _configure before any other code runs) ────────
PROJECT_NAME:         str  = ""
VAULT_ROOT:           Path = Path()
SHOTS_DIR:            Path = Path()
APPROVED_STILLS_DIR:  Path = Path()
REJECTED_STILLS_DIR:  Path = Path()
ANIMATED_CLIPS_DIR:   Path = Path()
REJECTED_CLIPS_DIR:   Path = Path()
FINAL_FRAMES_DIR:     Path = Path()
REFERENCE_IMAGES_DIR: Path = Path()
CHARACTERS_DIR:       Path = Path()
PROPS_DIR:            Path = Path()
VOICEOVERS_DIR:        Path = Path()
APPROVED_DIALOGUE_DIR: Path = Path()
REJECTED_DIALOGUE_DIR: Path = Path()
PROJECT_MD:            Path = Path()

FAL_MODEL_T2I:  str = "fal-ai/flux-2-pro"
FAL_MODEL_I2I:  str = "fal-ai/flux-2-pro/edit"
FAL_MODEL_CHAR: str = "openai/gpt-image-2"

CLAUDE_MODEL:       str  = "claude-sonnet-4-6"
CLAUDE_SYSTEM_GEN:  str  = ""
CLAUDE_SYSTEM_REV:  str  = ""
CLAUDE_SYSTEM_CHAR: str  = ""

DEFAULT_STYLE:    str  = ""
DEFAULT_PALETTE:  list = []
DEFAULT_DISTANCE: str  = "wide"
DEFAULT_LENS:     str  = ""

IMAGE_EXTS      = {".jpg", ".jpeg", ".png", ".webp"}
REF_SEARCH_DIRS: list = []
SHOT_REF_RE     = re.compile(r"##\s+Shot References\s*\n(.*?)(?=\n##|\Z)", re.DOTALL)

FAL_MODEL_I2V:           str   = ""   # legacy: set to final model for backward compat
FAL_MODEL_I2V_FINAL:     str   = ""
DEFAULT_ANIM_DURATION:   int   = 5
DEFAULT_ANIM_PROMPT:     str   = ""
DEFAULT_ANIM_AUDIO:      bool  = False
DEFAULT_ANIM_NEG_PROMPT: str   = ""
DEFAULT_ANIM_CFG_SCALE:  float = 0.5
CLAUDE_SYSTEM_ANIM:      str   = ""
CLAUDE_SYSTEM_ANIM_REV:  str   = ""


def _configure(project_name: str) -> None:
    """Populate all module-level globals from the project's bible.md."""
    global PROJECT_NAME, VAULT_ROOT, SHOTS_DIR, APPROVED_STILLS_DIR, REJECTED_STILLS_DIR
    global ANIMATED_CLIPS_DIR, REJECTED_CLIPS_DIR, FINAL_FRAMES_DIR, REFERENCE_IMAGES_DIR, CHARACTERS_DIR, PROPS_DIR, VOICEOVERS_DIR, APPROVED_DIALOGUE_DIR, REJECTED_DIALOGUE_DIR, PROJECT_MD
    global FAL_MODEL_T2I, FAL_MODEL_I2I, FAL_MODEL_CHAR
    global FAL_MODEL_I2V, FAL_MODEL_I2V_FINAL
    global DEFAULT_ANIM_DURATION, DEFAULT_ANIM_PROMPT, DEFAULT_ANIM_AUDIO
    global DEFAULT_ANIM_NEG_PROMPT, DEFAULT_ANIM_CFG_SCALE
    global CLAUDE_MODEL, CLAUDE_SYSTEM_GEN, CLAUDE_SYSTEM_REV, CLAUDE_SYSTEM_CHAR
    global CLAUDE_SYSTEM_ANIM, CLAUDE_SYSTEM_ANIM_REV
    global DEFAULT_STYLE, DEFAULT_PALETTE, DEFAULT_DISTANCE, DEFAULT_LENS
    global REF_SEARCH_DIRS

    PROJECT_NAME         = project_name
    _vault_base          = Path(os.environ.get("ODIRECTOR_VAULT", "~/Documents/ODSIDIAN")).expanduser()
    VAULT_ROOT           = _vault_base / project_name
    SHOTS_DIR            = VAULT_ROOT / "Shot Prompts"
    APPROVED_STILLS_DIR  = VAULT_ROOT / "Approved Stills"
    REJECTED_STILLS_DIR  = VAULT_ROOT / "Rejected Stills"
    ANIMATED_CLIPS_DIR   = VAULT_ROOT / "Animated Clips"
    REJECTED_CLIPS_DIR   = VAULT_ROOT / "Rejected Clips"
    FINAL_FRAMES_DIR     = VAULT_ROOT / "Final Frames"
    REFERENCE_IMAGES_DIR = VAULT_ROOT / "Reference Images"
    CHARACTERS_DIR       = VAULT_ROOT / "Characters"
    PROPS_DIR            = VAULT_ROOT / "Props"
    VOICEOVERS_DIR         = VAULT_ROOT / "Voiceovers"
    APPROVED_DIALOGUE_DIR  = VAULT_ROOT / "Voiceovers" / "Approved"
    REJECTED_DIALOGUE_DIR  = VAULT_ROOT / "Voiceovers" / "Rejected"
    PROJECT_MD             = VAULT_ROOT / "Story Documents" / f"{project_name}.md"

    if not VAULT_ROOT.is_dir():
        print(c(RED, f"ERROR: Project directory not found: {VAULT_ROOT}"))
        sys.exit(1)

    cfg = load_bible(VAULT_ROOT)

    FAL_MODEL_T2I  = cfg.get("fal_model_t2i",  "fal-ai/flux-2-pro")
    FAL_MODEL_I2I  = cfg.get("fal_model_i2i",  "fal-ai/flux-2-pro/edit")
    FAL_MODEL_CHAR = cfg.get("fal_model_char", "openai/gpt-image-2")
    CLAUDE_MODEL   = cfg.get("claude_model",   "claude-sonnet-4-6")
    CLAUDE_SYSTEM_GEN  = cfg["_gen"]
    CLAUDE_SYSTEM_REV  = cfg["_rev"]
    CLAUDE_SYSTEM_CHAR = cfg["_char"]
    DEFAULT_STYLE      = cfg.get("default_style",            "")
    DEFAULT_PALETTE    = list(cfg.get("default_color_palette", []))
    DEFAULT_DISTANCE   = cfg.get("default_camera_distance",  "wide")
    DEFAULT_LENS       = cfg.get("default_camera_lens",      "")

    REF_SEARCH_DIRS = [
        REFERENCE_IMAGES_DIR,
        APPROVED_STILLS_DIR,
        REJECTED_STILLS_DIR,
        CHARACTERS_DIR,
        PROPS_DIR,
    ]

    # I2V model — with backward-compat fallback to fal_model_i2v
    _legacy_i2v         = cfg.get("fal_model_i2v", "")
    FAL_MODEL_I2V_FINAL = cfg.get("fal_model_i2v_final", _legacy_i2v)
    FAL_MODEL_I2V       = FAL_MODEL_I2V_FINAL  # keep legacy global pointing at final

    DEFAULT_ANIM_PROMPT     = cfg.get("default_animation_prompt", "")
    DEFAULT_ANIM_AUDIO      = bool(cfg.get("default_animation_audio", False))
    DEFAULT_ANIM_NEG_PROMPT = cfg.get("default_animation_negative_prompt", "")
    DEFAULT_ANIM_CFG_SCALE  = float(cfg.get("default_animation_cfg_scale", 0.5))

    # Duration default — model-specific validation happens at generation time
    DEFAULT_ANIM_DURATION   = int(cfg.get("default_animation_duration", 5))
    CLAUDE_SYSTEM_ANIM      = cfg.get("_anim",     "")
    CLAUDE_SYSTEM_ANIM_REV  = cfg.get("_anim_rev", "")


# ── Directory setup ────────────────────────────────────────────────────────────
def ensure_dirs() -> None:
    for d in (SHOTS_DIR, APPROVED_STILLS_DIR, REJECTED_STILLS_DIR,
              ANIMATED_CLIPS_DIR, REJECTED_CLIPS_DIR, FINAL_FRAMES_DIR, REFERENCE_IMAGES_DIR, CHARACTERS_DIR, PROPS_DIR,
              VOICEOVERS_DIR, APPROVED_DIALOGUE_DIR, REJECTED_DIALOGUE_DIR,
              PROJECT_MD.parent):
        d.mkdir(parents=True, exist_ok=True)

    # Migrate old SHOTS/<ProjectName>.md → Story Documents/<ProjectName>.md
    old_md = VAULT_ROOT / "SHOTS" / f"{PROJECT_NAME}.md"
    if old_md.exists() and not PROJECT_MD.exists():
        shutil.move(str(old_md), PROJECT_MD)
        print(c(DIM, f"  Migrated project index: SHOTS/ → Story Documents/"))


# ── Shot frontmatter schema ────────────────────────────────────────────────────
def default_shot_fm(shot_number: int = 0) -> dict:
    return {
        "shot_number":         shot_number,
        "scene":               "",
        "location":            "",
        "time_of_day":         "",
        "description":         "",
        "characters":          [],
        "status":              "ungenerated",
        "approved":            False,
        "canonical_reference": False,
        "generation_log":      [],
        "total_cost":          0.0,   # legacy field — not updated for new shots
        "still_spend":         0.0,
        "animation_spend":     0.0,
        "total_spend":         0.0,
        "prompt":              {},
        "approved_prompt":     "",
        "approved_still":      "",
        "reference_image":     "",
        # animation fields
        "animation_prompt":    "",
        "animated_clip":       "",
        "animation_status":    "not_started",
        "animation_log":       [],
        # coverage fields — empty on non-coverage shots
        "coverage_parent":     "",
        "coverage_role":       "",
        "coverage_group":      "",
        "continuity_anchor":   "",
        # dialogue / lip sync fields
        "dialogue_line":       "",
        "dialogue_character":  "",
        "dialogue_delivery":   "",
        "dialogue_audio":      "",
        "lipsync_clip":        "",
    }


# ── Frontmatter helpers ────────────────────────────────────────────────────────
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def parse_note(path: Path) -> tuple[dict, str]:
    raw = path.read_text(encoding="utf-8")
    m   = FRONTMATTER_RE.match(raw)
    if not m:
        return default_shot_fm(), raw

    content = m.group(1).strip()
    body    = raw[m.end():]

    if content.startswith("{"):
        try:
            fm = json.loads(content)
        except json.JSONDecodeError as e:
            print(c(YELLOW, f"  JSON parse error in {path.name}: {e}"))
            fm = default_shot_fm()
        recalculate_spend(fm)
    else:
        try:
            raw_yaml = yaml.safe_load(content) or {}
            fm = _migrate_yaml(raw_yaml)
        except yaml.YAMLError as e:
            print(c(YELLOW, f"  YAML parse error in {path.name}: {e}"))
            fm = default_shot_fm()

    return fm, body


def _migrate_yaml(y: dict) -> dict:
    fm = default_shot_fm()
    raw_num = str(y.get("shot_number", "0")).lstrip("0") or "0"
    fm["shot_number"]         = int(raw_num)
    fm["scene"]               = y.get("scene", "")
    fm["location"]            = y.get("location", "")
    fm["time_of_day"]         = y.get("time_of_day", "")
    fm["description"]         = y.get("description", "")
    fm["characters"]          = y.get("characters") or []
    fm["status"]              = y.get("status", "ungenerated")
    fm["approved"]            = bool(y.get("approved", False))
    fm["canonical_reference"] = bool(
        y.get("use_as_reference", False) or y.get("canonical_reference", False)
    )
    still = str(y.get("generated_path") or y.get("approved_still") or "")
    fm["approved_still"] = still
    raw_log = y.get("generation_log") or []
    if isinstance(raw_log, list):
        for entry in raw_log:
            if isinstance(entry, dict):
                e: dict = {
                    "attempt":         int(entry.get("attempt", 0)),
                    "result":          str(entry.get("result", "")),
                    "still_path":      str(entry.get("still_path", "")),
                    "rejection_notes": str(entry.get("rejection_notes", "")),
                }
                # preserve legacy cost field if present
                if "cost" in entry:
                    e["cost"] = float(entry["cost"])
                # preserve billed_cost if present
                if "billed_cost" in entry and entry["billed_cost"] is not None:
                    e["billed_cost"] = float(entry["billed_cost"])
                fm["generation_log"].append(e)
    _recalc_total_cost(fm)
    # animation fields — read if present, else keep defaults from default_shot_fm
    fm["animation_prompt"]  = str(y.get("animation_prompt",  ""))
    fm["animated_clip"]     = str(y.get("animated_clip",     ""))
    fm["animation_status"]  = str(y.get("animation_status",  "not_started"))
    raw_alog = y.get("animation_log") or []
    fm["animation_log"] = list(raw_alog) if isinstance(raw_alog, list) else []
    # dialogue / lip sync fields
    fm["dialogue_line"]      = str(y.get("dialogue_line",      ""))
    fm["dialogue_character"] = str(y.get("dialogue_character", ""))
    fm["dialogue_delivery"]  = str(y.get("dialogue_delivery",  ""))
    fm["dialogue_audio"]     = str(y.get("dialogue_audio",     ""))
    fm["lipsync_clip"]       = str(y.get("lipsync_clip",       ""))
    # spend fields — carry through if already present
    fm["still_spend"]     = float(y.get("still_spend",     0.0))
    fm["animation_spend"] = float(y.get("animation_spend", 0.0))
    fm["total_spend"]     = float(y.get("total_spend",     0.0))
    # if billed_cost entries exist, recalculate to ensure consistency
    recalculate_spend(fm)
    return fm


def _recalc_total_cost(fm: dict) -> None:
    fm["total_cost"] = round(
        sum(float(e.get("cost", 0)) for e in (fm.get("generation_log") or [])), 4
    )


def _entry_cost(e: dict) -> float:
    """Best available cost for a log entry: billed_cost if present, else legacy cost."""
    if e.get("billed_cost") is not None:
        return float(e["billed_cost"])
    if e.get("cost") is not None:
        return float(e["cost"])
    return 0.0


def recalculate_spend(fm: dict) -> None:
    """Sum cost values from logs into still_spend, animation_spend, total_spend."""
    still = sum(_entry_cost(e) for e in (fm.get("generation_log") or []))
    anim  = sum(_entry_cost(e) for e in (fm.get("animation_log")  or []))
    fm["still_spend"]     = round(still, 4)
    fm["animation_spend"] = round(anim,  4)
    fm["total_spend"]     = round(still + anim, 4)


def write_note(path: Path, fm: dict, body: str) -> None:
    fm_json = json.dumps(fm, indent=2, ensure_ascii=False)
    path.write_text(f"---\n{fm_json}\n---\n{body}", encoding="utf-8")


# ── Obsidian link helpers ──────────────────────────────────────────────────────
def ensure_obs_links(body: str, *links: str) -> tuple[str, bool]:
    lines = body.split("\n")
    link_line_idx: int | None = None
    for i, line in enumerate(lines):
        if "[[" in line:
            link_line_idx = i
            break

    to_add = [lk for lk in links if f"[[{lk}]]" not in body]
    if not to_add:
        return body, False

    addition = " | ".join(f"[[{lk}]]" for lk in to_add)
    if link_line_idx is not None:
        lines[link_line_idx] += " | " + addition
    else:
        for i, line in enumerate(lines):
            if line.strip():
                lines.insert(i, addition + "\n")
                break
        else:
            lines.append(addition)

    return "\n".join(lines), True


# ── Character notes ────────────────────────────────────────────────────────────
_CHAR_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _parse_char_note(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    m   = _CHAR_FM_RE.match(raw)
    if not m:
        return {}
    try:
        return yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        return {}


def _write_char_note(path: Path, fm: dict, body: str) -> None:
    fm_text = yaml.dump(fm, default_flow_style=False, allow_unicode=True).strip()
    path.write_text(f"---\n{fm_text}\n---\n{body}", encoding="utf-8")


def load_character(name: str) -> dict | None:
    name = name.strip()
    for p in CHARACTERS_DIR.glob("*.md"):
        if p.stem.lower() == name.lower():
            return _parse_char_note(p)
    print(c(YELLOW, f"  Character note not found: {name}"))
    return None


def get_character_elevenlabs_voice_id(name: str) -> str | None:
    """Return the elevenlabs_voice_id string from a character note, or None if unset."""
    name = name.strip()
    for p in CHARACTERS_DIR.glob("*.md"):
        if p.stem.lower() == name.lower():
            fm  = _parse_char_note(p)
            vid = str(fm.get("elevenlabs_voice_id", "") or "").strip()
            return vid if vid else None
    return None


def get_character_kling_voice_id(name: str) -> str | None:
    """Return the kling_voice_id string from a character note, or None if unset."""
    name = name.strip()
    for p in CHARACTERS_DIR.glob("*.md"):
        if p.stem.lower() == name.lower():
            fm  = _parse_char_note(p)
            vid = str(fm.get("kling_voice_id", "") or "").strip()
            return vid if vid else None
    return None


def get_character_reference_image(name: str) -> Path | None:
    name = name.strip()
    for p in CHARACTERS_DIR.glob("*.md"):
        if p.stem.lower() == name.lower():
            fm   = _parse_char_note(p)
            refs = fm.get("reference_images") or []
            if isinstance(refs, str):
                refs = [refs]
            for r in refs:
                rp = Path(str(r)).expanduser()
                if rp.exists():
                    return rp
    return None


def save_character_reference(name: str, still_path: Path) -> None:
    name = name.strip()
    for p in CHARACTERS_DIR.glob("*.md"):
        if p.stem.lower() == name.lower():
            raw = p.read_text(encoding="utf-8")
            m   = _CHAR_FM_RE.match(raw)
            if not m:
                return
            try:
                fm = yaml.safe_load(m.group(1)) or {}
            except yaml.YAMLError:
                return
            body = raw[m.end():]
            refs = fm.get("reference_images") or []
            if isinstance(refs, str):
                refs = [refs]
            refs = [str(r) for r in refs]
            s = str(still_path)
            if s not in refs:
                refs.append(s)
            fm["reference_images"] = refs
            _write_char_note(p, fm, body)
            print(c(GREEN, f"  Reference saved → {name}: {still_path.name}"))
            return
    print(c(YELLOW, f"  Character not found: {name}"))


# ── Prop notes ─────────────────────────────────────────────────────────────────

def load_prop(name: str) -> dict | None:
    name = name.strip()
    for p in PROPS_DIR.glob("*.md"):
        if p.stem.lower() == name.lower():
            return _parse_char_note(p)
    print(c(YELLOW, f"  Prop note not found: {name}"))
    return None


# ── Shot discovery ─────────────────────────────────────────────────────────────
def find_ungenerated_shots() -> list[Path]:
    shots = []
    for p in SHOTS_DIR.glob("*.md"):
        if p.name.startswith("_"):
            continue
        fm, _ = parse_note(p)
        if str(fm.get("status", "")).lower() == "ungenerated":
            shots.append(p)
    shots.sort(key=lambda p: float(str(parse_note(p)[0].get("shot_number", 0)) or 0))
    return shots


def find_canonical_prompts() -> list[tuple[int, str]]:
    results: list[tuple[int, str]] = []
    for p in SHOTS_DIR.glob("*.md"):
        fm, _ = parse_note(p)
        if fm.get("approved") and fm.get("canonical_reference"):
            prompt_text = (fm.get("approved_prompt") or "").strip()
            if prompt_text:
                results.append((int(str(fm.get("shot_number", 0)) or 0), prompt_text))
    return sorted(results)


def find_canonical_still() -> Path | None:
    candidates: list[tuple[int, Path]] = []
    for p in SHOTS_DIR.glob("*.md"):
        fm, _ = parse_note(p)
        if fm.get("approved") and fm.get("canonical_reference"):
            still = fm.get("approved_still", "")
            if still:
                sp = Path(still).expanduser()
                if sp.exists():
                    candidates.append((int(str(fm.get("shot_number", 0)) or 0), sp))
    if not candidates:
        return None
    return sorted(candidates)[-1][1]


def _format_shot_num(n) -> str:
    """Format a shot number for filenames and display. 8 → '008', 8.1 → '008.1'."""
    try:
        f = float(n)
    except (TypeError, ValueError):
        return "000"
    i = int(f)
    d = round((f - i) * 10)
    return f"{i:03d}.{d}" if d else f"{i:03d}"


def _next_coverage_shot_number(parent_num) -> float:
    """Return the next available decimal slot under parent_num. 8 → 8.1, or 8.2 if 8.1 exists."""
    parent_int = int(float(parent_num))
    existing: set[float] = set()
    for p in SHOTS_DIR.glob("*.md"):
        try:
            n = float(parse_note(p)[0].get("shot_number", 0))
            if int(n) == parent_int and n != float(parent_int):
                existing.add(round(n, 1))
        except (TypeError, ValueError):
            pass
    d = 1
    while True:
        candidate = round(parent_int + d * 0.1, 1)
        if candidate not in existing:
            return candidate
        d += 1


def make_shot_filename(fm: dict) -> str:
    num  = _format_shot_num(fm.get("shot_number", 0))
    slug = re.sub(r"[^a-z0-9]+", "_", str(fm.get("scene", "unknown")).lower()).strip("_")[:30]
    return f"shot_{num}_{slug}.png"


# ── Project index table ────────────────────────────────────────────────────────
def update_project_table() -> None:
    """Rebuild the ## Shots section in <ProjectName>.md as a static markdown table."""
    if not PROJECT_MD.exists():
        return

    rows: list[tuple[float, dict, str]] = []
    for p in SHOTS_DIR.glob("*.md"):
        if p.name.startswith("_"):
            continue
        fm, _ = parse_note(p)
        try:
            n = float(fm.get("shot_number", 0) or 0)
        except (TypeError, ValueError):
            n = 0.0
        rows.append((n, fm, p.stem))
    rows.sort(key=lambda x: x[0])

    total_project_spend = 0.0
    lines = [
        "| # | Scene | Status | Approved | Canon | Stills | Clips | Animated | Clip | Spend |",
        "|---|-------|--------|----------|-------|--------|-------|----------|------|-------|",
    ]
    for num, fm, stem in rows:
        still_attempts = len(fm.get("generation_log") or [])
        clip_attempts  = len(fm.get("animation_log")  or [])
        approved   = "✓" if fm.get("approved") else "—"
        canon      = "★" if fm.get("canonical_reference") else "—"
        scene      = fm.get("scene", "")
        status     = fm.get("status", "")
        animated   = "✓" if fm.get("animation_status") == "animated" else "—"
        clip_val   = str(fm.get("animated_clip", "")).strip()
        clip_cell  = f"[[{Path(clip_val).name}]]" if clip_val else "—"
        shot_spend = float(fm.get("total_spend", 0.0))
        total_project_spend += shot_spend
        spend_cell = f"${shot_spend:.2f}" if shot_spend else "—"
        num_label = _format_shot_num(num).lstrip("0") or "0"
        lines.append(
            f"| [[{PROJECT_NAME}/Shot Prompts/{stem}\\|{num_label}]] "
            f"| {scene} | {status} | {approved} | {canon} | {still_attempts} | {clip_attempts} | {animated} | {clip_cell} | {spend_cell} |"
        )

    table       = "\n".join(lines)
    new_section = f"## Shots\n\n**Total Spent:** ${total_project_spend:.2f}\n\n{table}\n"

    raw      = PROJECT_MD.read_text(encoding="utf-8")
    shots_re = re.compile(r"## Shots\b.*?(?=\n## |\Z)", re.DOTALL)
    if shots_re.search(raw):
        raw = shots_re.sub(new_section.rstrip("\n"), raw)
    else:
        raw = raw.rstrip("\n") + "\n\n" + new_section

    PROJECT_MD.write_text(raw, encoding="utf-8")


# ── Terminal helpers ───────────────────────────────────────────────────────────
def edit_in_editor(text: str) -> str:
    editor = os.environ.get("EDITOR", "")
    with tempfile.NamedTemporaryFile(suffix=".txt", mode="w",
                                     delete=False, encoding="utf-8") as f:
        f.write(text)
        fname = f.name

    if editor:
        subprocess.run([editor, fname])
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", "-a", "TextEdit", fname])
        print(c(DIM, f"  Opened in TextEdit: {fname}"))
        print(c(DIM, "  Save the file (⌘S), then press Enter here to continue…"))
        try:
            input()
        except (KeyboardInterrupt, EOFError):
            print()
    else:
        print(c(DIM, "  (No $EDITOR set — paste prompt below, blank line to finish)"))
        Path(fname).unlink(missing_ok=True)
        lines: list[str] = []
        while True:
            try:
                line = input()
            except EOFError:
                break
            if not line and lines:
                break
            lines.append(line)
        return "\n".join(lines).strip() or text

    result = Path(fname).read_text(encoding="utf-8").strip()
    Path(fname).unlink(missing_ok=True)
    return result


def _check_exit(val: str) -> None:
    if val.lower() in ("exit", "/exit"):
        print(c(DIM, "\n  Exiting."))
        sys.exit(0)


def prompt_user(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{c(CYAN, label)}{suffix}: ").strip()
    except (KeyboardInterrupt, EOFError):
        print()
        sys.exit(0)
    _check_exit(val)
    return val or default


def ask_yn(question: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    try:
        ans = input(f"{c(CYAN, question)} {hint} ").strip().lower()
    except (KeyboardInterrupt, EOFError):
        print()
        sys.exit(0)
    _check_exit(ans)
    return ans.startswith("y") if ans else default


def choose_mode() -> int:
    """Ask user to choose generation mode. Returns 1, 2, or 3."""
    print()
    print(c(BOLD, "  Generation mode:"))
    print(f"    {c(CYAN, '[1]')} Text to image      — FLUX.2 pro, prompt only")
    print(f"    {c(CYAN, '[2]')} Image to image      — FLUX.2 pro edit, prompt + reference images")
    print(f"    {c(CYAN, '[3]')} Character sheet     — GPT Image 2, photorealistic character reference")
    while True:
        try:
            ans = input(f"  {c(CYAN, 'Choose 1, 2, or 3')}: ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            sys.exit(0)
        if ans in ("1", "2", "3"):
            return int(ans)
        print(c(YELLOW, "  Please enter 1, 2, or 3."))


# ── fal.ai ─────────────────────────────────────────────────────────────────────
def upload_to_fal(local_path: Path) -> str:
    print(c(DIM, f"  Uploading {local_path.name}…"))
    url = fal_client.upload_file(str(local_path))
    print(c(DIM, f"  → {url[:70]}…"))
    return url


def _fal_submit(model: str, arguments: dict) -> tuple[dict, str | None]:
    """
    Submit a fal job, stream logs, and return (result, request_id).
    Uses submit+iter_events+get instead of subscribe so we keep the request_id
    for billing lookup.
    """
    handle     = fal_client.submit(model, arguments=arguments)
    request_id = getattr(handle, "request_id", None)
    for event in handle.iter_events(with_logs=True):
        if hasattr(event, "logs"):
            for log in event.logs:
                print(c(DIM, f"  [fal] {log['message']}"))
    return handle.get(), request_id


def _fetch_billed_cost(request_id: str | None, verbose: bool = False) -> float | None:
    """Query fal's billing API for the actual charge on a completed request."""
    if not request_id:
        return None
    fal_key = os.environ.get("FAL_KEY") or os.environ.get("FAL_API_KEY", "")
    if not fal_key:
        return None
    url = f"https://fal.run/billing/requests/{request_id}"
    req = urllib.request.Request(url, headers={"Authorization": f"Key {fal_key}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            if verbose:
                print(c(DIM, f"  [billing] {data}"))
            cost = (
                data.get("cost")
                or data.get("total_cost")
                or data.get("amount")
                or (data.get("billing") or {}).get("cost")
            )
            return float(cost) if cost else None
    except urllib.error.HTTPError as e:
        if verbose:
            print(c(DIM, f"  [billing] HTTP {e.code}: {e.read()[:200]}"))
        return None
    except Exception as e:
        if verbose:
            print(c(DIM, f"  [billing] error: {e}"))
        return None


def _cost_from_result_or_api(result: dict, request_id: str | None) -> float | None:
    """Extract billed cost: try result fields first, then fal billing API."""
    raw = (
        result.get("cost")
        or (result.get("usage")   or {}).get("cost")
        or (result.get("billing") or {}).get("cost")
        or (result.get("metrics") or {}).get("cost")
    )
    return float(raw) if raw else _fetch_billed_cost(request_id)


def generate_t2i(prompt: str) -> tuple[Path, float | None]:
    """Text-to-image via fal-ai/flux-2-pro. Returns (tmp_path, billed_cost_or_None)."""
    print(c(DIM, f"\n  Submitting to {FAL_MODEL_T2I}…"))
    result, request_id = _fal_submit(FAL_MODEL_T2I, {
        "prompt":                prompt,
        "image_size":            "landscape_16_9",
        "output_format":         "png",
        "enable_safety_checker": False,
    })
    return _extract_result(result, request_id)


def _build_i2i_args(prompt: str, image_urls: list[str]) -> dict:
    """Build endpoint-specific payload for image-to-image generation."""
    if "nano-banana-pro" in FAL_MODEL_I2I:
        return {
            "prompt":        prompt,
            "image_urls":    image_urls,
            "aspect_ratio":  "16:9",
            "resolution":    "2K",
            "output_format": "png",
            "num_images":    1,
        }
    if "gpt-image-2" in FAL_MODEL_I2I:
        return {
            "prompt":        prompt,
            "image_urls":    image_urls,
            "image_size":    "landscape_16_9",
            "quality":       "high",
            "output_format": "png",
            "num_images":    1,
        }
    # Default: FLUX 2 Pro Edit
    return {
        "prompt":                prompt,
        "image_urls":            image_urls,
        "image_size":            "landscape_16_9",
        "output_format":         "png",
        "enable_safety_checker": False,
    }


def generate_i2i(prompt: str, image_urls: list[str]) -> tuple[Path, float | None]:
    """Image-to-image generation. Returns (tmp_path, billed_cost_or_None)."""
    print(c(DIM, f"\n  Submitting to {FAL_MODEL_I2I} with {len(image_urls)} reference(s)…"))
    result, request_id = _fal_submit(FAL_MODEL_I2I, _build_i2i_args(prompt, image_urls))
    return _extract_result(result, request_id)


def _extract_result(result: dict, request_id: str | None = None) -> tuple[Path, float | None]:
    images = result.get("images", [])
    if not images:
        raise RuntimeError(f"No images in fal.ai response: {result}")
    tmp = Path(tempfile.mktemp(suffix=".png"))
    urllib.request.urlretrieve(images[0]["url"], tmp)
    return tmp, _cost_from_result_or_api(result, request_id)


def generate_char_sheet(prompt: str) -> tuple[Path, float | None]:
    """Character sheet via openai/gpt-image-2. Returns (tmp_path, billed_cost_or_None)."""
    print(c(DIM, f"\n  Submitting to {FAL_MODEL_CHAR}…"))
    result, request_id = _fal_submit(FAL_MODEL_CHAR, {
        "prompt":        prompt,
        "image_size":    "portrait_4_3",
        "quality":       "low",
        "num_images":    1,
        "output_format": "png",
    })
    images = result.get("images", [])
    if not images:
        raise RuntimeError(f"No images in GPT Image 2 response: {result}")
    tmp = Path(tempfile.mktemp(suffix=".png"))
    urllib.request.urlretrieve(images[0]["url"], tmp)
    return tmp, _cost_from_result_or_api(result, request_id)


def claude_generate_char_prompt(
    client: anthropic.Anthropic,
    char: dict,
) -> str:
    """Generate a natural-language character sheet prompt from a character note."""
    user_msg = (
        f"Character: {char.get('name', '?')}\n"
        f"Role: {char.get('role', '')}\n"
        f"Physical description: {char.get('physical_description', '')}\n"
        f"Costume: {char.get('costume', '')}\n"
        f"Defining traits: {char.get('defining_traits', '')}\n\n"
        "Write the character reference prompt."
    )
    msg = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=512,
        system=CLAUDE_SYSTEM_CHAR,
        messages=[{"role": "user", "content": user_msg}],
    )
    return msg.content[0].text.strip()


FAL_MODEL_TTS      = "fal-ai/elevenlabs/tts/turbo-v2.5"
FAL_MODEL_LIPSYNC  = "fal-ai/sync-lipsync/v2"


def generate_tts(
    text: str,
    voice: str,
    stability: float = 0.5,
    similarity_boost: float = 1.0,
    style: float = 0.0,
    speed: float = 1.0,
) -> Path:
    """
    Generate TTS audio via ElevenLabs API directly (supports private custom voice IDs).
    voice — ElevenLabs voice ID from your account.
    Returns path to downloaded .mp3.
    """
    import urllib.request, json as _json
    el_key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not el_key:
        raise RuntimeError("ELEVENLABS_API_KEY not set in environment / .env")

    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice}"
    payload = _json.dumps({
        "text":     text,
        "model_id": "eleven_turbo_v2_5",
        "voice_settings": {
            "stability":        stability,
            "similarity_boost": similarity_boost,
            "style":            style,
            "speed":            speed,
            "use_speaker_boost": True,
        },
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "xi-api-key":   el_key,
            "Content-Type": "application/json",
            "Accept":       "audio/mpeg",
        },
        method="POST",
    )
    print(c(DIM, "\n  Calling ElevenLabs TTS API…"))
    with urllib.request.urlopen(req) as resp:
        audio_bytes = resp.read()

    tmp = Path(tempfile.mktemp(suffix=".mp3"))
    tmp.write_bytes(audio_bytes)
    return tmp


def generate_lipsync(
    video_url: str,
    audio_url: str,
    model: str = "lipsync-2",
    sync_mode: str = "cut_off",
) -> Path:
    """
    Lip-sync a video to an audio track via sync-lipsync/v2.
    sync_mode: cut_off | loop | bounce | silence | remap
    Returns path to downloaded synced .mp4.
    """
    print(c(DIM, f"\n  Submitting to {FAL_MODEL_LIPSYNC}…"))
    args = {
        "video_url":  video_url,
        "audio_url":  audio_url,
        "model":      model,
        "sync_mode":  sync_mode,
    }
    result, _ = _fal_submit(FAL_MODEL_LIPSYNC, args)
    video = result.get("video") or {}
    if isinstance(video, list):
        video = video[0] if video else {}
    url = video.get("url", "")
    if not url:
        raise RuntimeError(f"No video URL in lipsync response: {result}")
    import urllib.request
    tmp = Path(tempfile.mktemp(suffix=".mp4"))
    urllib.request.urlretrieve(url, tmp)
    return tmp


# ── Dialogue workflow ──────────────────────────────────────────────────────────

def process_dialogue() -> None:
    """Generate ElevenLabs TTS audio — character and line entered manually."""
    chars_with_voice: list[tuple[str, str]] = []
    if CHARACTERS_DIR.exists():
        for cf in sorted(CHARACTERS_DIR.glob("*.md")):
            fm = _parse_char_note(cf)
            vid = str(fm.get("elevenlabs_voice_id", "") or "").strip()
            if vid:
                chars_with_voice.append((str(fm.get("name", "") or cf.stem), vid))

    while True:
        print()
        if chars_with_voice:
            print(c(BOLD, "  Characters with voice IDs:"))
            for name, vid in chars_with_voice:
                print(f"    {c(CYAN, name)}  {c(DIM, vid)}")
        else:
            print(c(YELLOW, "  No characters have elevenlabs_voice_id set yet."))
        print()

        char_name = prompt_user("  Character name (or voice ID directly)", "").strip()
        if not char_name:
            return

        voice = get_character_elevenlabs_voice_id(char_name)
        if voice:
            print(c(DIM, f"  Voice ID: {voice}"))
        else:
            voice = char_name
            print(c(DIM, f"  Using as voice name/ID: {voice}"))

        line = prompt_user("  Dialogue line", "").strip()
        if not line:
            return

        delivery = prompt_user("  Delivery note (for your reference only — leave blank to skip)", "").strip()

        char_slug = re.sub(r"[^a-z0-9]+", "_", char_name.lower()).strip("_")
        existing  = list(APPROVED_DIALOGUE_DIR.glob(f"{char_slug}_line*.mp3"))
        line_num  = len(existing) + 1
        base_name = f"{char_slug}_line{line_num}"

        # Default param values — updated on each retry so previous values are shown
        stability, similarity_boost, style_val, speed = 0.5, 1.0, 0.0, 1.0
        reject_count = 0

        while True:
            # Param entry — shown every iteration so user can adjust on retry
            print()
            print(c(BOLD, "  Voice settings (Enter = keep current value):"))
            print(c(DIM,  "  stability 0–1 | similarity 0–1 | style 0–1 | speed 0.7–1.2"))
            try:
                stability        = float(prompt_user("  Stability",        str(stability)))
                similarity_boost = float(prompt_user("  Similarity boost", str(similarity_boost)))
                style_val        = float(prompt_user("  Style",            str(style_val)))
                speed            = float(prompt_user("  Speed",            str(speed)))
            except ValueError:
                pass  # keep previous values

            print()
            print(c(BOLD, "  Generating audio…"))
            try:
                tmp_audio = generate_tts(line, voice, stability, similarity_boost, style_val, speed)
            except Exception as e:
                print(c(RED, f"  TTS failed: {e}"))
                break

            try:
                if platform.system() == "Darwin":
                    subprocess.Popen(["afplay", str(tmp_audio)])
                elif platform.system() == "Linux":
                    subprocess.Popen(["aplay", str(tmp_audio)])
            except Exception:
                print(c(DIM, "  (Could not auto-play — open manually to preview)"))
            print(c(BOLD, "  Audio generated. Listen and decide:"))
            print()

            action = prompt_user("  [k]eep / [r]etry with new settings / [s]kip", "k").lower()

            if action.startswith("s"):
                tmp_audio.unlink(missing_ok=True)
                break

            if action.startswith("r"):
                reject_count += 1
                REJECTED_DIALOGUE_DIR.mkdir(parents=True, exist_ok=True)
                reject_dest = REJECTED_DIALOGUE_DIR / f"{base_name}_reject{reject_count}.mp3"
                shutil.move(str(tmp_audio), str(reject_dest))
                print(c(DIM, f"  Rejected take saved: {reject_dest}"))
                continue  # loops back to param entry

            # Keep — save to Approved Dialogue
            APPROVED_DIALOGUE_DIR.mkdir(parents=True, exist_ok=True)
            dest = APPROVED_DIALOGUE_DIR / f"{base_name}.mp3"
            if dest.exists():
                ts = datetime.now().strftime("%H%M%S")
                dest = APPROVED_DIALOGUE_DIR / f"{base_name}_{ts}.mp3"
            shutil.move(str(tmp_audio), str(dest))
            print(c(GREEN, f"  ✓ Approved: {dest}"))
            if delivery:
                print(c(DIM, f"  Delivery note: {delivery}"))
            break

        again = prompt_user("\n  Generate another line? [y/n]", "n").lower()
        if not again.startswith("y"):
            return


def _find_lipsync_shots() -> list[Path]:
    """Shots with both animated_clip and dialogue_audio set, but no lipsync_clip yet."""
    results = []
    for p in SHOTS_DIR.glob("shot_*.md"):
        fm, _ = parse_note(p)
        if (fm.get("animated_clip", "").strip()
                and fm.get("dialogue_audio", "").strip()
                and not fm.get("lipsync_clip", "").strip()):
            results.append(p)
    return sorted(results, key=lambda p: float(str(parse_note(p)[0].get("shot_number", 0)) or 0))


# ── Dialogue workflow ──────────────────────────────────────────────────────────

def process_dialogue_shots() -> None:
    """Generate ElevenLabs TTS audio for shots that have a dialogue_line."""
    shots = _find_dialogue_shots()
    if not shots:
        print(c(YELLOW, "  No shots with pending dialogue lines."))
        return

    print()
    print(c(BOLD, f"  {len(shots)} shot(s) with dialogue ready:"))
    for i, p in enumerate(shots):
        fm, _ = parse_note(p)
        print(f"    {c(CYAN, str(i+1))}. Shot {fm.get('shot_number')} — "
              f"{fm.get('dialogue_character', '?')}: \"{fm.get('dialogue_line', '')}\"")
    print()
    choice = prompt_user("  Process which? (number, or [a]ll)", "a").strip().lower()

    if choice == "a":
        targets = shots
    else:
        try:
            targets = [shots[int(choice) - 1]]
        except (ValueError, IndexError):
            print(c(RED, "  Invalid choice."))
            return

    for path in targets:
        fm, body = parse_note(path)
        shot_num  = fm.get("shot_number", "?")
        char_name = fm.get("dialogue_character", "").strip()
        line      = fm.get("dialogue_line", "").strip()
        delivery  = fm.get("dialogue_delivery", "").strip()

        print()
        print(hr("─"))
        print(c(BOLD, f"  DIALOGUE — Shot {shot_num}"))
        print(f"  {c(BOLD, 'Character:')} {char_name or '(unset)'}")
        print(f"  {c(BOLD, 'Line:')}      {line}")
        if delivery:
            print(f"  {c(BOLD, 'Delivery:')} {delivery}")
        print()

        # Resolve voice — look up elevenlabs_voice_id from character note
        voice = get_character_elevenlabs_voice_id(char_name) if char_name else None
        if voice:
            print(c(DIM, f"  ElevenLabs voice ID: {voice}"))
        else:
            voice = prompt_user(
                "  No elevenlabs_voice_id set. Enter voice name or ID", "Rachel"
            ).strip()

        # Delivery parameters
        print()
        print(c(BOLD, "  Voice settings (press Enter to use defaults):"))
        print(c(DIM,  "  stability 0–1 (0=variable, 1=consistent) | similarity 0–1 | style 0–1 | speed 0.7–1.2"))
        try:
            stability        = float(prompt_user("  Stability",        "0.5"))
            similarity_boost = float(prompt_user("  Similarity boost", "0.75"))
            style_val        = float(prompt_user("  Style",            "0.0"))
            speed            = float(prompt_user("  Speed",            "1.0"))
        except ValueError:
            stability, similarity_boost, style_val, speed = 0.5, 1.0, 0.0, 1.0

        print()
        print(c(BOLD, "  Generating audio…"))
        try:
            tmp_audio = generate_tts(line, voice, stability, similarity_boost, style_val, speed)
        except Exception as e:
            print(c(RED, f"  TTS failed: {e}"))
            continue

        # Preview
        try:
            if platform.system() == "Darwin":
                subprocess.Popen(["afplay", str(tmp_audio)])
            elif platform.system() == "Linux":
                subprocess.Popen(["aplay", str(tmp_audio)])
        except Exception:
            print(c(DIM, "  (Could not auto-play — open manually to preview)"))
        print(c(BOLD, "  Audio generated. Listen and decide:"))
        print()

        action = prompt_user("  [k]eep / [r]etry / [s]kip", "k").lower()
        if action.startswith("s"):
            tmp_audio.unlink(missing_ok=True)
            continue
        if action.startswith("r"):
            tmp_audio.unlink(missing_ok=True)
            # Loop back — simple retry by re-queueing isn't worth complexity; just inform
            print(c(YELLOW, "  Re-run dialogue workflow to retry this shot."))
            continue

        # Save
        VOICEOVERS_DIR.mkdir(parents=True, exist_ok=True)
        dest = VOICEOVERS_DIR / f"{path.stem}.mp3"
        tmp_audio.rename(dest)
        print(c(GREEN, f"  ✓ Saved: {dest.name}"))

        # Update frontmatter
        fm_now, body_now = parse_note(path)
        fm_now["dialogue_audio"] = str(dest)
        write_note(path, fm_now, body_now)


# ── Lip sync workflow ──────────────────────────────────────────────────────────

def process_lipsync_shots() -> None:
    """Lip-sync animated clips to their dialogue audio via sync-lipsync/v2."""
    shots = _find_lipsync_shots()
    if not shots:
        print(c(YELLOW, "  No shots ready for lip sync (need animated_clip + dialogue_audio)."))
        return

    print()
    print(c(BOLD, f"  {len(shots)} shot(s) ready for lip sync:"))
    for i, p in enumerate(shots):
        fm, _ = parse_note(p)
        print(f"    {c(CYAN, str(i+1))}. Shot {fm.get('shot_number')} — "
              f"{fm.get('dialogue_character', '?')}: \"{fm.get('dialogue_line', '')}\"")
    print()
    choice = prompt_user("  Process which? (number, or [a]ll)", "a").strip().lower()

    if choice == "a":
        targets = shots
    else:
        try:
            targets = [shots[int(choice) - 1]]
        except (ValueError, IndexError):
            print(c(RED, "  Invalid choice."))
            return

    print()
    print(c(BOLD, "  Lipsync settings (press Enter for defaults):"))
    model_choice = prompt_user("  Model: [2] lipsync-2 / [p] lipsync-2-pro", "2").strip().lower()
    lipsync_model = "lipsync-2-pro" if model_choice.startswith("p") else "lipsync-2"
    print(c(DIM, "  sync_mode: cut_off | loop | bounce | silence | remap"))
    sync_mode = prompt_user("  Sync mode", "cut_off").strip() or "cut_off"

    for path in targets:
        fm, body = parse_note(path)
        shot_num    = fm.get("shot_number", "?")
        clip_path   = Path(str(fm.get("animated_clip", "")).strip()).expanduser()
        audio_path  = Path(str(fm.get("dialogue_audio", "")).strip()).expanduser()

        print()
        print(hr("─"))
        print(c(BOLD, f"  LIP SYNC — Shot {shot_num}"))
        print(c(DIM,  f"  Video: {clip_path.name}"))
        print(c(DIM,  f"  Audio: {audio_path.name}"))
        print(c(DIM,  f"  Model: {lipsync_model}  |  Sync: {sync_mode}"))
        print()

        if not clip_path.exists():
            print(c(RED, f"  Clip not found: {clip_path}"))
            continue
        if not audio_path.exists():
            print(c(RED, f"  Audio not found: {audio_path}"))
            continue

        try:
            print(c(DIM, "  Uploading video…"))
            video_url = upload_to_fal(clip_path)
            print(c(DIM, "  Uploading audio…"))
            audio_url = upload_to_fal(audio_path)
            tmp_clip  = generate_lipsync(video_url, audio_url, lipsync_model, sync_mode)
        except Exception as e:
            print(c(RED, f"  Lip sync failed: {e}"))
            if not ask_yn("  Continue to next shot?", default=True):
                return
            continue

        open_video(tmp_clip)
        print(c(BOLD, "  Synced clip opened for preview."))
        print()

        if ask_yn("  Approve this lip sync?"):
            dest = ANIMATED_CLIPS_DIR / f"{path.stem}_synced.mp4"
            tmp_clip.rename(dest)
            print(c(GREEN, f"  ✓ Saved: {dest.name}"))
            fm_now, body_now = parse_note(path)
            fm_now["lipsync_clip"] = str(dest)
            write_note(path, fm_now, body_now)
        else:
            tmp_clip.unlink(missing_ok=True)
            print(c(YELLOW, "  Rejected — re-run lip sync to retry."))


def claude_generate_prop_prompt(
    client: anthropic.Anthropic,
    prop: dict,
) -> str:
    """Generate a natural-language prop reference sheet prompt from a prop note."""
    user_msg = (
        f"Prop: {prop.get('name', '?')}\n"
        f"Physical description: {prop.get('physical_description', '')}\n"
        f"Material: {prop.get('material', '')}\n"
        f"Function in story: {prop.get('function_in_story', '')}\n"
        f"Notes: {prop.get('notes', '')}\n\n"
        "Write a reference sheet prompt for this prop as an isolated object — "
        "clear, detailed, lit to reveal material and surface. "
        "Match the project's steampunk expressionist visual style."
    )
    msg = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=512,
        system=CLAUDE_SYSTEM_CHAR,
        messages=[{"role": "user", "content": user_msg}],
    )
    return msg.content[0].text.strip()


def open_image(path: Path) -> None:
    try:
        if platform.system() == "Darwin":
            subprocess.Popen(["open", str(path)])
        elif platform.system() == "Linux":
            subprocess.Popen(["xdg-open", str(path)])
        else:
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception as e:
        print(c(YELLOW, f"  Could not open image: {e}"))


# ── Reference image collection (mode 2) ───────────────────────────────────────
def _resolve_shot_references(body: str) -> list[Path]:
    """
    Parse ## Shot References section. For each [[link]], find the matching
    shot note in Shot Prompts/ and return its approved_still path.
    Also accepts direct image file links that resolve in Approved Stills/.
    """
    m = SHOT_REF_RE.search(body)
    if not m:
        return []

    section   = m.group(1)
    links     = re.findall(r"\[\[([^\]]+)\]\]", section)
    ref_paths: list[Path] = []
    seen:      set[Path]  = set()

    for link in links:
        name = link.split("|")[0].strip()
        stem = Path(name).stem

        found: Path | None = None
        for shot_md in sorted(SHOTS_DIR.glob("*.md")):
            if shot_md.stem == stem:
                fm, _ = parse_note(shot_md)
                still = (fm.get("approved_still") or "").strip()
                if still:
                    sp = Path(still).expanduser()
                    if sp.exists() and sp not in seen:
                        found = sp
                break

        if not found:
            ext        = Path(name).suffix.lower()
            candidates = [name] if ext in IMAGE_EXTS else [f"{stem}{e}" for e in IMAGE_EXTS]
            for search_dir in (APPROVED_STILLS_DIR, REJECTED_STILLS_DIR):
                for candidate in candidates:
                    p = search_dir / candidate
                    if p.exists() and p not in seen:
                        found = p
                        break
                if found:
                    break

        if found:
            seen.add(found)
            ref_paths.append(found)

    return ref_paths


def _collect_image_links(body: str, seen: set[Path]) -> list[Path]:
    """
    Scan entire note body for [[filename]] wikilinks that resolve to image files.
    Search order: Reference Images/ → Approved Stills/ → Characters/
    Skips paths already in `seen`.
    """
    links     = re.findall(r"\[\[([^\]]+)\]\]", body)
    ref_paths: list[Path] = []

    for link in links:
        name = link.split("|")[0].strip()
        stem = Path(name).stem
        ext  = Path(name).suffix.lower()

        candidates = [name] if ext in IMAGE_EXTS else [f"{stem}{e}" for e in IMAGE_EXTS]

        found: Path | None = None
        for search_dir in REF_SEARCH_DIRS:
            for candidate in candidates:
                p = search_dir / candidate
                if p.exists() and p not in seen:
                    found = p
                    break
            if found:
                break

        if found:
            seen.add(found)
            ref_paths.append(found)

    return ref_paths


def collect_reference_images(body: str) -> list[Path]:
    """
    Collect up to 4 reference images in priority order:
      1. ## Shot References links → resolved approved stills (first)
      2. Any other [[image]] links in the note body
    Returns Paths in priority order, max 4.
    """
    seen: set[Path] = set()

    shot_refs  = _resolve_shot_references(body)
    for p in shot_refs:
        seen.add(p)

    image_refs = _collect_image_links(body, seen)

    max_refs = 14 if "nano-banana-pro" in FAL_MODEL_I2I else 10
    return (shot_refs + image_refs)[:max_refs]


# ── Claude API ─────────────────────────────────────────────────────────────────
def _strip_fences(raw: str) -> str:
    """Remove accidental markdown code fences from Claude's JSON output."""
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$",          "", raw)
    return raw.strip()


def claude_generate_prompt(
    client: anthropic.Anthropic,
    fm: dict,
    characters: list[dict],
    canonical_prompts: list[tuple[int, str]],
    mode: int,
    ref_count: int,
) -> dict:
    """Call Claude to generate a JSON prompt dict for this shot."""
    char_block = ""
    if characters:
        parts = []
        for ch in characters:
            parts.append(
                f"  {ch.get('name', '?')} ({ch.get('role', '')}):\n"
                f"    Physical: {ch.get('physical_description', '')}\n"
                f"    Costume:  {ch.get('costume', '')}"
            )
        char_block = "\nCharacters in this shot:\n" + "\n".join(parts) + "\n"

    prompt_block = ""
    if canonical_prompts:
        entries = "\n\n".join(
            f"Shot {num}:\n{text}" for num, text in canonical_prompts
        )
        prompt_block = (
            "\nApproved canonical JSON prompts — extract and reuse specific technical language "
            "(lighting, grain, contrast, texture, compositional phrases) and carry those exact "
            "values into the new JSON:\n\n"
            + entries + "\n"
        )

    ref_block = ""
    if mode == 2 and ref_count > 0:
        positions = [
            "@image1 defines the overall visual style and film grain.",
            "@image2 is the previous approved frame — match its lighting direction, contrast ratio, and texture exactly.",
            "@image3 shows the character's appearance — maintain visual consistency.",
            "@image4 is a shot-specific reference — use for composition or subject guidance.",
        ]
        labels    = [f"  {positions[i]}" for i in range(ref_count)]
        ref_block = (
            f"\nReference images available ({ref_count} total) — "
            "these will be appended to the scene field automatically after you respond:\n"
            + "\n".join(labels) + "\n"
        )

    coverage_block = ""
    if fm.get("coverage_parent"):
        _angle_desc = {
            "master":   "wider establishing view — spatial relationships clear",
            "closeup":  "tighter face/emotion/detail coverage",
            "profile":  "side view of the subject/action",
            "reverse":  "opposite side of the axis, preserving continuity",
            "insert":   "close detail of an existing object/body/action already in the scene",
            "overhead": "top-down or high overhead view of the same blocking",
            "pov":      "subjective view from a specified character or position",
        }.get(str(fm.get("coverage_role", "")), str(fm.get("coverage_role", "")))
        coverage_block = (
            f"\nCoverage context:\n"
            f"  This is {fm.get('coverage_role')} coverage of {fm.get('coverage_parent')}.\n"
            f"  Angle intent: {_angle_desc}.\n"
            f"  Continuity anchor: {fm.get('continuity_anchor', '')}\n"
            f"  Reference images are for style/continuity matching ONLY.\n"
            f"  Do NOT copy the parent camera angle or composition.\n"
            f"  This shot shows the same beat from a {fm.get('coverage_role')} perspective.\n"
        )

    user_msg = (
        f"Shot {fm.get('shot_number')} — {fm.get('scene', '')}\n"
        f"Location: {fm.get('location', '')}\n"
        f"Time of day: {fm.get('time_of_day', '')}\n"
        f"Description: {fm.get('description', '')}\n"
        f"{char_block}"
        f"{coverage_block}"
        f"{prompt_block}"
        f"{ref_block}"
        "\nOutput the JSON prompt for this shot."
    )

    msg = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=1024,
        system=CLAUDE_SYSTEM_GEN,
        messages=[{"role": "user", "content": user_msg}],
    )
    raw         = _strip_fences(msg.content[0].text)
    prompt_dict = json.loads(raw)

    if mode == 2 and ref_count > 0:
        suffix = " Maintain style of @image1."
        if ref_count >= 2:
            suffix += " Match grain and contrast of @image2."
        prompt_dict["scene"] = prompt_dict.get("scene", "") + suffix

    return prompt_dict


def claude_revise_prompt(
    client: anthropic.Anthropic,
    original_prompt_json: str,
    feedback: str,
) -> dict:
    """Revise a JSON prompt dict based on user feedback. Returns revised dict."""
    user_msg = (
        f"Original JSON prompt:\n{original_prompt_json}\n\n"
        f"User feedback (what's wrong):\n{feedback}\n\n"
        "Output the revised JSON prompt."
    )
    msg = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=1024,
        system=CLAUDE_SYSTEM_REV,
        messages=[{"role": "user", "content": user_msg}],
    )
    raw = _strip_fences(msg.content[0].text)
    return json.loads(raw)


# ── Animation helpers ─────────────────────────────────────────────────────────

_NO_AUDIO_RE = re.compile(
    r"\b(quiet|silent|silence|no\s+sound|no\s+audio|mute|muted|none|nothing)\b",
    re.IGNORECASE,
)


def _wants_audio(sound_desc: str) -> bool:
    """Return False if the user's sound description indicates no audio desired."""
    if not sound_desc.strip():
        return False
    return not bool(_NO_AUDIO_RE.search(sound_desc))


# ── Animation prompt generation via Claude ────────────────────────────────────

_DEFAULT_ANIM_SYSTEM = (
    "You are a motion direction assistant for an AI film pipeline. "
    "Given a shot description, a visual motion direction, and an optional sound/audio direction, "
    "write a short Kling-ready animation prompt (1–3 sentences, under 120 words). "
    "Describe MOTION — subtle camera moves, character gestures, environmental movement "
    "(wind, light flicker, crowd energy). "
    "When sound direction is provided, append a brief audio note at the end. "
    "If no sound direction is given, focus on visual motion only. "
    "Do NOT redesign composition, characters, lighting, palette, or visual style. "
    "Do NOT introduce new elements. Preserve the approved still exactly. "
    "Output only the prompt text, no preamble."
)

_DEFAULT_ANIM_REV_SYSTEM = (
    "You are revising an animation motion prompt for an AI film pipeline. "
    "Given the original animation prompt and user feedback, output a revised prompt "
    "(1–3 sentences, under 120 words) that addresses the feedback. "
    "Output only the revised prompt text, no preamble."
)


def _load_anim_guide() -> str:
    """
    Load the Kling animation prompting guide from Story Documents if present.
    Returns the file contents as a string, or empty string if not found.
    Fails silently — absence of the guide does not affect pipeline operation.
    """
    guide_path = VAULT_ROOT / "Story Documents" / "Kling 3 Animation Prompting Guide.md"
    try:
        if guide_path.exists():
            return guide_path.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def claude_generate_anim_prompt(
    client: anthropic.Anthropic,
    fm: dict,
    visual_desc: str,
    sound_desc: str = "",
    dialogue_line: str = "",
    dialogue_delivery: str = "",
) -> str:
    """
    Generate a short Kling-ready motion prompt from text context only.

    visual_desc — what the shot looks like / how it moves (always required).
    sound_desc  — what the shot sounds like (optional; omit for silent/no audio).
    dialogue_line — spoken line for the character (injected as mid-action constraint).
    dialogue_delivery — delivery note for the spoken line.
    """
    base_system = CLAUDE_SYSTEM_ANIM or _DEFAULT_ANIM_SYSTEM
    guide       = _load_anim_guide()
    system      = f"{base_system}\n\n---\n\n{guide}" if guide else base_system

    base_context = (
        f"Shot {fm.get('shot_number')} — {fm.get('scene', '')}\n"
        f"Description: {fm.get('description', '')}\n"
        f"Location: {fm.get('location', '')}\n"
        f"Time of day: {fm.get('time_of_day', '')}\n"
        f"Characters: {', '.join(fm.get('characters') or [])}\n"
    )

    approved_prompt = str(fm.get("approved_prompt", "")).strip()
    if approved_prompt:
        base_context += f"\nGeneration prompt used to create the approved still:\n{approved_prompt}\n"

    intent_block = f"Visual motion direction: {visual_desc}\n"
    if sound_desc.strip():
        intent_block += f"Sound/audio direction: {sound_desc}\n"
    if dialogue_line.strip():
        intent_block += (
            f"\nSpoken dialogue (must occur mid-shot, not at the very start or end — "
            f"the character should be mid-action before and after the line): \"{dialogue_line}\"\n"
        )
        if dialogue_delivery.strip():
            intent_block += f"Delivery: {dialogue_delivery}\n"

    user_text = base_context + "\n" + intent_block + "\nWrite the animation prompt."

    msg = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=256,
        system=system,
        messages=[{"role": "user", "content": user_text}],
    )
    return msg.content[0].text.strip()


def claude_revise_anim_prompt(
    client: anthropic.Anthropic,
    original: str,
    feedback: str,
) -> str:
    """Revise an animation prompt based on user feedback."""
    system = CLAUDE_SYSTEM_ANIM_REV or _DEFAULT_ANIM_REV_SYSTEM
    user_msg = (
        f"Original animation prompt:\n{original}\n\n"
        f"User feedback:\n{feedback}\n\n"
        "Output the revised animation prompt."
    )
    msg = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=256,
        system=system,
        messages=[{"role": "user", "content": user_msg}],
    )
    return msg.content[0].text.strip()


# ── fal.ai image-to-video ──────────────────────────────────────────────────────

def open_video(path: Path) -> None:
    try:
        if platform.system() == "Darwin":
            subprocess.Popen(["open", str(path)])
        elif platform.system() == "Linux":
            subprocess.Popen(["xdg-open", str(path)])
        else:
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception as e:
        print(c(YELLOW, f"  Could not open video: {e}"))


def _valid_duration(duration: int, endpoint_id: str) -> int:
    """
    Validate duration against model-specific constraints and return a safe value.

    Kling V3 standard: 3–15 seconds.
    Hailuo 2.3 Fast:   5–10 seconds (safe range; fal docs not locally available).
    Unknown endpoints: pass through unchanged.
    """
    if "kling-video/v3" in endpoint_id:
        if 3 <= duration <= 15:
            return duration
        safe = 5
        print(c(YELLOW, f"  {duration}s invalid for Kling V3 (3–15). Using {safe}s."))
        return safe
    elif "minimax/hailuo" in endpoint_id:
        # Hailuo 2.3 Fast only accepts '6' or '10'.
        if duration == 10:
            return 10
        if duration != 6:
            print(c(YELLOW, f"  Hailuo only supports 6s or 10s. {duration}s → using 6s."))
        return 6
    return duration


def build_i2v_args(
    endpoint_id: str,
    image_url: str,
    prompt: str,
    duration: int,
    generate_audio: bool,
    negative_prompt: str,
    cfg_scale: float,
    end_image_url: str | None = None,
    voice_id: str = "",
) -> dict:
    """
    Build the fal.ai arguments dict for an image-to-video request.
    Each model family uses different field names and supports different options.
    """
    if "kling-video/v3" in endpoint_id:
        # Kling V3 standard — documented fal schema
        args: dict = {
            "start_image_url": image_url,
            "prompt":          prompt,
            "duration":        str(duration),   # Kling wants a string
            "generate_audio":  generate_audio,
        }
        if voice_id:
            args["voice_id"] = voice_id
        if end_image_url:
            args["end_image_url"] = end_image_url
        if negative_prompt:
            args["negative_prompt"] = negative_prompt
        if cfg_scale is not None:
            args["cfg_scale"] = cfg_scale
        return args

    elif "minimax/hailuo" in endpoint_id:
        # Hailuo 2.3 Fast — only '6' or '10' accepted for duration (string, same as Kling).
        # Does NOT support generate_audio or end_image_url.
        args = {
            "image_url": image_url,
            "prompt":    prompt,
            "duration":  str(duration),
        }
        if negative_prompt:
            args["negative_prompt"] = negative_prompt
        if cfg_scale is not None:
            args["cfg_scale"] = cfg_scale
        return args

    else:
        # Unknown endpoint — generic fallback
        print(c(YELLOW, f"  Unknown I2V endpoint '{endpoint_id}' — using generic payload. "
                        f"Check field names if the request fails."))
        args = {
            "image_url": image_url,
            "prompt":    prompt,
            "duration":  duration,
        }
        if negative_prompt:
            args["negative_prompt"] = negative_prompt
        if cfg_scale is not None:
            args["cfg_scale"] = cfg_scale
        return args


def generate_i2v(
    endpoint_id: str,
    image_url: str,
    anim_prompt: str,
    duration: int,
    generate_audio: bool = False,
    negative_prompt: str = "",
    cfg_scale: float = 0.5,
    end_image_url: str | None = None,
    voice_id: str = "",
) -> tuple[Path, float | None, str | None]:
    """
    Image-to-video via the given fal endpoint.
    Returns (tmp_path, billed_cost_or_None, request_id_or_None).
    """
    print(c(DIM, f"\n  Submitting to {endpoint_id}…"))
    args = build_i2v_args(
        endpoint_id, image_url, anim_prompt, duration,
        generate_audio, negative_prompt, cfg_scale, end_image_url, voice_id,
    )
    result, request_id = _fal_submit(endpoint_id, args)

    videos = result.get("video") or result.get("videos") or []
    if isinstance(videos, dict):
        videos = [videos]
    if not videos:
        raise RuntimeError(f"No video in fal.ai response: {result}")

    video_url = videos[0].get("url", "")
    if not video_url:
        raise RuntimeError(f"No video URL in response: {videos[0]}")

    ext = Path(video_url.split("?")[0]).suffix or ".mp4"
    tmp = Path(tempfile.mktemp(suffix=ext))
    urllib.request.urlretrieve(video_url, tmp)
    return tmp, _cost_from_result_or_api(result, request_id), request_id


# ── Character sheet processor (mode 3) ────────────────────────────────────────
def process_char_sheet(
    char_name: str,
    claude_client: anthropic.Anthropic,
    shot_path: Path | None = None,
    shot_body: str = "",
) -> bool:
    """
    Generate a canonical character reference image via GPT Image 2.
    Returns True if a reference was approved and saved.
    """
    char = load_character(char_name)
    if not char:
        print(c(RED, f"  Character note not found: {char_name}"))
        return False

    print()
    print(hr("─"))
    print(c(BOLD, f"  CHARACTER SHEET — {char.get('name', char_name)}"))
    print(c(DIM,  f"  Model: {FAL_MODEL_CHAR}"))
    print()
    print(f"  {c(BOLD, 'Physical:')} {char.get('physical_description', '')}")
    print(f"  {c(BOLD, 'Costume:')}  {char.get('costume', '')}")
    print()

    print(c(BOLD, "  Generating character prompt via Claude…"))
    try:
        suggested = claude_generate_char_prompt(claude_client, char)
    except Exception as e:
        print(c(RED, f"  Claude error: {e}"))
        return False

    print()
    print(c(BOLD, "  SUGGESTED PROMPT:"))
    print()
    print(f"    {suggested}")
    print()

    action = prompt_user("  [e]dit / [u]se as-is / [s]kip", "u").lower()
    if action.startswith("s"):
        print(c(YELLOW, "  Character sheet skipped."))
        return False
    if action.startswith("e"):
        suggested = edit_in_editor(suggested)

    char_prompt    = suggested
    generation_log: list[dict] = []
    attempt        = 0

    while True:
        attempt += 1
        print()
        print(hr())
        print(c(BOLD, "  GENERATING CHARACTER SHEET…"))
        print()

        try:
            tmp_still, billed_cost = generate_char_sheet(char_prompt)
        except Exception as e:
            print(c(RED, f"  Generation failed: {e}"))
            if not ask_yn("  Retry?"):
                return False
            attempt -= 1
            continue

        open_image(tmp_still)
        print()
        print(c(BOLD, "  Image opened for preview."))
        print()

        if ask_yn("  Approve this character sheet?"):
            safe_name    = re.sub(r"[^a-z0-9]+", "_", char.get("name", char_name).lower()).strip("_")
            ref_filename = f"{safe_name}_reference.png"
            ref_path     = CHARACTERS_DIR / ref_filename
            if ref_path.exists():
                from datetime import datetime
                ts       = datetime.now().strftime("%H%M%S")
                ref_path = CHARACTERS_DIR / f"{safe_name}_reference_{ts}.png"
            tmp_still.rename(ref_path)

            generation_log.append({
                "attempt":         attempt,
                "billed_cost":     billed_cost,
                "result":          "approved",
                "still_path":      str(ref_path),
                "rejection_notes": "",
            })

            for p in CHARACTERS_DIR.glob("*.md"):
                if p.stem.lower() == char_name.strip().lower():
                    raw = p.read_text(encoding="utf-8")
                    m   = _CHAR_FM_RE.match(raw)
                    if m:
                        try:
                            char_fm = yaml.safe_load(m.group(1)) or {}
                        except yaml.YAMLError:
                            char_fm = {}
                        body_text = raw[m.end():]

                        char_fm["canonical_reference"] = str(ref_path)

                        refs = char_fm.get("reference_images") or []
                        if isinstance(refs, str):
                            refs = [refs]
                        refs = [str(r) for r in refs]
                        if str(ref_path) not in refs:
                            refs.append(str(ref_path))
                        char_fm["reference_images"] = refs

                        if ask_yn("  Set as canonical reference for future shots?", default=False):
                            char_fm["use_as_reference"] = True

                        _write_char_note(p, char_fm, body_text)
                        print(c(GREEN, f"  Character note updated: {p.name}"))
                    break

            if shot_path:
                fm_now, body_now = parse_note(shot_path)
                fm_now["status"]              = "generated"
                fm_now["approved"]            = True
                fm_now["canonical_reference"] = True
                fm_now["approved_prompt"]     = char_prompt
                fm_now["approved_still"]      = str(ref_path)
                fm_now["generation_log"]      = generation_log
                recalculate_spend(fm_now)
                new_body, _ = ensure_obs_links(body_now, "Characters")
                write_note(shot_path, fm_now, new_body)
                update_project_table()
                print(c(DIM, "  Shot note updated."))

            print()
            print(c(GREEN, "  ✓ Character sheet approved."))
            print(c(DIM,   f"  Saved : {ref_path}"))
            return True

        print()
        feedback              = prompt_user("  What's wrong with it?")
        REJECTED_STILLS_DIR.mkdir(parents=True, exist_ok=True)
        rej_dest              = REJECTED_STILLS_DIR / tmp_still.name
        tmp_still.rename(rej_dest)
        print(c(DIM, f"  Moved to Rejected Stills: {rej_dest.name}"))

        generation_log.append({
            "attempt":         attempt,
            "billed_cost":     billed_cost,
            "result":          "rejected",
            "still_path":      str(rej_dest),
            "rejection_notes": feedback,
        })

        print()
        print(c(BOLD, "  Revising prompt via Claude…"))
        try:
            revised = claude_revise_prompt(claude_client, char_prompt, feedback)
            if isinstance(revised, dict):
                revised = json.dumps(revised)
        except Exception as e:
            print(c(RED, f"  Claude error: {e}"))
            revised = char_prompt

        print()
        print(c(BOLD, "  REVISED PROMPT:"))
        print()
        print(f"    {revised}")
        print()

        rev_action = prompt_user("  [e]dit revised / [u]se as-is", "u").lower()
        if rev_action.startswith("e"):
            revised = edit_in_editor(revised)
        char_prompt = revised


# ── Prop sheet processor ───────────────────────────────────────────────────────
def process_prop_sheet(
    prop_name: str,
    claude_client: anthropic.Anthropic,
) -> bool:
    """
    Generate a canonical prop reference image via GPT Image 2.
    Returns True if a reference was approved and saved.
    """
    prop = load_prop(prop_name)
    if not prop:
        print(c(RED, f"  Prop note not found: {prop_name}"))
        return False

    print()
    print(hr("─"))
    print(c(BOLD, f"  PROP SHEET — {prop.get('name', prop_name)}"))
    print(c(DIM,  f"  Model: {FAL_MODEL_CHAR}"))
    print()
    print(f"  {c(BOLD, 'Physical:')} {prop.get('physical_description', '')}")
    print(f"  {c(BOLD, 'Material:')} {prop.get('material', '')}")
    print()

    print(c(BOLD, "  Generating prop prompt via Claude…"))
    try:
        suggested = claude_generate_prop_prompt(claude_client, prop)
    except Exception as e:
        print(c(RED, f"  Claude error: {e}"))
        return False

    print()
    print(c(BOLD, "  SUGGESTED PROMPT:"))
    print()
    print(f"    {suggested}")
    print()

    action = prompt_user("  [e]dit / [u]se as-is / [s]kip", "u").lower()
    if action.startswith("s"):
        print(c(YELLOW, "  Prop sheet skipped."))
        return False
    if action.startswith("e"):
        suggested = edit_in_editor(suggested)

    prop_prompt    = suggested
    generation_log: list[dict] = []
    attempt        = 0

    while True:
        attempt += 1
        print()
        print(hr())
        print(c(BOLD, "  GENERATING PROP SHEET…"))
        print()

        try:
            tmp_still, billed_cost = generate_char_sheet(prop_prompt)
        except Exception as e:
            print(c(RED, f"  Generation failed: {e}"))
            if not ask_yn("  Retry?"):
                return False
            attempt -= 1
            continue

        open_image(tmp_still)
        print()
        print(c(BOLD, "  Image opened for preview."))
        print()

        if ask_yn("  Approve this prop sheet?"):
            safe_name    = re.sub(r"[^a-z0-9]+", "_", prop.get("name", prop_name).lower()).strip("_")
            ref_filename = f"{safe_name}_reference.png"
            ref_path     = PROPS_DIR / ref_filename
            if ref_path.exists():
                from datetime import datetime
                ts       = datetime.now().strftime("%H%M%S")
                ref_path = PROPS_DIR / f"{safe_name}_reference_{ts}.png"
            tmp_still.rename(ref_path)

            for p in PROPS_DIR.glob("*.md"):
                if p.stem.lower() == prop_name.strip().lower():
                    raw = p.read_text(encoding="utf-8")
                    m   = _CHAR_FM_RE.match(raw)
                    if m:
                        try:
                            prop_fm = yaml.safe_load(m.group(1)) or {}
                        except yaml.YAMLError:
                            prop_fm = {}
                        body_text = raw[m.end():]

                        prop_fm["canonical_reference"] = str(ref_path)

                        refs = prop_fm.get("reference_images") or []
                        if isinstance(refs, str):
                            refs = [refs]
                        refs = [str(r) for r in refs]
                        if str(ref_path) not in refs:
                            refs.append(str(ref_path))
                        prop_fm["reference_images"] = refs

                        _write_char_note(p, prop_fm, body_text)
                        print(c(GREEN, f"  Prop note updated: {p.name}"))
                    break

            print()
            print(c(GREEN, "  ✓ Prop sheet approved."))
            print(c(DIM,   f"  Saved : {ref_path}"))
            return True

        print()
        feedback  = prompt_user("  What's wrong with it?")
        rej_dest  = REJECTED_STILLS_DIR / tmp_still.name
        tmp_still.rename(rej_dest)
        print(c(DIM, f"  Moved to Rejected Stills: {rej_dest.name}"))

        generation_log.append({
            "attempt":         attempt,
            "billed_cost":     billed_cost,
            "result":          "rejected",
            "still_path":      str(rej_dest),
            "rejection_notes": feedback,
        })

        print()
        print(c(BOLD, "  Revising prompt via Claude…"))
        try:
            revised = claude_revise_prompt(claude_client, prop_prompt, feedback)
            if isinstance(revised, dict):
                revised = json.dumps(revised)
        except Exception as e:
            print(c(RED, f"  Claude error: {e}"))
            revised = prop_prompt

        print()
        print(c(BOLD, "  REVISED PROMPT:"))
        print()
        print(f"    {revised}")
        print()

        rev_action = prompt_user("  [e]dit revised / [u]se as-is", "u").lower()
        if rev_action.startswith("e"):
            revised = edit_in_editor(revised)
        prop_prompt = revised


# ── Shot processor ─────────────────────────────────────────────────────────────
def process_shot(path: Path, claude_client: anthropic.Anthropic) -> bool:
    fm, body = parse_note(path)
    shot_num = fm.get("shot_number", "?")
    scene    = fm.get("scene", path.stem)

    body, changed = ensure_obs_links(body, PROJECT_NAME)
    if changed:
        write_note(path, fm, body)

    char_names: list[str] = fm.get("characters") or []
    if char_names:
        body, changed = ensure_obs_links(body, *char_names)
        if changed:
            write_note(path, fm, body)

    print()
    print(hr("═"))
    print(c(BOLD, f"  SHOT {shot_num} — {scene}"))
    print(hr("═"))
    print(c(DIM, f"  File: {path.relative_to(VAULT_ROOT)}"))
    print()
    for key, label in [
        ("description", "Description"),
        ("location",    "Location"),
        ("time_of_day", "Time of Day"),
    ]:
        if val := fm.get(key):
            print(f"  {c(BOLD, label + ':')} {val}")
    if char_names:
        print(f"  {c(BOLD, 'Characters:')} {c(MAGENTA, ', '.join(char_names))}")
    print()

    characters        = [ch for n in char_names if (ch := load_character(n)) is not None]
    canonical_prompts = find_canonical_prompts()
    prior_attempts    = len(fm.get("generation_log") or [])
    attempt_n         = prior_attempts

    prompt_dict: dict       = {}
    prompt_str:  str        = ""
    need_new_prompt         = True
    mode                    = 1
    ref_paths: list[Path]   = []

    while True:
        if need_new_prompt:
            mode = choose_mode()

            if mode == 3:
                char_name = prompt_user("  Which character? (enter name)").strip()
                if char_name:
                    approved = process_char_sheet(
                        char_name, claude_client,
                        shot_path=path, shot_body=body,
                    )
                    if approved:
                        break
                    _, body = parse_note(path)
                print()
                print(hr())
                print(c(BOLD, f"  Returning to shot {shot_num} — {scene}…"))
                continue

            ref_paths = []
            if mode == 2:
                print()
                print(hr())
                print(c(BOLD, "  Scanning note for reference images…"))
                ref_paths = collect_reference_images(body)

                # Auto-inject character references for any characters in the FM
                # that weren't already found via wikilinks in the note body.
                seen_paths = set(ref_paths)
                for ch_name in char_names:
                    char_ref = get_character_reference_image(ch_name)
                    max_refs = 14 if "nano-banana-pro" in FAL_MODEL_I2I else 10
                    if char_ref and char_ref not in seen_paths and len(ref_paths) < max_refs:
                        ref_paths.append(char_ref)
                        seen_paths.add(char_ref)

                if ref_paths:
                    for i, rp in enumerate(ref_paths, 1):
                        print(c(DIM, f"  @image{i} ← {rp.parent.name}/{rp.name}"))
                    print()
                else:
                    print(c(YELLOW, "  No reference images found — falling back to text-to-image."))
                    mode = 1

        print()
        print(hr())
        if need_new_prompt:
            saved_prompt = fm.get("prompt") or {}
            if saved_prompt and isinstance(saved_prompt, dict):
                starting_dict = saved_prompt
                print(c(BOLD, "  PROMPT (from note) — edit before generating:"))
            else:
                char_subjects = []
                for ch in characters:
                    name  = ch.get("name", "")
                    phys  = ch.get("physical_description", "")
                    cost  = ch.get("costume", "")
                    if name:
                        char_subjects.append(f"{name}: {phys} {cost}".strip())
                ref_note = (f" Reference images available as @image1–@image{len(ref_paths)}."
                            if mode == 2 and ref_paths else "")
                starting_dict = {
                    "scene":         fm.get("description", ""),
                    "subjects":      char_subjects,
                    "style":         DEFAULT_STYLE,
                    "color_palette": DEFAULT_PALETTE,
                    "lighting":      fm.get("time_of_day", ""),
                    "mood":          "",
                    "composition":   f"{fm.get('location', '')}.{ref_note}",
                    "camera":        {
                        "angle":    "",
                        "distance": DEFAULT_DISTANCE,
                        "lens":     DEFAULT_LENS,
                    },
                }
                print(c(BOLD, "  PROMPT SKELETON — edit before generating:"))
            print()
            print(json.dumps(starting_dict, indent=2))
            print()
            action = prompt_user("  [e]dit / [u]se as-is / [s]kip", "e").lower()
            if action.startswith("s"):
                print(c(YELLOW, "  Shot skipped."))
                return False
            working_dict = starting_dict
            if not action.startswith("u"):
                raw_edited = edit_in_editor(json.dumps(starting_dict, indent=2))
                try:
                    working_dict = json.loads(raw_edited)
                    print(c(GREEN, "  JSON parsed OK."))
                except json.JSONDecodeError as e:
                    print(c(RED, f"  Invalid JSON after edit: {e} — using previous version."))
        else:
            print(c(BOLD, "  REVISED PROMPT (JSON) — ready to generate:"))
            print()
            print(json.dumps(prompt_dict, indent=2))
            print()
            action = prompt_user("  [e]dit / [u]se as-is / [s]kip", "u").lower()
            if action.startswith("s"):
                print(c(YELLOW, "  Shot skipped."))
                return False
            working_dict = prompt_dict
            if action.startswith("e"):
                raw_edited = edit_in_editor(json.dumps(prompt_dict, indent=2))
                try:
                    working_dict = json.loads(raw_edited)
                    print(c(GREEN, "  JSON parsed OK."))
                except json.JSONDecodeError as e:
                    print(c(RED, f"  Invalid JSON: {e} — using pre-edit version."))

        prompt_dict = working_dict
        prompt_str  = json.dumps(prompt_dict)

        fm_now, body_now = parse_note(path)
        fm_now["prompt"] = prompt_dict
        write_note(path, fm_now, body_now)

        image_urls: list[str] = []
        if mode == 2 and ref_paths:
            print()
            print(c(BOLD, "  Uploading reference images…"))
            for rp in ref_paths:
                try:
                    image_urls.append(upload_to_fal(rp))
                except Exception as e:
                    print(c(YELLOW, f"  Upload failed ({rp.name}): {e}"))

        attempt_n += 1
        print()
        print(hr())
        print(c(BOLD, f"  GENERATING — attempt {attempt_n}"))
        print()

        try:
            if mode == 2 and image_urls:
                tmp_still, billed_cost = generate_i2i(prompt_str, image_urls)
            else:
                tmp_still, billed_cost = generate_t2i(prompt_str)
        except Exception as e:
            print(c(RED, f"  Generation failed: {e}"))
            if not ask_yn("  Retry with same settings?"):
                return False
            attempt_n -= 1
            continue

        open_image(tmp_still)
        print()
        print(c(BOLD, "  Image opened for preview."))
        print()
        print(c(DIM, f"  Shot     : {shot_num} — {scene}"))
        print(c(DIM, f"  Scene    : {prompt_dict.get('scene', '')[:100]}"))
        if image_urls:
            print(c(DIM, f"  Refs used: {len(image_urls)} image(s)"))
        print()

        if ask_yn("  Approve this still?"):
            is_canonical = ask_yn(
                "  Use as canonical style reference for future shots?",
                default=False,
            )

            APPROVED_STILLS_DIR.mkdir(parents=True, exist_ok=True)
            final_name = make_shot_filename(fm)
            final_path = APPROVED_STILLS_DIR / final_name
            if final_path.exists():
                from datetime import datetime
                ts         = datetime.now().strftime("%H%M%S")
                final_path = APPROVED_STILLS_DIR / final_name.replace(".png", f"_{ts}.png")
            tmp_still.rename(final_path)

            fm, body = parse_note(path)
            fm.setdefault("generation_log", []).append({
                "attempt":         attempt_n,
                "billed_cost":     billed_cost,
                "result":          "approved",
                "still_path":      str(final_path),
                "rejection_notes": "",
            })
            recalculate_spend(fm)
            fm["status"]              = "generated"
            fm["approved"]            = True
            fm["canonical_reference"] = is_canonical
            fm["approved_prompt"]     = prompt_str
            fm["approved_still"]      = str(final_path)

            body, _ = ensure_obs_links(body, PROJECT_NAME, "Approved Stills")

            # Add character reference image links to ## Shot References if not already present
            for ch_name in char_names:
                ref_img = get_character_reference_image(ch_name)
                if ref_img:
                    link = f"[[{ref_img.name}]]"
                    if link not in body:
                        body = re.sub(
                            r"(##\s+Shot References\s*\n)",
                            rf"\1{link}\n",
                            body,
                        )

            write_note(path, fm, body)
            update_project_table()

            print()
            print(c(GREEN, f"  ✓ Shot {shot_num} approved."))
            print(c(DIM,   f"  Still  : {final_path}"))
            if is_canonical:
                print(c(DIM, "  Marked : canonical reference ★"))

            if char_names:
                print()
                if ask_yn("  Save this still as a character reference?", default=False):
                    if len(char_names) == 1:
                        save_character_reference(char_names[0], final_path)
                    else:
                        for i, n in enumerate(char_names, 1):
                            print(f"    {c(CYAN, str(i))}. {n}")
                        raw_choice = prompt_user(
                            "  Which character(s)? (numbers, comma-separated)"
                        )
                        for part in raw_choice.split(","):
                            try:
                                idx = int(part.strip()) - 1
                                if 0 <= idx < len(char_names):
                                    save_character_reference(char_names[idx], final_path)
                            except ValueError:
                                pass

            return True

        print()
        feedback = prompt_user("  What's wrong with it?")

        REJECTED_STILLS_DIR.mkdir(parents=True, exist_ok=True)
        rej_dest = REJECTED_STILLS_DIR / tmp_still.name
        tmp_still.rename(rej_dest)
        print(c(DIM, f"  Moved to Rejected Stills: {rej_dest.name}"))

        fm, body = parse_note(path)
        fm.setdefault("generation_log", []).append({
            "attempt":         attempt_n,
            "billed_cost":     billed_cost,
            "result":          "rejected",
            "still_path":      str(rej_dest),
            "rejection_notes": feedback,
        })
        recalculate_spend(fm)
        fm["approved"] = False

        body, _ = ensure_obs_links(body, PROJECT_NAME, "Rejected Stills")
        write_note(path, fm, body)
        update_project_table()

        print()
        print(c(BOLD, "  Revising prompt via Claude…"))
        try:
            revised_dict = claude_revise_prompt(claude_client, prompt_str, feedback)
        except Exception as e:
            print(c(RED, f"  Claude error: {e}"))
            revised_dict = prompt_dict

        print()
        print(c(BOLD, "  REVISED PROMPT (JSON):"))
        print()
        print(json.dumps(revised_dict, indent=2))
        print()

        rev_action = prompt_user("  [e]dit revised / [u]se as-is", "u").lower()
        if rev_action.startswith("e"):
            raw_rev = edit_in_editor(json.dumps(revised_dict, indent=2))
            try:
                revised_dict = json.loads(raw_rev)
                print(c(GREEN, "  JSON parsed OK."))
            except json.JSONDecodeError as e:
                print(c(RED, f"  Invalid JSON: {e} — using pre-edit version."))

        prompt_dict     = revised_dict
        prompt_str      = json.dumps(prompt_dict)
        need_new_prompt = False

        fm_now, body_now = parse_note(path)
        fm_now["prompt"] = prompt_dict
        write_note(path, fm_now, body_now)

        print()
        print(hr())
        print(c(BOLD, f"  Shot {shot_num} — attempt {attempt_n} rejected. Starting next attempt…"))


# ── Animation workflow ─────────────────────────────────────────────────────────

def _find_animatable_shots() -> list[tuple[Path, Path | None]]:
    """
    Walk Approved Stills/ in filename order. For each image return
    (still_path, note_path_or_None). Excludes stills tied to notes
    marked canonical_reference=True or that already have an animated_clip.
    Orphan stills (no matching note) are included.
    """
    # Scan notes to build lookup and exclusion sets
    still_to_note:   dict[str, Path] = {}   # still filename → note path
    excluded_stills: set[str]        = set() # canonical refs or already animated

    for p in SHOTS_DIR.glob("*.md"):
        if p.name.startswith("_"):
            continue
        fm, _ = parse_note(p)
        still = str(fm.get("approved_still", "")).strip()
        if not still:
            continue
        still_name = Path(still).name
        done = (
            str(fm.get("animated_clip", "")).strip()
            or fm.get("animation_status") == "animated"
        )
        if done:
            excluded_stills.add(still_name)
        else:
            still_to_note[still_name] = p

    result: list[tuple[Path, Path | None]] = []
    seen:   set[str] = set()
    for img in sorted(APPROVED_STILLS_DIR.iterdir()):
        if img.suffix.lower() not in IMAGE_EXTS:
            continue
        if img.name in seen or img.name in excluded_stills:
            continue
        seen.add(img.name)
        result.append((img, still_to_note.get(img.name)))  # note may be None
    return result


def _get_or_create_note_for_still(still_path: Path) -> Path:
    """
    Find the shot note whose approved_still matches still_path.name, or
    create a minimal stub note so animation metadata has somewhere to live.
    """
    for p in SHOTS_DIR.glob("*.md"):
        if p.name.startswith("_"):
            continue
        fm, _ = parse_note(p)
        if Path(str(fm.get("approved_still", ""))).name == still_path.name:
            return p

    # No note found — create a minimal stub
    m        = re.match(r"shot_(\d+)", still_path.stem)
    shot_num = int(m.group(1)) if m else _next_shot_number()
    note_path = SHOTS_DIR / f"{still_path.stem}.md"
    if not note_path.exists():
        fm            = default_shot_fm(shot_num)
        fm["status"]  = "generated"
        fm["approved"] = True
        fm["approved_still"] = str(still_path)
        body = f"[[{PROJECT_NAME}]]\n\n## Shot References\n\n## Director Notes\n\n"
        write_note(note_path, fm, body)
        print(c(DIM, f"  Created stub note: {note_path.name}"))
    return note_path


def _resolve_png_filename(name: str) -> Path | None:
    """
    Find a PNG file by filename (with or without extension) across known folders.
    Searches Approved Stills, Final Frames, Reference Images, Rejected Stills, project root.
    """
    if not name.lower().endswith(".png"):
        name = name + ".png"
    search_dirs = [
        APPROVED_STILLS_DIR,
        FINAL_FRAMES_DIR,
        REFERENCE_IMAGES_DIR,
        REJECTED_STILLS_DIR,
        VAULT_ROOT,
    ]
    for d in search_dirs:
        candidate = d / name
        if candidate.exists():
            return candidate
    # Try absolute path as-is
    p = Path(name).expanduser()
    if p.exists():
        return p
    return None


def _extract_final_frame(clip_path: Path) -> Path | None:
    """
    Extract the last frame of a video clip and save it to FINAL_FRAMES_DIR.
    Returns the frame path on success, None on failure.
    Requires ffmpeg to be available on PATH.
    """
    FINAL_FRAMES_DIR.mkdir(parents=True, exist_ok=True)
    frame_name = clip_path.stem + "_final_frame.png"
    frame_path = FINAL_FRAMES_DIR / frame_name
    try:
        # Seek to 0.5s before end; -update 1 ensures a single frame is written
        result = subprocess.run(
            ["ffmpeg", "-sseof", "-0.5", "-i", str(clip_path),
             "-vframes", "1", "-update", "1", str(frame_path), "-y"],
            capture_output=True,
        )
        if result.returncode == 0 and frame_path.exists():
            return frame_path
        print(c(YELLOW, f"  ffmpeg exited {result.returncode} extracting final frame."))
    except FileNotFoundError:
        print(c(YELLOW, "  ffmpeg not found — skipping final frame extraction."))
    except Exception as e:
        print(c(YELLOW, f"  Final frame extraction failed: {e}"))
    return None


def process_animate_shot(path: Path, claude_client: anthropic.Anthropic) -> bool:
    """Run the animation loop for a single shot. Returns True if a clip was approved."""
    fm, body  = parse_note(path)
    shot_num  = fm.get("shot_number", "?")
    scene     = fm.get("scene", path.stem)

    print()
    print(hr("═"))
    print(c(BOLD, f"  ANIMATE SHOT {shot_num} — {scene}"))
    print(hr("═"))
    print(c(DIM, f"  File  : {path.relative_to(VAULT_ROOT)}"))
    still = str(fm.get("approved_still", "")).strip()
    print(c(DIM, f"  Still : {still or '(none)'}"))
    print()

    if not still:
        print(c(YELLOW, "  No approved_still — skipping."))
        return False
    still_path = Path(still).expanduser()
    if not still_path.exists():
        print(c(YELLOW, f"  Approved still not found on disk: {still_path}"))
        return False

    # ── Build / refine animation prompt ──────────────────────────────────────
    existing_anim_prompt  = str(fm.get("animation_prompt", "")).strip()

    _dlg_line     = str(fm.get("dialogue_line",     "") or "").strip()
    _dlg_delivery = str(fm.get("dialogue_delivery", "") or "").strip()

    def _generate(visual: str, sound: str) -> str:
        return claude_generate_anim_prompt(
            claude_client, fm, visual, sound, _dlg_line, _dlg_delivery
        )

    sound_desc = ""   # may be set below; used to derive use_audio after the block

    if existing_anim_prompt:
        print(c(BOLD, "  EXISTING ANIMATION PROMPT:"))
        print()
        print(f"    {existing_anim_prompt}")
        print()
        action = prompt_user("  [u]se as-is / [e]dit / [r]egenerate / [s]kip", "u").lower()
        if action.startswith("s"):
            print(c(YELLOW, "  Skipped."))
            return False
        if action.startswith("r"):
            print()
            visual_desc = prompt_user("  What does this shot look like?")
            sound_desc  = prompt_user("  What does this shot sound like?")
            print(c(BOLD, "  Regenerating via Claude…"))
            try:
                existing_anim_prompt = _generate(visual_desc, sound_desc)
            except Exception as e:
                print(c(RED, f"  Claude error: {e}"))
            print()
            print(c(BOLD, "  REVISED SUGGESTION:"))
            print()
            print(f"    {existing_anim_prompt}")
            print()
            action = prompt_user("  [u]se as-is / [e]dit", "u").lower()
        if action.startswith("e"):
            existing_anim_prompt = edit_in_editor(existing_anim_prompt)
    else:
        print()
        visual_desc = prompt_user("  What does this shot look like?")
        sound_desc  = prompt_user("  What does this shot sound like?")
        print()
        print(c(BOLD, "  Generating animation prompt via Claude…"))
        try:
            existing_anim_prompt = _generate(visual_desc, sound_desc)
        except Exception as e:
            print(c(RED, f"  Claude error: {e}"))
            existing_anim_prompt = DEFAULT_ANIM_PROMPT or "Slow dolly in. Subtle environmental movement."
        print()
        print(c(BOLD, "  SUGGESTED ANIMATION PROMPT:"))
        print()
        print(f"    {existing_anim_prompt}")
        print()
        action = prompt_user("  [u]se as-is / [e]dit / [s]kip", "u").lower()
        if action.startswith("s"):
            print(c(YELLOW, "  Skipped."))
            return False
        if action.startswith("e"):
            existing_anim_prompt = edit_in_editor(existing_anim_prompt)

    anim_prompt = existing_anim_prompt
    use_audio   = prompt_user("  Generate Kling audio? [y/n]", "n").strip().lower().startswith("y")

    # Save animation_prompt immediately (prompt-only path is useful even without i2v)
    fm_now, body_now = parse_note(path)
    fm_now["animation_prompt"] = anim_prompt
    if fm_now.get("animation_status") in ("not_started", ""):
        fm_now["animation_status"] = "prompt_ready"
    write_note(path, fm_now, body_now)

    if not FAL_MODEL_I2V_FINAL:
        print()
        print(c(YELLOW, "  No I2V model configured in bible — animation prompt saved only."))
        print(c(GREEN,  "  ✓ animation_prompt saved."))
        update_project_table()
        return False

    quality_mode = "final"
    endpoint_id  = FAL_MODEL_I2V_FINAL
    print(c(DIM, f"  Endpoint: {endpoint_id}"))

    # Audio only makes sense for endpoints that support it (Kling)
    supports_audio    = "kling-video/v3" in endpoint_id
    supports_end_frame = "kling-video/v3" in endpoint_id
    effective_audio   = use_audio and supports_audio

    # ── Duration (model-specific validation) ─────────────────────────────────
    alog: list = list(fm_now.get("animation_log") or [])
    attempt    = len(alog)
    _dur_hint  = "3–15 seconds"
    raw_dur    = prompt_user(f"  Duration in seconds ({_dur_hint})", str(DEFAULT_ANIM_DURATION))
    try:
        duration = _valid_duration(int(raw_dur), endpoint_id)
    except ValueError:
        duration = _valid_duration(DEFAULT_ANIM_DURATION, endpoint_id)

    # ── Optional end frame (Kling only) ───────────────────────────��──────────
    end_image_url: str | None = None
    if supports_end_frame:
        end_frame_input = prompt_user(
            "  End frame? (paste PNG filename or leave blank)", ""
        ).strip()
        if end_frame_input:
            ef_path = _resolve_png_filename(end_frame_input)
            if ef_path:
                print(c(DIM, f"  End frame resolved: {ef_path}"))
                try:
                    end_image_url = upload_to_fal(ef_path)
                    print(c(DIM, "  End frame uploaded."))
                except Exception as e:
                    print(c(YELLOW, f"  End frame upload failed: {e} — continuing without."))
                    end_image_url = None
            else:
                print(c(YELLOW, f"  End frame not found: {end_frame_input!r} — continuing without."))

    while True:
        attempt += 1
        print()
        print(hr())
        print(c(BOLD, f"  ANIMATING — attempt {attempt}  [{quality_mode.upper()}]"))
        print(c(DIM,  f"  Duration: {duration}s  |  Audio: {'yes' if effective_audio else 'no'}"
                      f"  |  End frame: {'yes' if end_image_url else 'no'}"
                      f"  |  Endpoint: {endpoint_id}"))
        print()

        try:
            kling_voice = get_character_kling_voice_id(
                str(fm_now.get("dialogue_character", "") or "")
            ) or ""
            still_url                          = upload_to_fal(still_path)
            tmp_clip, billed_cost, request_id  = generate_i2v(
                endpoint_id, still_url, anim_prompt, duration,
                effective_audio, DEFAULT_ANIM_NEG_PROMPT, DEFAULT_ANIM_CFG_SCALE,
                end_image_url, kling_voice,
            )
        except Exception as e:
            print(c(RED, f"  Animation failed: {e}"))
            if not ask_yn("  Retry?"):
                return False
            attempt -= 1
            continue

        open_video(tmp_clip)
        print()
        print(c(BOLD, "  Video opened for preview."))
        print()
        print(c(DIM, f"  Shot : {shot_num} — {scene}"))
        print()

        # Try to fetch billed cost now — billing API may have finalized while user reviewed
        if billed_cost is None:
            billed_cost = _fetch_billed_cost(request_id, verbose=True)

        # If billing API still returned nothing, ask the user
        if billed_cost is None:
            raw_cost = prompt_user("  Billed cost for this generation? (leave blank to skip)", "").strip()
            if raw_cost:
                try:
                    billed_cost = float(raw_cost.lstrip("$"))
                except ValueError:
                    pass

        if ask_yn("  Approve this clip?"):
            ANIMATED_CLIPS_DIR.mkdir(parents=True, exist_ok=True)
            slug      = re.sub(r"[^a-z0-9]+", "_", str(scene).lower()).strip("_")[:30]
            clip_name = f"shot_{str(shot_num).zfill(3)}_{slug}{tmp_clip.suffix}"
            clip_path = ANIMATED_CLIPS_DIR / clip_name
            if clip_path.exists():
                from datetime import datetime
                ts        = datetime.now().strftime("%H%M%S")
                clip_path = ANIMATED_CLIPS_DIR / clip_name.replace(
                    tmp_clip.suffix, f"_{ts}{tmp_clip.suffix}"
                )
            tmp_clip.rename(clip_path)

            # Extract and save the final frame
            final_frame = _extract_final_frame(clip_path)
            if final_frame:
                print(c(DIM, f"  Final frame: {final_frame.name}"))

            alog.append({
                "attempt":         attempt,
                "billed_cost":     billed_cost,
                "quality_mode":    quality_mode,
                "endpoint_id":     endpoint_id,
                "result":          "approved",
                "clip_path":       str(clip_path),
                "final_frame":     str(final_frame) if final_frame else "",
                "rejection_notes": "",
            })

            fm_now, body_now = parse_note(path)
            fm_now["animation_status"] = "animated"
            fm_now["animated_clip"]    = str(clip_path)
            fm_now["final_frame"]      = str(final_frame) if final_frame else ""
            fm_now["animation_log"]    = alog
            recalculate_spend(fm_now)
            write_note(path, fm_now, body_now)
            update_project_table()

            print()
            print(c(GREEN, f"  ✓ Shot {shot_num} animated."))
            print(c(DIM,   f"  Clip : {clip_path}"))
            return True

        # Rejected
        feedback = prompt_user("  What's wrong with it?")

        REJECTED_CLIPS_DIR.mkdir(parents=True, exist_ok=True)
        slug      = re.sub(r"[^a-z0-9]+", "_", str(scene).lower()).strip("_")[:30]
        rej_name  = f"shot_{str(shot_num).zfill(3)}_{slug}_rejected{tmp_clip.suffix}"
        rej_dest  = REJECTED_CLIPS_DIR / rej_name
        if rej_dest.exists():
            from datetime import datetime
            ts       = datetime.now().strftime("%H%M%S")
            rej_dest = REJECTED_CLIPS_DIR / rej_name.replace(
                f"_rejected{tmp_clip.suffix}", f"_rejected_{ts}{tmp_clip.suffix}"
            )
        try:
            shutil.move(str(tmp_clip), rej_dest)
            print(c(DIM, f"  Moved to Rejected Clips: {rej_dest.name}"))
        except Exception as e:
            print(c(YELLOW, f"  Could not move clip to Rejected Clips: {e}"))

        alog.append({
            "attempt":         attempt,
            "billed_cost":     billed_cost,
            "quality_mode":    quality_mode,
            "endpoint_id":     endpoint_id,
            "result":          "rejected",
            "clip_path":       str(rej_dest),
            "rejection_notes": feedback,
        })

        fm_now, body_now = parse_note(path)
        fm_now["animation_status"] = "needs_revision"
        fm_now["animation_log"]    = alog
        recalculate_spend(fm_now)
        write_note(path, fm_now, body_now)

        print()
        print(c(BOLD, "  Revising animation prompt via Claude…"))
        try:
            anim_prompt = claude_revise_anim_prompt(claude_client, anim_prompt, feedback)
        except Exception as e:
            print(c(RED, f"  Claude error: {e}"))

        print()
        print(c(BOLD, "  REVISED PROMPT:"))
        print()
        print(f"    {anim_prompt}")
        print()
        rev_action = prompt_user("  [e]dit / [u]se as-is", "u").lower()
        if rev_action.startswith("e"):
            anim_prompt = edit_in_editor(anim_prompt)

        fm_now, body_now = parse_note(path)
        fm_now["animation_prompt"] = anim_prompt
        write_note(path, fm_now, body_now)

        print()
        print(hr())
        print(c(BOLD, f"  Shot {shot_num} — attempt {attempt} rejected. Starting next attempt…"))


def animate_shots(claude_client: anthropic.Anthropic) -> None:
    print()
    print(c(BOLD + BLUE, "  ██████  ANIMATE  ██████"))
    print(c(DIM,         f"  {PROJECT_NAME} — Image-to-Video Pipeline"))
    if FAL_MODEL_I2V_FINAL:
        print(c(DIM, f"  Model : {FAL_MODEL_I2V_FINAL}"))
    else:
        print(c(YELLOW, "  No I2V model configured (fal_model_i2v_final) — prompt-only mode"))
    print()

    animatable = _find_animatable_shots()
    if not animatable:
        print(c(GREEN, "  No animatable shots found (need approved stills, no animated_clip)."))
        return

    def _print_list(items: list[tuple[Path, Path | None]]) -> None:
        for i, (still, _) in enumerate(items):
            print(f"    {c(CYAN, str(i + 1).rjust(2))}  {c(DIM, still.name)}")

    print(c(BOLD, f"  Found {len(animatable)} animatable shot(s):"))
    _print_list(animatable)

    index_map = {str(i + 1): item for i, item in enumerate(animatable)}

    while True:
        print()
        choice = prompt_user(
            f"  Shot to animate (1–{len(animatable)}, or [q]uit)"
        ).strip().lower()

        if choice in ("q", "quit", "exit"):
            break

        item = index_map.get(choice)
        if item is None:
            print(c(YELLOW, f"  Invalid choice — enter a number between 1 and {len(animatable)}."))
            continue

        still_path, note_path = item
        if note_path is None:
            note_path = _get_or_create_note_for_still(still_path)

        process_animate_shot(note_path, claude_client)

        # Refresh list
        animatable = _find_animatable_shots()
        if not animatable:
            print()
            print(c(GREEN, "  All shots animated."))
            break

        index_map = {str(i + 1): item for i, item in enumerate(animatable)}
        print()
        print(c(BOLD, "  Remaining animatable shot(s):"))
        _print_list(animatable)

    print()


# ── New shot creator ───────────────────────────────────────────────────────────
def create_new_shot() -> None:
    print()
    print(hr("═"))
    print(c(BOLD, "  NEW SHOT"))
    print(hr("═"))

    existing_nums = []
    for p in SHOTS_DIR.glob("*.md"):
        try:
            existing_nums.append(int(str(parse_note(p)[0].get("shot_number", 0)) or 0))
        except (ValueError, TypeError):
            pass
    next_num = (max(existing_nums) + 1) if existing_nums else 1

    raw_num = prompt_user("  Shot number", str(next_num))
    try:
        shot_num = int(raw_num)
    except ValueError:
        shot_num = next_num

    scene       = prompt_user("  Scene (e.g. EXT SURFACE OF EARTH)")
    location    = prompt_user("  Location")
    time_of_day = prompt_user("  Time of day")
    description = prompt_user("  Description")
    chars_raw   = prompt_user("  Characters (comma-separated, or blank)")
    characters  = [ch.strip() for ch in chars_raw.split(",") if ch.strip()]

    fm = default_shot_fm(shot_num)
    fm["scene"]       = scene
    fm["location"]    = location
    fm["time_of_day"] = time_of_day
    fm["description"] = description
    fm["characters"]  = characters

    slug      = re.sub(r"[^a-z0-9]+", "_", scene.lower()).strip("_")[:30]
    filename  = f"shot_{str(shot_num).zfill(3)}_{slug}.md"
    out_path  = SHOTS_DIR / filename

    char_links = "".join(f" | [[{ch}]]" for ch in characters)
    body       = f"[[{PROJECT_NAME}]]{char_links}\n\n## Shot References\n\n## Director Notes\n\n"

    write_note(out_path, fm, body)
    update_project_table()

    print()
    print(c(GREEN, f"  Created: {out_path.name}"))
    print(c(DIM,   f"  Shot {shot_num} — {scene}"))


# ── Claude-assisted shot creation ─────────────────────────────────────────────

def _next_shot_number() -> int:
    nums = []
    for p in SHOTS_DIR.glob("*.md"):
        try:
            nums.append(int(str(parse_note(p)[0].get("shot_number", 0)) or 0))
        except (ValueError, TypeError):
            pass
    return (max(nums) + 1) if nums else 1


def _shot_fm_from_dict(d: dict, shot_num: int) -> dict:
    """Build a shot frontmatter dict from a Claude-proposed dict."""
    fm = default_shot_fm(shot_num)
    fm["scene"]       = str(d.get("scene", ""))
    fm["location"]    = str(d.get("location", ""))
    fm["time_of_day"] = str(d.get("time_of_day", ""))
    fm["description"] = str(d.get("description", ""))
    chars             = d.get("characters", [])
    fm["characters"]  = [str(ch) for ch in chars] if isinstance(chars, list) else []
    return fm


def _write_shot_from_fm(fm: dict) -> Path:
    """Write a shot note to SHOTS_DIR and return its path."""
    shot_num  = fm["shot_number"]
    slug      = re.sub(r"[^a-z0-9]+", "_", fm["scene"].lower()).strip("_")[:30]
    filename  = f"shot_{str(shot_num).zfill(3)}_{slug}.md"
    out_path  = SHOTS_DIR / filename
    chars     = fm.get("characters", [])
    char_links = "".join(f" | [[{ch}]]" for ch in chars)
    body       = f"[[{PROJECT_NAME}]]{char_links}\n\n## Shot References\n\n## Director Notes\n\n"
    write_note(out_path, fm, body)
    return out_path


_NEW_SHOT_SYSTEM = """\
You are a shot note assistant for an AI film production pipeline.
Given a scene/beat description and project style details, output a single JSON shot object.

Output raw JSON only — no markdown fences, no preamble:
{
  "scene": "<brief scene slug in all caps, e.g. INT HIVE CORRIDOR>",
  "location": "<specific location detail>",
  "time_of_day": "<dawn / day / dusk / night / n/a>",
  "description": "<1–3 sentence visual description of shot content and action>",
  "characters": ["<CharName>", ...]
}
"""

_NEW_SEQUENCE_SYSTEM = """\
You are a shot note assistant for an AI film production pipeline.
Given a sequence description and number of shots, output a JSON array of shot objects.

Output raw JSON only — no markdown fences, no preamble:
[
  {
    "scene": "<brief scene slug in all caps>",
    "location": "<specific location detail>",
    "time_of_day": "<dawn / day / dusk / night / n/a>",
    "description": "<1–3 sentence visual description of shot content and action>",
    "characters": ["<CharName>", ...]
  }
]
"""


def create_shot_from_text(claude_client: anthropic.Anthropic) -> None:
    """Claude-assisted single shot creator from a rough scene/beat description."""
    print()
    print(hr("═"))
    print(c(BOLD, "  NEW SHOT — FROM TEXT"))
    print(hr("═"))
    print(c(DIM,  "  Describe the scene or beat. Claude will propose a structured shot note."))
    print()

    description = prompt_user("  Scene / beat description")
    if not description:
        print(c(YELLOW, "  No description entered. Aborting."))
        return

    next_num = _next_shot_number()

    print()
    print(c(BOLD, "  Generating shot note via Claude…"))

    user_msg = (
        f"Project: {PROJECT_NAME}\n"
        f"Visual style: {DEFAULT_STYLE}\n"
        f"Default camera distance: {DEFAULT_DISTANCE}\n\n"
        f"Scene / beat description:\n{description}\n\n"
        "Output the shot JSON object."
    )

    try:
        msg = claude_client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=512,
            system=_NEW_SHOT_SYSTEM,
            messages=[{"role": "user", "content": user_msg}],
        )
        proposed = json.loads(_strip_fences(msg.content[0].text))
    except Exception as e:
        print(c(RED, f"  Claude error: {e}"))
        return

    print()
    print(c(BOLD, "  PROPOSED SHOT:"))
    print()
    print(json.dumps(proposed, indent=2))
    print()

    raw_num = prompt_user("  Shot number", str(next_num))
    try:
        shot_num = int(raw_num)
    except ValueError:
        shot_num = next_num

    action = prompt_user("  [e]dit JSON / [u]se as-is / [a]bort", "u").lower()
    if action.startswith("a"):
        print(c(YELLOW, "  Aborted."))
        return
    if action.startswith("e"):
        raw_edited = edit_in_editor(json.dumps(proposed, indent=2))
        try:
            proposed = json.loads(raw_edited)
        except json.JSONDecodeError as e:
            print(c(RED, f"  Invalid JSON: {e} — using original."))

    fm       = _shot_fm_from_dict(proposed, shot_num)
    out_path = _write_shot_from_fm(fm)
    update_project_table()

    print()
    print(c(GREEN, f"  Created: {out_path.name}"))
    print(c(DIM,   f"  Shot {shot_num} — {fm['scene']}"))


def create_shot_sequence(claude_client: anthropic.Anthropic) -> None:
    """Claude-assisted multi-shot sequence creator."""
    print()
    print(hr("═"))
    print(c(BOLD, "  NEW SHOT SEQUENCE"))
    print(hr("═"))
    print(c(DIM,  "  Describe a sequence. Claude will propose multiple shot notes."))
    print()

    description = prompt_user("  Sequence description")
    if not description:
        print(c(YELLOW, "  No description entered. Aborting."))
        return

    raw_count = prompt_user("  Number of shots", "3")
    try:
        n_shots = max(1, int(raw_count))
    except ValueError:
        n_shots = 3

    next_num = _next_shot_number()

    print()
    print(c(BOLD, f"  Generating {n_shots}-shot sequence via Claude…"))

    user_msg = (
        f"Project: {PROJECT_NAME}\n"
        f"Visual style: {DEFAULT_STYLE}\n"
        f"Default camera distance: {DEFAULT_DISTANCE}\n\n"
        f"Sequence description:\n{description}\n\n"
        f"Output exactly {n_shots} shot(s) as a JSON array."
    )

    try:
        msg = claude_client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=1024,
            system=_NEW_SEQUENCE_SYSTEM,
            messages=[{"role": "user", "content": user_msg}],
        )
        proposed_list = json.loads(_strip_fences(msg.content[0].text))
        if not isinstance(proposed_list, list):
            proposed_list = [proposed_list]
    except Exception as e:
        print(c(RED, f"  Claude error: {e}"))
        return

    print()
    print(c(BOLD, f"  PROPOSED SEQUENCE ({len(proposed_list)} shot(s)):"))

    created: list[Path] = []

    for idx, proposed in enumerate(proposed_list):
        shot_num = next_num + idx
        print()
        print(hr("─"))
        print(c(BOLD, f"  Shot {shot_num}  ({idx + 1}/{len(proposed_list)}):"))
        print()
        print(json.dumps(proposed, indent=2))
        print()

        raw_num = prompt_user("  Shot number", str(shot_num))
        try:
            shot_num = int(raw_num)
        except ValueError:
            pass

        action = prompt_user("  [e]dit JSON / [u]se as-is / [s]kip / [a]bort all", "u").lower()
        if action.startswith("a"):
            print(c(YELLOW, "  Aborted remaining shots."))
            break
        if action.startswith("s"):
            print(c(YELLOW, f"  Shot {shot_num} skipped."))
            continue
        if action.startswith("e"):
            raw_edited = edit_in_editor(json.dumps(proposed, indent=2))
            try:
                proposed = json.loads(raw_edited)
            except json.JSONDecodeError as e:
                print(c(RED, f"  Invalid JSON: {e} — using original."))

        fm       = _shot_fm_from_dict(proposed, shot_num)
        out_path = _write_shot_from_fm(fm)
        created.append(out_path)
        print(c(GREEN, f"  Created: {out_path.name}"))

    if created:
        update_project_table()
        print()
        print(c(GREEN, f"  {len(created)} shot(s) created."))


# ── Coverage shot creator ──────────────────────────────────────────────────────

VALID_COVERAGE_ANGLES = ["master", "closeup", "profile", "reverse", "insert", "overhead", "pov"]

_COVERAGE_SYSTEM = """\
You are a shot note assistant for an AI film production pipeline.
Given a parent shot's details and a requested camera angle, output a single JSON coverage shot object.

Output raw JSON only — no markdown fences, no preamble:
{
  "scene": "<same scene slug as parent — same story beat, ALL CAPS>",
  "location": "<same location as parent, unchanged>",
  "time_of_day": "<same as parent, unchanged>",
  "description": "<1–3 sentence visual description for the requested angle. Name the angle explicitly. Describe framing and subject placement.>",
  "characters": ["<same characters as parent>"],
  "continuity_anchor": "<one sentence: what must remain identical to the parent — wardrobe, action state, props, lighting direction, emotional beat>"
}

Rules you must follow exactly:
- The description must name the camera angle/framing explicitly.
- Preserve: location, time_of_day, characters, wardrobe, props, lighting direction, set layout, emotional state, continuity of action.
- Do not invent new events, new props, new wardrobe, new story beats, or new characters.
- Do not describe visual style (grain, palette, expressionism) — style is applied later.
- For insert: describe a specific meaningful object or body detail already visible in the parent shot.
- For reverse: infer the reverse angle from the parent subject/counter-subject relationship.
- For pov: assign the perspective to the specified character explicitly.
- continuity_anchor must be concrete and specific, not generic.
"""


def create_coverage_shot(claude_client: anthropic.Anthropic) -> None:
    """
    Interactive coverage workflow: pick a parent still, pick an angle,
    describe the shot, Claude proposes a note, then immediately runs generation.
    Coverage shots are numbered as decimals: Shot 8 → 8.1, 8.2, etc.
    """
    print()
    print(hr("═"))
    print(c(BOLD, "  COVERAGE"))
    print(hr("═"))
    print(c(DIM, "  Same beat, different angle. Coverage shots are numbered 8.1, 8.2, etc."))
    print()

    # ── 1. List approved stills ───────────────────────────────────────────────
    stills = sorted(APPROVED_STILLS_DIR.glob("*.png"))
    if not stills:
        print(c(YELLOW, "  No approved stills found."))
        return

    # Build lookup: still filename → matching shot note
    still_to_note: dict[str, Path] = {}
    for p in SHOTS_DIR.glob("shot_*.md"):
        fm_tmp, _ = parse_note(p)
        s = str(fm_tmp.get("approved_still", "")).strip()
        if s:
            still_to_note[Path(s).name] = p

    for i, still in enumerate(stills, 1):
        note_path = still_to_note.get(still.name)
        note_tag  = c(DIM, f"  → {note_path.stem}") if note_path else c(YELLOW, "  (no note)")
        print(f"    {c(CYAN, str(i).rjust(3))}  {still.name}{note_tag}")
    print()

    # ── 2. Pick parent still ──────────────────────────────────────────────────
    idx_map = {str(i): still for i, still in enumerate(stills, 1)}
    while True:
        raw = prompt_user(f"  Still to create coverage for (1–{len(stills)})").strip()
        if raw in idx_map:
            chosen_still = idx_map[raw]
            break
        print(c(YELLOW, f"  Enter a number from 1 to {len(stills)}."))

    note_path = still_to_note.get(chosen_still.name)
    if note_path:
        parent_fm   = parse_note(note_path)[0]
        parent_path = note_path
    else:
        print(c(YELLOW, f"  No shot note found for {chosen_still.name} — proceeding with minimal context."))
        parent_fm   = default_shot_fm()
        parent_fm["approved_still"] = str(chosen_still)
        parent_path = chosen_still

    parent_num  = parent_fm.get("shot_number") or chosen_still.stem
    parent_stem = note_path.stem if note_path else chosen_still.stem

    # ── 3. Show parent details ────────────────────────────────────────────────
    print()
    print(c(BOLD, f"  PARENT: Shot {parent_num} — {parent_fm.get('scene', '')}"))
    print(c(DIM,  f"  Location    : {parent_fm.get('location', '')}"))
    print(c(DIM,  f"  Time of day : {parent_fm.get('time_of_day', '')}"))
    print(c(DIM,  f"  Description : {parent_fm.get('description', '')[:120]}"))
    chars = parent_fm.get("characters") or []
    if chars:
        print(c(DIM, f"  Characters  : {', '.join(chars)}"))
    print(c(DIM, f"  Still       : {chosen_still.name}"))
    print()

    # ── 4. Pick angle ─────────────────────────────────────────────────────────
    angle_list = " / ".join(VALID_COVERAGE_ANGLES)
    angle: str = ""
    while True:
        raw_angle = prompt_user(f"  Angle ({angle_list})").strip().lower()
        if raw_angle in VALID_COVERAGE_ANGLES:
            angle = raw_angle
            break
        print(c(YELLOW, f"  '{raw_angle}' is not a valid angle. Choose from: {angle_list}"))

    # ── 5. Visual description from director ──────────────────────────────────
    print()
    visual_desc = prompt_user(
        f"  What does this {angle} shot look like? (describe framing, subject, action)"
    ).strip()

    # ── 6. Clarifying questions for ambiguous angles ──────────────────────────
    clarification: str = ""
    if angle == "insert" and not parent_fm.get("description"):
        clarification = prompt_user("  What object or detail?").strip()
    elif angle == "reverse" and len(chars) < 2 and not parent_fm.get("description", "").strip():
        clarification = prompt_user("  What is the reverse angle looking toward?").strip()
    elif angle == "pov":
        if len(chars) > 1:
            clarification = prompt_user(f"  Whose POV? ({' / '.join(chars)})").strip()
        elif len(chars) == 1:
            clarification = chars[0]

    # ── 7. Compute decimal shot number ───────────────────────────────────────
    shot_num = _next_coverage_shot_number(parent_num)
    print(c(DIM, f"  Coverage shot number: {shot_num}"))

    # ── 8. Call Claude to generate note JSON ─────────────────────────────────
    print()
    print(c(BOLD, "  Generating coverage note via Claude…"))

    coverage_group = re.sub(r"[^a-z0-9]+", "_", str(parent_fm.get("scene", parent_stem)).lower()).strip("_")[:30]

    user_msg_parts = [
        f"Project: {PROJECT_NAME}",
        f"Parent shot: Shot {parent_num} — {parent_fm.get('scene', '')}",
        f"Location: {parent_fm.get('location', '')}",
        f"Time of day: {parent_fm.get('time_of_day', '')}",
        f"Description: {parent_fm.get('description', '')}",
        f"Characters: {', '.join(chars) if chars else 'none'}",
        f"\nRequested coverage angle: {angle}",
        f"Director's visual description: {visual_desc}",
    ]
    if clarification:
        user_msg_parts.append(f"Additional direction: {clarification}")
    approved_prompt = str(parent_fm.get("approved_prompt", "")).strip()
    if approved_prompt:
        user_msg_parts.append(f"\nParent generation prompt (continuity reference):\n{approved_prompt[:400]}")
    user_msg_parts.append(f"\nApproved still: {chosen_still.name}")
    user_msg_parts.append("\nOutput the coverage shot JSON.")

    try:
        msg = claude_client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=512,
            system=_COVERAGE_SYSTEM,
            messages=[{"role": "user", "content": "\n".join(user_msg_parts)}],
        )
        proposed = json.loads(_strip_fences(msg.content[0].text))
    except Exception as e:
        print(c(RED, f"  Claude error: {e}"))
        return

    # ── 9. Review / edit ──────────────────────────────────────────────────────
    print()
    print(c(BOLD, "  PROPOSED COVERAGE SHOT:"))
    print()
    print(json.dumps(proposed, indent=2))
    print()

    action = prompt_user("  [e]dit JSON / [u]se as-is / [a]bort", "u").lower()
    if action.startswith("a"):
        print(c(YELLOW, "  Aborted."))
        return
    if action.startswith("e"):
        raw_edited = edit_in_editor(json.dumps(proposed, indent=2))
        try:
            proposed = json.loads(raw_edited)
        except json.JSONDecodeError as e:
            print(c(RED, f"  Invalid JSON: {e} — using original."))

    # ── 10. Confirm ───────────────────────────────────────────────────────────
    print()
    print(c(BOLD, f"  Create Shot {shot_num} — {angle.upper()} coverage of Shot {parent_num}?"))
    print(c(DIM,  f"  {proposed.get('scene', '')}"))
    print(c(DIM,  f"  Continuity: {proposed.get('continuity_anchor', '')}"))
    print()
    if not ask_yn("  Confirm?"):
        print(c(YELLOW, "  Cancelled."))
        return

    # ── 11. Build and write note ──────────────────────────────────────────────
    fm = _shot_fm_from_dict(proposed, shot_num)
    fm["coverage_parent"]   = parent_stem
    fm["coverage_role"]     = angle
    fm["coverage_group"]    = coverage_group
    fm["continuity_anchor"] = proposed.get("continuity_anchor", "")

    angle_slug = re.sub(r"[^a-z0-9]+", "_", angle)
    scene_slug = re.sub(r"[^a-z0-9]+", "_", str(proposed.get("scene", angle)).lower()).strip("_")[:22]
    num_str    = _format_shot_num(shot_num)
    filename   = f"shot_{num_str}_{scene_slug}_{angle_slug}.md"
    out_path   = SHOTS_DIR / filename
    if out_path.exists():
        from datetime import datetime
        ts       = datetime.now().strftime("%H%M%S")
        filename = filename.replace(".md", f"_{ts}.md")
        out_path = SHOTS_DIR / filename

    chars_in   = fm.get("characters") or []
    char_links = "".join(f" | [[{ch}]]" for ch in chars_in)

    # Include parent still and character reference images in Shot References
    ref_section = f"[[{parent_stem}]]\n"
    for ch_name in chars_in:
        ref_img = get_character_reference_image(ch_name)
        if ref_img:
            ref_section += f"[[{ref_img.name}]]\n"

    body = (
        f"[[{PROJECT_NAME}]]{char_links}\n\n"
        f"## Coverage\n\n"
        f"Parent: [[{parent_stem}]]\n"
        f"Role: {angle}\n"
        f"Continuity: {fm['continuity_anchor']}\n\n"
        f"## Shot References\n\n"
        f"{ref_section}\n"
        f"## Director Notes\n\n"
        f"This is coverage of [[{parent_stem}]]. Same moment, same continuity, new angle only.\n"
    )

    write_note(out_path, fm, body)
    update_project_table()

    print()
    print(c(GREEN, f"  ✓ Shot {shot_num} written: {out_path.name}"))
    print()

    # ── 12. Generate immediately ──────────────────────────────────────────────
    if ask_yn("  Generate now?", default=True):
        process_shot(out_path, claude_client)


# ── Main ───────────────────────────────────────────────────────────────────────
def _run_generate(claude_client: anthropic.Anthropic) -> None:
    """Process all ungenerated shots."""
    ungenerated = find_ungenerated_shots()
    if not ungenerated:
        print(c(GREEN, "\n  No ungenerated shots. All caught up!"))
        return

    print(c(BOLD, f"\n  Found {len(ungenerated)} ungenerated shot(s):"))
    for p in ungenerated:
        fm, _    = parse_note(p)
        chars    = fm.get("characters") or []
        char_tag = f"  [{', '.join(chars)}]" if chars else ""
        print(
            f"    {c(CYAN, str(fm.get('shot_number', '?')))}  "
            f"{str(fm.get('scene', '?')):<38}  "
            f"{c(DIM, p.name)}"
            f"{c(MAGENTA, char_tag)}"
        )

    print()
    if not ask_yn(f"  Process {len(ungenerated)} shot(s)?"):
        return

    approved_count = 0
    total          = len(ungenerated)

    for i, shot_path in enumerate(ungenerated):
        ok = process_shot(shot_path, claude_client)
        if ok:
            approved_count += 1
        if i + 1 < total:
            print()
            if not ask_yn(c(BOLD, "  Continue to next shot?"), default=True):
                break

    print()
    print(hr("═"))
    print(c(BOLD + GREEN, f"  Session complete. {approved_count}/{total} shot(s) approved."))
    print(hr("═"))
    print()


def _require_fal(env_path: Path) -> bool:
    """Ensure FAL_KEY is set. Returns True if available."""
    fal_key = os.environ.get("FAL_KEY") or os.environ.get("FAL_API_KEY")
    if not fal_key:
        print(c(RED, f"  ERROR: FAL_KEY not set. Add it to {env_path}"))
        return False
    os.environ["FAL_KEY"] = fal_key
    return True


def _require_elevenlabs(env_path: Path) -> bool:
    """Ensure ELEVENLABS_API_KEY is set. Returns True if available."""
    el_key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not el_key:
        print(c(RED, f"  ERROR: ELEVENLABS_API_KEY not set. Add it to {env_path}"))
        return False
    return True


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0].startswith("-"):
        print(c(RED, "Usage: python3 director.py <ProjectName>"))
        sys.exit(1)

    project_name = args[0]

    _configure(project_name)

    env_path = VAULT_ROOT / ".env"
    load_dotenv(env_path if env_path.exists() else None)

    ensure_dirs()

    # ── API keys ──────────────────────────────────────────────────────────────
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
    if not anthropic_key:
        print(c(RED, f"ERROR: ANTHROPIC_API_KEY not set. Add it to {env_path}"))
        sys.exit(1)
    claude_client = anthropic.Anthropic(api_key=anthropic_key)

    # ── Start menu ────────────────────────────────────────────────────────────
    ungenerated = find_ungenerated_shots()
    unanimate   = [
        p for p in SHOTS_DIR.glob("shot_*.md")
        if parse_note(p)[0].get("animation_status") != "animated"
        and parse_note(p)[0].get("approved") is True
        and not parse_note(p)[0].get("canonical_reference")
    ]

    print()
    print(c(BOLD + BLUE, "  ██████  DIRECTOR  ██████"))
    print(c(DIM,         f"  {project_name}"))
    print()

    menu_items = [
        ("g", "Generate shots",      f"{len(ungenerated)} pending" if ungenerated else "all caught up"),
        ("n", "New shot",             "manual entry"),
        ("t", "New shot from text",   "Claude-assisted"),
        ("s", "New sequence",         "Claude-assisted multi-shot"),
        ("c", "Coverage",             "new angle on existing shot"),
        ("a", "Animate",              f"{len(unanimate)} ready" if unanimate else "none ready"),
        ("p", "Props",                "generate prop reference image"),
        ("d", "Dialogue",             "generate audio line"),
        ("l", "Lip Sync",             f"{len(_find_lipsync_shots())} ready" if _find_lipsync_shots() else "none ready"),
    ]

    for key, label, hint in menu_items:
        print(f"    {c(CYAN, f'[{key}]')}  {label:<28}{c(DIM, hint)}")

    print()
    valid_keys = {item[0] for item in menu_items}
    while True:
        choice = prompt_user("  Choose", "g").strip().lower()
        if choice in valid_keys:
            break
        print(c(YELLOW, f"  Enter one of: {', '.join(sorted(valid_keys))}"))

    print()

    if choice == "g":
        if not _require_fal(env_path):
            return
        _run_generate(claude_client)

    elif choice == "n":
        create_new_shot()

    elif choice == "t":
        create_shot_from_text(claude_client)

    elif choice == "s":
        create_shot_sequence(claude_client)

    elif choice == "c":
        create_coverage_shot(claude_client)

    elif choice == "a":
        if not _require_fal(env_path):
            return
        animate_shots(claude_client)

    elif choice == "p":
        if not _require_fal(env_path):
            return
        prop_name = prompt_user("  Which prop? (enter name)").strip()
        if prop_name:
            process_prop_sheet(prop_name, claude_client)

    elif choice == "d":
        if not _require_elevenlabs(env_path):
            return
        process_dialogue()

    elif choice == "l":
        if not _require_fal(env_path):
            return
        process_lipsync_shots()


if __name__ == "__main__":
    main()
