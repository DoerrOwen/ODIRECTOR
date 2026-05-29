# ODIRECTOR

An AI film production pipeline for Obsidian. Generate stills, animate shots, record dialogue, and manage a complete production from a terminal — with Claude as co-director.

---

## What it is

`director.py` is a Python terminal script that turns an Obsidian vault into a film production workspace. Each shot lives as a Markdown note with a JSON frontmatter block describing the prompt, generation history, animation prompt, dialogue, and status. The pipeline reads those notes, generates images via [fal.ai](https://fal.ai), animates approved stills with Kling, records dialogue via ElevenLabs, and writes everything back into the vault.

Claude Code + the `/director` skill acts as a writing partner — drafting shot prompts from script descriptions, creating character reference sheets, troubleshooting generations, and updating shot files without you leaving the editor.

---

## Requirements

- Python 3.11+
- [Obsidian](https://obsidian.md) (for viewing/editing the vault)
- API keys for:
  - [fal.ai](https://fal.ai) — image and video generation
  - [Anthropic](https://console.anthropic.com) — Claude (prompt writing, animation prompts)
  - [ElevenLabs](https://elevenlabs.io) — dialogue/voiceover (optional)
- Claude Code CLI

Install Python dependencies:
```bash
pip install fal-client anthropic pyyaml python-dotenv
```

---

## Setup

### 1. Clone into your Obsidian vault

Clone this repository directly into your Obsidian vault folder. ODIRECTOR lives alongside your projects inside the vault:

```bash
cd ~/Documents/MyVault
git clone https://github.com/yourusername/ODIRECTOR
```

Open `~/Documents/MyVault` as your vault in Obsidian. Set `ODIRECTOR_VAULT` to point to it:

```bash
export ODIRECTOR_VAULT=~/Documents/MyVault
```

Or add it to your shell profile to make it permanent.

### 2. Create your project

Run `init.py` from inside the cloned repo to scaffold a new project:

```bash
cd ODIRECTOR
python3 init.py "My Project"
```

This creates `My Project/` inside your vault with all required folders, a `bible.md` ready to configure, and a `.env` placeholder for your API keys.

### 2. Configure `bible.md`

Copy `vault_template/bible_template.md` into your project folder as `bible.md`. Fill in:

- **fal models** — which fal.ai endpoints to use for T2I, I2I, and animation
- **style** — your project's visual style string (injected into every generation)
- **color_palette** — hex values used across all shots
- **Generation Prompt / Revision Prompt / Character Prompt** — Claude system prompts for your project's tone and world

### 3. Set environment variables

Create a `.env` file in your project directory (never committed):

```env
FAL_KEY=your_fal_api_key
ANTHROPIC_API_KEY=your_anthropic_key
ELEVENLABS_API_KEY=your_elevenlabs_key   # optional
```

If your vault is not at `~/Documents/ODSIDIAN`, set:

```env
ODIRECTOR_VAULT=/path/to/your/vault/parent
```

Or export it in your shell:

```bash
export ODIRECTOR_VAULT=~/Documents/MyVault
```

---

## Running the pipeline

```bash
# Process all ungenerated shots in your project
python3 director.py MyProject

# Create a new shot note interactively
python3 director.py MyProject new

# Claude-assisted single shot from a plain-text description
python3 director.py MyProject new --from-text

# Claude-assisted multi-shot sequence from a scene description
python3 director.py MyProject new --sequence

# Animate approved stills (image-to-video)
python3 director.py MyProject animate
```

---

## Shot note format

Each shot is a `.md` file in `Shot Prompts/` with JSON frontmatter:

```markdown
---
{
  "shot_number": 1,
  "scene": "EXT. LOCATION — DESCRIPTION",
  "location": "specific location detail",
  "time_of_day": "dawn / day / dusk / night",
  "description": "What happens in this shot.",
  "characters": ["CharacterName"],
  "status": "ungenerated",
  "approved": false,
  "canonical_reference": false,
  "prompt": {
    "scene": "...",
    "subjects": ["..."],
    "style": "...",
    "lighting": "...",
    "mood": "...",
    "composition": "...",
    "camera": { "angle": "", "distance": "medium", "lens": "" }
  },
  "animation_prompt": "...",
  "dialogue_line": "",
  "dialogue_character": ""
}
---
[[ProjectName]] | [[CharacterName]] | [[Approved Stills]]

## Shot References

[[character_reference.png]]

## Director Notes

Notes for this shot that inform generation.
```

**Key fields:**
- `status: "ungenerated"` — queued for generation
- `canonical_reference: true` — character/prop reference sheet (excluded from animation)
- `reference_image` — path to an image uploaded as a style reference during generation
- `animation_prompt` — text sent to Kling for animation
- `dialogue_line` / `dialogue_character` — for ElevenLabs voiceover
- `## Shot References` — image files linked here are uploaded as reference images during generation

---

## Modes

The pipeline detects the right generation mode from the shot's state:

| Mode | When | What it does |
|------|------|-------------|
| **1 — Text to image** | No reference images in Shot References | Generates from prompt text only |
| **2 — Image to image** | Image files in `## Shot References` | Uploads references, generates with style matching |
| **3 — Character sheet** | `sheet_type: "character_reference"` in frontmatter | Uses character-optimised system prompt |

---

## Claude Code integration

Install the `/director` skill (see `skill/director.md`) to give Claude Code context about your production pipeline. Once installed, Claude can:

- Draft shot prompts from script descriptions
- Create new shot files directly in your vault
- Troubleshoot failed generations
- Write animation prompts
- Update frontmatter fields across shots

See `skill/director.md` for installation instructions.

---

## Obsidian graph

Shot notes link to each other and to character nodes using Obsidian's `[[wiki-link]]` format. The pipeline maintains these links automatically. The graph view gives a bird's-eye view of your production: which characters appear in which shots, which shots are approved, which are pending.

---

## License

MIT
