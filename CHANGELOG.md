# Changelog

All notable changes to **`ncrush`** (`SKILL.md`) will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [1.0.0] - 2026-12-18

### Added
- **Initial Transferable Agent Skill Release (`SKILL.md`)**:
  - Codified the zero-dependency rounded box-drawing TUI/CLI architecture shared by `mdamn`, `dockver`, and `nbom` (East-Asian-aware `vis_len`, `truncate_ansi`, `pad_cell`, `render_junction_line`, `render_grid_row`, `render_full_span_row`, L0→L1→L2 drill-down, and L2 checkpoints).
  - Added automatic light/dark terminal adaptation via live OSC 11 background luminance queries (`\033]11;?\007` on `stderr`/`/dev/tty`, 120ms max) + `COLORFGBG` fallback and native default foreground (`\033[39m`) — zero theme selector required.
  - Specified and implemented the subtle border-toned breathing `⬡`/`⬢` bottom-right signature (`╰────⬡─╯`) driven by the `nhex.c` sigmoid curve (dark: `rgb 28..78`; light: `rgb 232..168`) using surgical 1-cell `\033[row;colH` updates inside `read_key_pulsed()`.
  - Standardized folder ergonomics (`..` back row at index `0` of L1 folders, `b` back hotkey, `a` all view/action) and a mandatory 6-point verification checklist.
