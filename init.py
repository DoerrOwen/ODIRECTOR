#!/usr/bin/env python3
"""
init.py — Create a new ODIRECTOR project vault.

Usage:
  python3 init.py <ProjectName>

Creates the project folder structure inside your vault root and copies
bible_template.md as bible.md ready to configure.

Vault root is read from the ODIRECTOR_VAULT environment variable.
Default: ~/Documents/ODSIDIAN
"""

import os
import shutil
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

FOLDERS = [
    "Shot Prompts",
    "Characters",
    "Props",
    "Approved Stills",
    "Rejected Stills",
    "Animated Clips",
    "Rejected Clips",
    "Final Frames",
    "Reference Images",
    "Story Documents",
    "Voiceovers/Approved",
    "Voiceovers/Rejected",
]

def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python3 init.py <ProjectName>")
        sys.exit(1)

    project_name = sys.argv[1].strip()
    vault_base = Path(os.environ.get("ODIRECTOR_VAULT", "~/Documents/ODSIDIAN")).expanduser()
    project_dir = vault_base / project_name

    if project_dir.exists():
        print(f"ERROR: Directory already exists: {project_dir}")
        sys.exit(1)

    print(f"\n  Creating project: {project_name}")
    print(f"  Location:         {project_dir}\n")

    project_dir.mkdir(parents=True)
    for folder in FOLDERS:
        (project_dir / folder).mkdir(parents=True, exist_ok=True)
        print(f"  + {folder}/")

    # Copy bible template
    template = Path(__file__).parent / "vault_template" / "bible_template.md"
    dest = project_dir / "bible.md"
    if template.exists():
        shutil.copy(template, dest)
        print(f"  + bible.md  (from template — configure before running director.py)")
    else:
        dest.write_text("---\n# Configure your project here.\n---\n\n## Generation Prompt\n\n## Revision Prompt\n\n## Character Prompt\n")
        print(f"  + bible.md  (blank — fill in before running director.py)")

    # Create .env placeholder
    env_file = project_dir / ".env"
    env_file.write_text(
        "FAL_KEY=\n"
        "ANTHROPIC_API_KEY=\n"
        "ELEVENLABS_API_KEY=\n"
    )
    print(f"  + .env      (add your API keys)")

    print(f"""
  Done. Next steps:

  1. Open {vault_base} as an Obsidian vault
  2. Fill in {project_name}/bible.md  (models, style, prompts)
  3. Add API keys to {project_name}/.env
  4. Run: python3 director.py {project_name!r}
""")

if __name__ == "__main__":
    main()
