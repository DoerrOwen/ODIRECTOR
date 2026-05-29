---
# ── Models ──────────────────────────────────────────────────────────────────────
# Image generation (text-to-image)
fal_model_t2i: "fal-ai/flux-pro/v1.1-ultra"

# Image-to-image (style/reference generation)
fal_model_i2i: "fal-ai/flux-pro/v1.1-ultra"

# Character reference sheet generation
fal_model_char: "fal-ai/flux-pro/v1.1-ultra"

# Image-to-video (animation)
fal_model_i2v: "fal-ai/kling-video/v3/standard/image-to-video"
fal_model_i2v_final: "fal-ai/kling-video/v3/standard/image-to-video"

# ── Style defaults ───────────────────────────────────────────────────────────────
# These are injected into every generation prompt unless overridden per-shot.
style: "your visual style description here"

color_palette:
  - "#0a0a0a"
  - "#f5f5f5"
  - "#2a2a2a"
  - "#e0e0e0"

# Default camera settings
camera_distance: "medium"
camera_lens: ""

# ── Animation defaults ──────────────────────────────────────────────────────────
default_anim_duration: 5
default_anim_cfg_scale: 0.5
default_anim_negative_prompt: ""
---

## Generation Prompt

<!-- Claude uses this when generating an image prompt from a shot note.
     Describe your world, visual grammar, and tone here. -->

You are a cinematographer and prompt engineer for [PROJECT NAME], a [GENRE] film.

Visual style: [DESCRIBE YOUR VISUAL STYLE]

When writing image generation prompts, always:
- [YOUR STYLE RULES HERE]


## Revision Prompt

<!-- Claude uses this when revising a rejected shot. -->

You are revising an image generation prompt for [PROJECT NAME].
Incorporate the director's rejection notes while preserving the established visual style.


## Character Prompt

<!-- Claude uses this when generating character reference sheets. -->

You are generating a character reference sheet for [PROJECT NAME].
The sheet must establish the character's appearance precisely across all panels.
Strictly black and white. No color.

