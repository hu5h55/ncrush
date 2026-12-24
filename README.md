# `ncrush` ⬡

![Version](https://img.shields.io/badge/version-1.5.1-blue.svg)
![Format](https://img.shields.io/badge/format-Agent%20Skill%20(SKILL.md)-informational.svg)
![License](https://img.shields.io/badge/license-MIT-green.svg)

**`ncrush`** is a portable, single-file AI skill and terminal UI/UX design system for building sleek, zero-dependency interactive TUI/CLI applications.

Drop [`SKILL.md`](./SKILL.md) into any AI assistant (Antigravity, Claude Code, Codex, Cursor, Gemini CLI, or a plain chat prompt) to recreate the exact visual language, progressive drill-down ergonomics, automatic light/dark terminal adaptation, and subtle border-matched breathing `⬡`/`⬢` signature.

---

## Core Features

- **Zero-Dependency Stdlib Engine**: Pure ANSI + Python 3 stdlib (`termios`, `tty`, `select`, `shutil`, `threading`, `unicodedata`, `math`) — no `curses`, `rich`, or `textual` overhead.
- **Automatic Light & Dark Adaptation (No Theme Selector)**: Live OSC 11 terminal background detection (`\033]11;?\007`, `tmux`/`screen`-aware with `NCRUSH_THEME` override + `COLORFGBG` fallback) + native default foreground (`\033[39m`), readable out-of-the-box on both white and dark terminals.
- **Progressive Drill-Down (`L0 → L1 → L2`) & Unix Navigation**: Self-contained `compute_layout()` + rounded box-drawing overview grids (`╭ ╮ ╰ ╯ ├ ┤ ┬ ┴ ┼`), `row_prefix()` 2-cell selection gutter, `..` parent navigation at the top of L1 folder views, `b`/`Esc`/`←` back stepping, viewport-aware Unix paging (`v`/`Ctrl+V`/`Ctrl+F`/`PgDn`, `V`/`Alt+V`/`Ctrl+B`/`PgUp`, `Ctrl+D`/`Ctrl+U`, `g`/`G`/`Home`/`End`, `Ctrl+N`/`Ctrl+P`, `Ctrl+L` Emacs recenter + redraw, `?` keymap overlay), safe L2 confirmation checkpoints, and `NCRUSH_WIDE_AMBIGUOUS=1` ASCII chrome fallback.
- **Live Braille Progress Spinners**: Built-in `run_with_spinner(..., progress=True)` using 10-frame Braille animation (`⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏`) + compact 10-cell percentage bar (`██████░░░░  62%`) + live active phase/target (`· apt, docker` / `· OSV.dev 2/4`) so long scans and audits clearly show progress and never look stalled (zero ANSI noise when piped).
- **Dual TTY / Static Output**: Full interactive TUI in a TTY; crisp static rounded-box output with `-s` / `--static` or when piped.
- **Root Symmetric Bottom Border (`╰─⠋─────⬡─╯`)**: Combines a persistent border-toned Braille heartbeat on the bottom-left (`+1` from `╰`) with the breathing `⬡`/`⬢` signature on the bottom-right (`-1` from `╯`), both pulsing smoothly via one atomic surgical CSI flush (~16 fps, zero full redraws, zero threads) with automatic 256-color grayscale fallback for macOS `Terminal.app`.

---

## Using This Skill

### Antigravity / Agent Skills Discovery
```bash
git clone https://github.com/hu5h55/ncrush.git ~/.gemini/config/skills/ncrush
```

### Project-Local Workspace Skill (`.agents/skills/`)
```bash
git clone https://github.com/hu5h55/ncrush.git .agents/skills/ncrush
```

### Any Other AI / Chat Assistant
Copy [`SKILL.md`](./SKILL.md) directly into your prompt, system instructions, or custom rules file.

---

## Examples

Runnable single-file zero-dependency apps generated directly from [`SKILL.md`](./SKILL.md) live in [`examples/`](./examples):

| Example | Description | Run |
| :--- | :--- | :--- |
| [`examples/nls.py`](./examples/nls.py) | `ncrush`-styled `ls` with L0/L1 directory drill-down (`..` back row), L2 file metadata focus card, hidden-file toggle (`.`), and `-s` static mode | `python3 examples/nls.py [PATH]` |
| [`examples/nmc.py`](./examples/nmc.py) | Midnight Commander-inspired dual-pane terminal file manager with inline viewer (`F3`), editor (`F4`), copy/move/mkdir/delete (`F5–F8`), and `--static` mode | `python3 examples/nmc.py [LEFT] [RIGHT]` |
| [`examples/nmc2.py`](./examples/nmc2.py) | Letter-key dual-pane file manager (`v`/`e`/`c`/`m`/`n`/`d`/`a`/`x`/`/`), `Space` multi-select with auto-advance, bottom `ncrush` confirmation/edit checkpoints & Braille batch progress | `python3 examples/nmc2.py [LEFT] [RIGHT]` |

```text
  nls v1.0.0  │  Overview
  ╭───────────────────────────────────────────────────────────────────────────╮
  │ ~/ncrush                                                                  │
  ├────────────────────────────────┬──────────┬──────────────────┬────────────┤
  │ Name                           │     Size │ Modified         │ Mode       │
  ├────────────────────────────────┼──────────┼──────────────────┼────────────┤
  │   ▸ examples/                  │        - │ 2026-12-18 23:02 │ drwxr-xr-x │
  │     CHANGELOG.md               │     4.2K │ 2026-12-18 22:54 │ -rw-r--r-- │
  │     LICENSE                    │     1.0K │ 2026-12-18 21:25 │ -rw-r--r-- │
  │     README.md                  │     3.3K │ 2026-12-18 22:54 │ -rw-r--r-- │
  │     SKILL.md                   │    31.1K │ 2026-12-18 22:54 │ -rw-r--r-- │
  ├────────────────────────────────┴──────────┴──────────────────┴────────────┤
  │ 5 entries                                                                 │
  │                                                                           │
  ╰─────────────────────────────────────────────────────────────────────────⬡─╯
  ■ 1 dirs  ■ 4 files  39.7K  │  host  23:03:02
```

---

## Tools Built With `ncrush`

| Tool | Purpose |
| :--- | :--- |
| [`mdamn`](https://github.com/hu5h55/mdamn) | Linux `mdadm` RAID & SMART progressive drill-down TUI/CLI |
| [`dockver`](https://github.com/hu5h55/dockver) | Docker Compose local vs. upstream image checker & storage hygiene TUI/CLI |
| [`nbom`](https://github.com/hu5h55/nbom) | Host Software Bill of Materials explorer, live OSV.dev security auditor & RFC 4180 `.sbom` CSV exporter |
| [`nnuva`](https://github.com/hu5h55/nnuva) | Multithreaded video media analyzer, NQI 0–6 quality scorer, inline `ffprobe` stream inspector & cache hygiene TUI/CLI |
