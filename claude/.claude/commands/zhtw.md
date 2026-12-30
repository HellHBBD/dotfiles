---
description: Check or correct Taiwan Traditional Chinese wording, terminology, translationese, or Simplified Chinese with the zhtw MCP server.
---

Request: $ARGUMENTS

Use `mcp__zhtw__zhtw`. It returns text and never saves. Keep the user's names, quotations, domain terms, and intent; findings are suggestions.

- **Review:** `fix_mode: none`, `profile: base`, `output: full`, and a matching `content_type` (`markdown` for notes).
- **Correct:** `lexical_safe` by default, `lexical_contextual` for a broader pass, `orthographic` for punctuation and spacing only.
- Keep `verify` off. External translation is disabled on purpose.
- Input is limited to 256 KiB. Split longer text at sections and say that consistency across parts was not checked.

Behavior to watch for:

- Simplified Chinese is converted even with `fix_mode: none`. If `s2t_applied` is true, positions refer to the converted text, so ask for full text instead of applying offsets.
- `accepted` means only that the configured limits passed; check the remaining issues. A failed limit sets `isError` but still returns a valid report.
- Use `glossary.proper_nouns` to protect a name. `ignore_terms` only lowers its severity.
- `output: summary` omits the corrected text. `tabular` cannot be combined with `detect_style`, `include_telemetry`, or `include_stats`.
- `fix_output: patch` is tab-separated with UTF-8 byte offsets, not a Git patch. Prefer `full`.

Save only if the user asked for it. Then recheck the saved text once with `fix_mode: none`, and report what remains instead of repeating until it is clean. For HackMD notes, follow the `hackmd` command to sync and push.
