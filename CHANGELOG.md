# Changelog

All notable changes to **`ncrush`** (`SKILL.md`) will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [1.5.2] - 2026-12-28

### Changed
- **Clean Bottom Border (`╰─────────⬡─╯`)**: Removed the bottom-left border Braille heartbeat (`ncrush_braille()`, `find_ncrush_braille()`, `braille_pos` in `read_key_pulsed()`, and the bottom-left splice in `render_junction_line()`), restoring the single bottom-right border-toned breathing `⬡`/`⬢` signature. Live blocking Braille progress spinners (`run_with_spinner`) remain unchanged.

---

## [1.5.1] - 2026-12-25

### Changed
- **Fully Dynamic Full-Width Layout (Zero Pre-Config Caps)**: Removed the hardcoded upper width cap from `compute_layout()` (`max_outer=None` by default) and `examples/nls.py` (`v1.2.0`, removed `130`-column ceiling) so every `ncrush` box scales smoothly across the full terminal width with symmetric 2-space margins on any viewport size.

---

## [1.5.0] - 2026-12-20

### Added
- **Root Symmetric Bottom Border (`╰─⠋───────⬡─╯`)**:
  - Added `ncrush_braille()` and `find_ncrush_braille()` to permanently anchor a subtle, border-toned Braille heartbeat (`⠋..⠏`, ~8 fps interactive / dim static `⠋` in static mode) at bottom-left `chars[1]` (`+1` from `╰`), symmetrically paired with the bottom-right `⬡`/`⬢` signature at `chars[-2]` (`-1` from `╯`).
  - Upgraded `render_junction_line(..., sig=True)` and `read_key_pulsed(..., marker_pos=..., braille_pos=...)` to render and pulse both mirrored border signatures atomically with zero flicker, zero threads, 256-color `Terminal.app` fallback, and `+-⠋---⬡-+` ASCII support under `WIDE_AMBIGUOUS`.

---

## [1.4.0] - 2026-12-20

### Added & Fixed
- **Unix / Emacs / `less` / Vim Canonical Navigation & `Ctrl+L` Recenter**:
  - Upgraded `_parse_key_from_fd()` to decode `HOME`, `END`, `ALT_V` (`\x1bv`), `CTRL_B`, `CTRL_D`, `CTRL_F`, `CTRL_L`, `CTRL_N`, `CTRL_P`, `CTRL_U`, and `CTRL_V`.
  - Added `recenter_scroll(sel_line, total_lines, avail_h, cycle_step)` implementing Emacs `Ctrl+L` recenter-top-bottom (`center → top → bottom` on repeated taps) paired with full screen redraw (`\033[2J\033[H`).
  - Standardized viewport-aware full-page (`v`/`Ctrl+V`/`Ctrl+F`/`PgDn` and `V`/`Alt+V`/`Ctrl+B`/`PgUp`), half-page (`Ctrl+D`/`Ctrl+U`), top/bottom (`g`/`Home`/`<`, `G`/`End`/`>`), line movement (`Ctrl+N`/`Ctrl+P`), and `?` boxed keymap help overlay across the `ncrush` fleet.
- **Border-Suffix Guard in `find_ncrush_marker()`**: Constrained marker detection strictly to trailing box border signatures (`─⬡─╯`, `─⬢─╯`, `-⬡-+`, `-⬢-+`) so `⬡`/`⬢` glyphs inside table rows or footer legends are never accidentally pulsed.
- **Fleet Showcase**: Added [`nnuva`](https://github.com/hu5h55/nnuva) to `README.md`.

---

## [1.3.0] - 2026-12-19

### Added
- **Letter-Key Dual-Pane Example (`examples/nmc2.py` v1.0.0)**: Added zero-dependency `nmc2` file manager with intuitive letter hotkeys (`v`/`e`/`c`/`m`/`n`/`d`/`a`/`x`/`/`), `Space` multi-select with auto-advance, bottom `ncrush` confirmation/edit checkpoints, and live Braille batch progress.

### Changed
- **Audit-Grade `nclear` (VISIBILITY) Documentation Across All Runnable Examples**:
  - Upgraded `examples/nls.py` (`v1.0.0` → `v1.1.0`), `examples/nmc.py` (`v0.1.0` → `v0.2.0`), and `examples/nmc2.py` (`v1.0.0`) to 100% `nclear` VISIBILITY contracts with pinned `# SPDX-License-Identifier: MIT` headers, Security & Trust Boundaries, full 7-tag `Input` (`Parameters` + `External Sources`) → `Objective` → `Output` (`Return` + `Side Effects`) → `Example Output` on all 59 top-level functions and all 105 class methods, numbered `# Step N:` walkthroughs in long routines, and inline rationale comments on every broad exception catch.
  - Verified 100% AST logic equivalence across all 3 examples (zero behavioral changes).

---

## [1.2.0] - 2026-12-18

### Added & Fixed
- **Default `compute_layout()` Included in Reference Core**: Added a reusable fixed + proportional-flex `compute_layout(term_cols, col_specs=...)` helper directly into Section 4 so the drop-in core is 100% self-contained and immediately testable against the verification checklist.
- **Explicit Junction Semantics & Examples**: Renamed `render_junction_line` parameters from `left_widths, right_widths` to `top_widths, bot_widths` (clearly mapping above -> `┴`, below -> `┬`) and added 4 canonical call examples (top border, banner->grid, grid->footer, signed bottom border).
- **Standardized 2-Cell Selection Gutter (`row_prefix`)**: Added `row_prefix(selected)` (`❯ ` vs `'  '`) so selected and unselected names stay strictly flush in column 0.
- **256-Color Grayscale Pulse Fallback (macOS `Terminal.app` Safe)**: Added `supports_truecolor()` (returning `False` on `Apple_Terminal` and non-truecolor TTYs); `ncrush_sig()` now falls back cleanly from 24-bit `38;2;v;v;v` to the 256-color grayscale cube (`38;5;234..239` dark = exact `rgb 28..78`; `38;5;254..248` light = `rgb 228..168`).
- **CJK Ambiguous-Width Support (`NCRUSH_WIDE_AMBIGUOUS=1` / `set_wide_ambiguous`)**: Documented `eaw=N` (`⬡`, `⬢`, `❯`, `▸`, `▾`, `░`, Braille `⠋..⠏`) vs `eaw=A` (`╭─│├┤┬┴┼■●○·█`) widths and added an automatic 1-cell ASCII box-chrome fallback (`+-|#.`) + 2-cell `'A'` content counting for CJK double-width-ambiguous terminals (iTerm2/PuTTY).
- **`tmux` & GNU `screen` OSC 11 Handling + `NCRUSH_THEME` Override**: Added instant `NCRUSH_THEME=light|dark` env override, skipped bare OSC 11 under GNU `screen` (`STY`) to eliminate 120ms stalls, and capped OSC 11 waits to 40ms under `tmux` (`TMUX`) before falling back to `COLORFGBG`.

---

## [1.1.0] - 2026-12-18

### Added
- **Standard Live Braille Progress Spinner (`SPINNER_FRAMES` + `run_with_spinner()`)**:
  - Codified the 10-frame 1-cell Braille spinner (`⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏`) at 80ms cadence (~12.5 fps) paired with a compact 10-cell percentage bar (`██████░░░░  62%`, gracefully collapsing to numeric `%` below 72 cols) and live active phase/target indicator (`· apt, docker`, `· OSV.dev batch 2/4`, `· SMART /dev/sdd`) as a core `ncrush` design pillar, replacing static busy banners and legacy ASCII `|/-\` spinners.
  - Added drop-in zero-dependency `run_with_spinner(label, fn, ..., color=None, clear_screen=False, enabled=True, progress=False)` using `threading.Thread` and thread-safe `on_progress(pct=..., done=..., total=..., detail=...)` injection, ANSI-aware truncation to prevent line wrap, clean `\033[2K\r\033[?25h` teardown on CLI startup, flicker-free `\033[2;1H\033[2K` updates inside alt-screen TUIs, and automatic pass-through when stdout is not a TTY.
  - Expanded the mandatory verification checklist from 6 to 7 items to enforce live Braille progress feedback across all `ncrush` tools.

---

## [1.0.0] - 2026-12-18

### Added
- **Initial Transferable Agent Skill Release (`SKILL.md`)**:
  - Codified the zero-dependency rounded box-drawing TUI/CLI architecture shared by `mdamn`, `dockver`, and `nbom` (East-Asian-aware `vis_len`, `truncate_ansi`, `pad_cell`, `render_junction_line`, `render_grid_row`, `render_full_span_row`, L0→L1→L2 drill-down, and L2 checkpoints).
  - Added automatic light/dark terminal adaptation via live OSC 11 background luminance queries (`\033]11;?\007` on `stderr`/`/dev/tty`, 120ms max) + `COLORFGBG` fallback and native default foreground (`\033[39m`) — zero theme selector required.
  - Specified and implemented the subtle border-toned breathing `⬡`/`⬢` bottom-right signature (`╰────⬡─╯`) driven by the `nhex.c` sigmoid curve (dark: `rgb 28..78`; light: `rgb 232..168`) using surgical 1-cell `\033[row;colH` updates inside `read_key_pulsed()`.
  - Standardized folder ergonomics (`..` back row at index `0` of L1 folders, `b` back hotkey, `a` all view/action) and a mandatory 6-point verification checklist.
