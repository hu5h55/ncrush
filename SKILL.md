---
name: ncrush
version: "1.5.1"
description: >-
  Terminal UI/UX design system and implementation guide for building sleek,
  zero-dependency interactive TUI/CLI applications (styled after dockver,
  mdamn, and nbom). Use whenever creating or upgrading a terminal tool,
  dashboard, inspector, or interactive CLI that needs rounded box-drawing
  grids, progressive L0->L1->L2 drill-down, safe action checkpoints,
  live Braille spinners with percentage and phase progress, automatic
  light/dark terminal adaptation (tmux/screen & Terminal.app safe), dual
  TTY/static output, and the signature bottom-right border-toned breathing
  ⬡/⬢ marker.
---

# ncrush — Portable Terminal UI/UX Skill (`v1.5.1`)

**ncrush** is a transferable, zero-dependency terminal UI/UX standard for purpose-built CLI/TUI utilities (used by [`mdamn`](https://github.com/hu5h55/mdamn), [`dockver`](https://github.com/hu5h55/dockver), [`nbom`](https://github.com/hu5h55/nbom), and [`nnuva`](https://github.com/hu5h55/nnuva)). Drop this single Markdown file into any AI assistant, prompt, or `skills/ncrush/SKILL.md` folder to reproduce the exact look, interaction model, automatic light/dark adaptation, and subtle border-matched breathing `⬡` watermark across new tools.

---

## 1. Core Design Pillars

1. **Zero-Dependency Stdlib First**: Use raw ANSI escape codes and standard library primitives (`termios`, `tty`, `select`, `shutil`, `signal`, `threading`, `unicodedata`, `math`) — no `curses`, `rich`, `textual`, or `blessed` bloat. Runs reliably over SSH, containers, minimal Linux, and macOS.
2. **Automatic Light & Dark Terminal Adaptation (No Theme Selector)**:
   - Never hardcode bright-white (`255`) for primary text — always use `\033[39m` (the terminal's native default foreground) so primary text is legible on **both** light and dark terminals even when piped.
   - Auto-detect the live terminal background at startup via a 3-layer probe: (1) instant `NCRUSH_THEME=light|dark` env override (0ms, zero UI clutter — ideal for `tmux`/`screen` light terminals), (2) fast non-blocking **OSC 11** query (`\033]11;?\007`, ~2ms locally, 120ms max on direct TTYs, **40ms cap in `tmux`**, skipped under GNU `screen` where bare OSC 11 is never answered), and (3) `COLORFGBG` fallback.
   - Note for `tmux`: modern `tmux` ≥ 3.2 answers OSC 11 directly; older or locked-down `tmux` sessions swallow it (enable `set -g allow-passthrough on` or export `NCRUSH_THEME=light` / `COLORFGBG`).
3. **Dual-Mode by Default**:
   - **Interactive TTY** (default when `stdout.isatty()`): alternate screen (`\033[?1049h\033[?25l`), keyboard navigation, collapsible groups, live preview strip, subtle breathing `⬡`/`⬢` signature.
   - **Static / Pipe Mode** (`-s` / `--static`, or non-TTY stdout): prints the same clean rounded-box report once to stdout with a dim static `⬡` signature and exits `0`.
   - **Machine Output** (`--json`, `--export`, etc. when applicable): crisp structured output without ANSI noise.
4. **Progressive Drill-Down (L0 → L1 → L2)**:
   - **L0 Overview**: Adaptive rounded grid card with collapsible group folders (`▸`/`▾`) + tree connectors (`├─`/`└─`), anchored action bars at the bottom (e.g. `[a] All`, `[e] Export`), and a **2-row context preview strip** for the highlighted row.
   - **L1 Focus View**: Pressing `Enter` on an item/folder **reduces away siblings** and focuses solely on that target. Folder views always include a selectable **`..` (Back to Overview)** row at the very top (`index 0`).
   - **L2 Checkpoint / Deep-Dive**: Pressing `Enter` on an action reduces away the L1 menu and renders a focused confirmation/configuration card with horizontal buttons (e.g. `[ Yes ]  [ No ]  [ Info / Scope ]`).
5. **Pixel-Perfect Box Geometry & East Asian Width Hygiene**:
   - Every horizontal rule, junction (`╭ ╮ ╰ ╯ ├ ┤ ┬ ┴ ┼`), full-span row, and grid row MUST share the exact same outer width on every terminal size. Derive everything from `compute_layout(term_cols)` and East-Asian-aware `vis_len()`.
   - **CJK Ambiguous-Width Note**: `⬡`, `⬢`, `❯`, `▸`, `▾`, `░`, and Braille `⠋..⠏` are Unicode `eaw=N` (strictly 1 cell everywhere). Box borders (`╭─│├┤┬┴┼`), `■`, `●`, `○`, `·`, and `█` are `eaw=A` (Ambiguous). In CJK terminals configured to render ambiguous-width characters as 2 cells (e.g. iTerm2 *"Treat ambiguous-width characters as double width"* or PuTTY CJK), set `NCRUSH_WIDE_AMBIGUOUS=1` (or pass `--wide-ambiguous` calling `set_wide_ambiguous(True)`) — this makes `char_width` count `'A'` as 2 cells in content and auto-switches `'A'`-width box chrome (`╭─│█·`) to strictly 1-cell ASCII (`+-|#.`) while keeping `⬡`/`⬢`, `❯`, and Braille spinners intact.
6. **The Root Symmetric Bottom Border (`╰─⠋───────⬡─╯`, 24-bit + 256-Color Safe)**: Every primary/bottom-most box carries two mirrored border-matched signatures embedded symmetrically at `+1` from `╰` and `-1` from `╯`:
   - **Bottom-Left Braille (`chars[1]`, `╰─⠋─...`)**: Always present no matter what — static `DARK_GRAY` `⠋` in static/pipe mode, and a calm, border-toned 10-frame Braille heartbeat (`⠋..⠏`, ~8 fps) in interactive mode.
   - **Bottom-Right Special Char (`chars[-2]`, `...─⬡─╯`)**: Static `DARK_GRAY` `⬡` in static/pipe mode, and subtle border-line sigmoid breath (`⬡` ↔ `⬢`, dark: `rgb 28..78` matching `#444` border; light: `rgb 232..168` matching `#bcbcbc` border) in interactive mode.
   - Both cells animate in one atomic surgical ANSI flush (`\033[r;cH`) inside `read_key_pulsed()` (~16 fps, zero flicker, zero threads) with automatic `supports_truecolor()` 256-color grayscale fallback (`38;5;234..239` dark / `38;5;254..248` light) for macOS `Terminal.app` and `+-⠋---⬡-+` ASCII fallback under `WIDE_AMBIGUOUS`.
7. **Live Braille Progress Spinners (Never Static "Loading...")**: Any blocking scan, network query, audit, refresh, or live execution task MUST animate with the 10-frame Braille spinner (`⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏`, strictly 1 terminal cell wide) paired with a live **percentage bar + active phase/target label** (e.g. `⠋ Scanning host inventory  ██████░░░░  62%  · apt, docker`), never an old-school ASCII rotating bar (`|/-\`), a frozen static banner, or a bare timer without context. Use `run_with_spinner(..., progress=True)` and emit `on_progress(pct=..., done=..., total=..., detail=...)` from collectors so users see both progress % and *what* is currently being scanned (ecosystems, batches, images, drives) on a TTY while staying completely silent when piped or in `--json` mode.

---

## 2. Adaptive 256-Color Palettes (Auto Dark / Light)

Never bind `DARK_GRAY` as a Python function default argument (`col=DARK_GRAY`), because theme detection updates the module globals at runtime — use `col=None` and resolve `DARK_GRAY` inside the function body.

| Token | Dark Terminal (Default) | Light Terminal (Auto OSC 11 / `COLORFGBG`) | Role |
|---|---|---|---|
| `WHITE` | `\033[39m` | `\033[39m` | Native default foreground (primary text, headers) |
| `RED` | `38;5;203` | `38;5;160` | Errors, critical alerts, destructive actions |
| `GREEN` | `38;5;150` | `38;5;28` | Healthy, current, success, direct/verified |
| `YELLOW` | `38;5;221` | `38;5;136` | Updates, warnings, primary CTA highlights |
| `BLUE` | `38;5;111` | `38;5;25` | Pinned, secondary metadata, links |
| `CYAN` | `38;5;117` | `38;5;31` | Brand accent, active pointer `❯`, key hints |
| `MAGENTA` | `38;5;183` | `38;5;127` | Special ecosystems / secondary accent |
| `GRAY` | `38;5;245` | `38;5;242` | Muted labels, timestamps, secondary text |
| `DARK_GRAY` | `38;5;238` (`#444`) | `38;5;250` (`#bcbcbc`) | Box borders, dividers, dimmed tree branches |
| `BG_SEL` | `48;5;236` (`#303030`) | `48;5;254` (`#e4e4e4`) | Full-row selection highlight background |
| `SIG_LO..HI` | `28..78` | `232..168` | Border-toned `⬡` ↔ `⬢` breathing luma range |

### Standard Glyphs & Semantic Badges
| Role | Glyph / Style |
|---|---|
| Box borders | `╭ ╮ ╰ ╯ │ ─ ├ ┤ ┬ ┴ ┼` in `DARK_GRAY` |
| Active / unselected gutter | `row_prefix(selected)`: `{CYAN}{BOLD}❯{RESET} ` (selected) vs `'  '` (unselected) — **strictly 2 cells wide** so column 0 stays aligned across every row |
| Folder fold / expand | `▸` (collapsed) / `▾` (expanded) |
| Folder parent back entry | `..` at row 0 of any L1 folder view |
| Tree children | `├─` / `└─` in `DARK_GRAY` |
| Status / health badges | `{GREEN}■ OK{RESET}`, `{YELLOW}■ WARN{RESET}`, `{CYAN}■ INFO{RESET}`, `{RED}■ ERR{RESET}`, `{GRAY}○ OFF{RESET}` |
| Breadcrumb separator | ` {DARK_GRAY}❯{RESET} ` (`Overview ❯ Focus ❯ Action`) |
| Busy / streaming spinner | `⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏` (10-frame Braille, 80ms tick) + `██████░░░░  62%  · <active phase>` |
| Hidden brand marker | `⬡` (trough/static) / `⬢` (border-tone peak) at `...─⬡─╯` |

---

## 3. Screen Chrome & Standard Keybindings

Every interactive screen renders inside a clean 3-part frame with 2-space left indent (`indent = '  '`):

1. **Top Bar**: `  {BOLD}{CYAN}<app>{RESET} {GRAY}v{VERSION}{RESET}  {DARK_GRAY}│{RESET}  {breadcrumb}  {DARK_GRAY}│{RESET}  {GRAY}{key_hints}{RESET}`
2. **Main Box** (`╭─...─╮` to `╰─...─⬡─╯`): Banner → Grid Header → Rows (with `..` at top of L1 folder views) → Anchored Action Bar(s) → 2-Row Context Preview Strip → Signed Bottom Border.
3. **Footer Bar**: Compact legend badges + `│` + timestamp / host / scan metadata in `GRAY`.

### Canonical Keymap (Unix / Emacs / `less` / Vim Muscle Memory)
| Keys | Action |
|---|---|
| `↑` / `↓`, `k` / `j`, `Ctrl+P` / `Ctrl+N` | Move selection cursor one row (with auto-viewport scrolling) |
| `v` / `Ctrl+V` / `Ctrl+F` / `PgDn` | Page down one full visible viewport (`max(5, avail_h - 6)`) |
| `V` / `Alt+V` / `Ctrl+B` / `PgUp` | Page up one full visible viewport |
| `Ctrl+D` / `Ctrl+U` *(+ `d`/`u` when unbound)* | Half-page down / half-page up |
| `g` / `Home` / `<`, `G` / `End` / `>` | Jump to top (first row) / jump to bottom (last row) |
| `Ctrl+L` | Emacs-style recenter (`center → top → bottom` on repeated taps) + full clean screen redraw (`\033[2J\033[H`) |
| `Enter` | Drill into selected folder/item, return on `..`, or confirm checkpoint button |
| `Space` / `←` / `→` | Fold/expand group folder (L0), or switch checkpoint buttons (L2) |
| `b` / `Esc` / `Backspace` / `←` | Step up one level (L2 → L1 → L0); clears active search filter first |
| `a` | Open / select **All** view or summary/batch action (when applicable) |
| `/` | Live substring filter across all items (when list can be large) |
| `r` | Re-collect / refresh live telemetry |
| `?` | Toggle boxed Keymap Help overlay (outside L2 checkpoints) |
| `q` / `Ctrl+C` | Clean exit (always restore cursor + exit alt screen) |

---

## 4. Drop-In Reference Core (Python 3 Stdlib)

Copy this self-contained core verbatim into any new Python `ncrush` tool (or port directly to Go/Rust/Node):

```python
import math, os, re, select, shutil, signal, sys, termios, threading, time, tty, unicodedata

THEME_DARK = {
    'RED':       '\033[38;5;203m',
    'GREEN':     '\033[38;5;150m',
    'YELLOW':    '\033[38;5;221m',
    'BLUE':      '\033[38;5;111m',
    'CYAN':      '\033[38;5;117m',
    'MAGENTA':   '\033[38;5;183m',
    'GRAY':      '\033[38;5;245m',
    'DARK_GRAY': '\033[38;5;238m',
    'WHITE':     '\033[39m',
    'BG_SEL':    '\033[48;5;236m',
    'SIG_LO':    28,
    'SIG_HI':    78,
}
THEME_LIGHT = {
    'RED':       '\033[38;5;160m',
    'GREEN':     '\033[38;5;28m',
    'YELLOW':    '\033[38;5;136m',
    'BLUE':      '\033[38;5;25m',
    'CYAN':      '\033[38;5;31m',
    'MAGENTA':   '\033[38;5;127m',
    'GRAY':      '\033[38;5;242m',
    'DARK_GRAY': '\033[38;5;250m',
    'WHITE':     '\033[39m',
    'BG_SEL':    '\033[48;5;254m',
    'SIG_LO':    232,
    'SIG_HI':    168,
}

RED = GREEN = YELLOW = BLUE = CYAN = MAGENTA = GRAY = DARK_GRAY = WHITE = BG_SEL = ''
SIG_LO, SIG_HI = 28, 78
BOLD, DIM, RESET = '\033[1m', '\033[2m', '\033[0m'
ANSI_RE = re.compile(r'\x1b\[[0-9;]*[a-zA-Z]')
SPINNER_FRAMES = ('⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏')
WIDE_AMBIGUOUS = os.environ.get('NCRUSH_WIDE_AMBIGUOUS', '').strip().lower() in ('1', 'true', 'yes')
_ASCII_BOX_MAP = str.maketrans('╭╮╰╯│─├┤┬┴┼', '++++|-+++++')


def set_wide_ambiguous(enabled: bool):
    """Toggle CJK double-width ambiguous mode (counts eaw='A' as 2 cells & uses 1-cell ASCII box chrome)."""
    global WIDE_AMBIGUOUS
    WIDE_AMBIGUOUS = bool(enabled)


def supports_truecolor() -> bool:
    """True when terminal supports 24-bit SGR (38;2;r;g;b); False on macOS Terminal.app / 256-color TTYs."""
    if os.environ.get('TERM_PROGRAM') == 'Apple_Terminal' or os.environ.get('TERM', '') in ('', 'dumb'):
        return False
    ct = os.environ.get('COLORTERM', '').lower()
    if ct in ('truecolor', '24bit'):
        return True
    return os.environ.get('TERM_PROGRAM', '') in (
        'iTerm.app', 'WezTerm', 'vscode', 'ghostty', 'Alacritty', 'kitty', 'Hyper',
    )


def _parse_osc11_lum(resp: str):
    m = re.search(r'rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)', resp)
    if not m:
        return None
    r, g, b = (int(ch, 16) / max(1, (16 ** len(ch)) - 1) for ch in m.groups())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def detect_terminal_theme(timeout: float = 0.12) -> str:
    """Auto-detect light vs dark via NCRUSH_THEME, live OSC 11 (tmux/screen aware), and COLORFGBG."""
    forced = os.environ.get('NCRUSH_THEME', '').strip().lower()
    if forced in ('dark', 'light'):
        return forced

    term = os.environ.get('TERM', '')
    in_screen = bool(os.environ.get('STY')) or term.startswith('screen')
    in_tmux = bool(os.environ.get('TMUX'))
    eff_timeout = min(timeout, 0.04) if in_tmux else timeout

    if term not in ('', 'dumb') and not (in_screen and not in_tmux):
        in_fd = out_fd = None
        close_fd = False
        try:
            if sys.stdin.isatty() and sys.stderr.isatty():
                in_fd, out_fd = sys.stdin.fileno(), sys.stderr.fileno()
            else:
                in_fd = out_fd = os.open('/dev/tty', os.O_RDWR | os.O_NOCTTY)
                close_fd = True
        except OSError:
            in_fd = None

        if in_fd is not None:
            old = None
            try:
                old = termios.tcgetattr(in_fd)
                new = termios.tcgetattr(in_fd)
                new[3] &= ~(termios.ECHO | termios.ICANON)
                new[6][termios.VMIN] = 0
                new[6][termios.VTIME] = 0
                termios.tcsetattr(in_fd, termios.TCSANOW, new)
                os.write(out_fd, b'\033]11;?\007')
                buf = bytearray()
                deadline = time.monotonic() + eff_timeout
                while time.monotonic() < deadline:
                    rem = deadline - time.monotonic()
                    if not select.select([in_fd], [], [], min(0.02, max(0.001, rem)))[0]:
                        if buf and (b'\007' in buf or b'\033\\' in buf):
                            break
                        continue
                    chunk = os.read(in_fd, 256)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if b'\007' in buf or b'\033\\' in buf:
                        break
                lum = _parse_osc11_lum(buf.decode('ascii', errors='ignore'))
                if lum is not None:
                    return 'light' if lum >= 0.5 else 'dark'
            except Exception:
                pass
            finally:
                if old is not None:
                    try:
                        termios.tcsetattr(in_fd, termios.TCSANOW, old)
                    except Exception:
                        pass
                if close_fd:
                    try:
                        os.close(in_fd)
                    except OSError:
                        pass

    fgbg = os.environ.get('COLORFGBG', '')
    if ';' in fgbg:
        try:
            bg = int(fgbg.rsplit(';', 1)[-1])
            if bg in (7, 15) or (244 <= bg <= 255):
                return 'light'
        except ValueError:
            pass
    return 'dark'


def apply_ncrush_theme(mode: str = None) -> str:
    global RED, GREEN, YELLOW, BLUE, CYAN, MAGENTA, GRAY, DARK_GRAY, WHITE, BG_SEL, SIG_LO, SIG_HI
    chosen = mode if mode in ('dark', 'light') else detect_terminal_theme()
    pal = THEME_LIGHT if chosen == 'light' else THEME_DARK
    RED, GREEN, YELLOW = pal['RED'], pal['GREEN'], pal['YELLOW']
    BLUE, CYAN, MAGENTA = pal['BLUE'], pal['CYAN'], pal['MAGENTA']
    GRAY, DARK_GRAY, WHITE, BG_SEL = pal['GRAY'], pal['DARK_GRAY'], pal['WHITE'], pal['BG_SEL']
    SIG_LO, SIG_HI = pal['SIG_LO'], pal['SIG_HI']
    return chosen


apply_ncrush_theme('dark')  # safe import-time default; call apply_ncrush_theme() in main()


def char_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    ea = unicodedata.east_asian_width(ch)
    return 2 if (ea in ('W', 'F') or (WIDE_AMBIGUOUS and ea == 'A')) else 1


def row_prefix(selected: bool) -> str:
    """Consistent 2-cell selection gutter so column 0 stays flush across selected & unselected rows."""
    return f'{CYAN}{BOLD}❯{RESET} ' if selected else '  '


def compute_layout(term_cols: int, col_specs=None, max_outer: int = None, min_outer: int = 84, indent_w: int = 2) -> dict:
    """Derive exact column widths and interior width dynamically from full terminal width (no hardcoded upper cap).
    col_specs: list of (header, align, fixed_w_or_None, min_w, flex_weight)
    """
    if col_specs is None:
        col_specs = [
            ('NAME',   'left',  None, 18, 0.55),
            ('DETAIL', 'left',  None, 16, 0.45),
            ('META',   'right', 10,   10, 0.0),
            ('STATUS', 'left',  10,   10, 0.0),
        ]
    n = len(col_specs)
    dyn_outer = term_cols - indent_w * 2
    target_outer = max(min_outer, min(max_outer, dyn_outer) if max_outer is not None else dyn_outer)
    chrome = 2 + 2 * n + max(0, n - 1)
    avail = max(sum(s[3] for s in col_specs), target_outer - chrome)
    fixed_total = sum(s[2] for s in col_specs if s[2] is not None)
    flex_specs = [(i, s) for i, s in enumerate(col_specs) if s[2] is None]
    flex_avail = max(sum(s[3] for _, s in flex_specs), avail - fixed_total)
    weight_sum = sum(max(0.01, s[4]) for _, s in flex_specs) or 1.0

    widths = [s[2] or 0 for s in col_specs]
    rem = flex_avail
    for pos, (i, s) in enumerate(flex_specs):
        if pos == len(flex_specs) - 1:
            widths[i] = max(s[3], rem)
        else:
            w = max(s[3], int(flex_avail * (max(0.01, s[4]) / weight_sum)))
            widths[i] = w
            rem -= w
    inner_w = sum(widths) + 2 * n + max(0, n - 1)
    return {
        'headers': [s[0] for s in col_specs],
        'aligns':  [s[1] for s in col_specs],
        'widths':  widths,
        'inner_w': inner_w,
    }


def vis_len(s: str) -> int:
    return sum(char_width(c) for c in ANSI_RE.sub('', s))


def truncate_ansi(text: str, max_w: int) -> str:
    if max_w <= 0:
        return ''
    if vis_len(text) <= max_w:
        return text
    limit = max(0, max_w - 2) if max_w >= 4 else max_w
    out, vis, pos, done = [], 0, 0, False
    for m in ANSI_RE.finditer(text):
        for ch in text[pos:m.start()]:
            cw = char_width(ch)
            if vis + cw > limit:
                done = True
                break
            out.append(ch)
            vis += cw
        if done:
            break
        out.append(m.group(0))
        pos = m.end()
    if not done:
        for ch in text[pos:]:
            cw = char_width(ch)
            if vis + cw > limit:
                break
            out.append(ch)
            vis += cw
    return ''.join(out) + (f'{GRAY}..{RESET}' if max_w >= 4 else RESET)


def pad_cell(s: str, width: int, align: str = 'left', bg: str = '') -> str:
    if vis_len(s) > width:
        s = truncate_ansi(s, width)
    pad = max(0, width - vis_len(s))
    if bg:
        s = s.replace(RESET, RESET + bg)
    if align == 'right':
        return f'{bg}{" " * pad}{s}{RESET if bg else ""}'
    if align == 'center':
        lp = pad // 2
        return f'{bg}{" " * lp}{s}{" " * (pad - lp)}{RESET if bg else ""}'
    return f'{bg}{s}{" " * pad}{RESET if bg else ""}'


def ncrush_braille(t: float = None, animated: bool = True, truecolor: bool = None) -> str:
    """Root bottom-left Braille border heartbeat (╰─⠋─...; border-toned 24-bit or 256-color)."""
    if not animated:
        return f'{DARK_GRAY}{SPINNER_FRAMES[0]}{RESET}'
    now = time.monotonic() if t is None else t
    glyph = SPINNER_FRAMES[int(now * 8.0) % len(SPINNER_FRAMES)]
    s = math.sin(-now * 3.0)
    v = max(0, min(255, int(SIG_LO + (SIG_HI - SIG_LO) / (1.0 + math.exp(-5.0 * s)))))
    use_tc = supports_truecolor() if truecolor is None else truecolor
    if use_tc:
        return f'\033[38;2;{v};{v};{v}m{glyph}{RESET}'
    idx = 232 + max(0, min(23, int(round((v - 8) / 10.0))))
    return f'\033[38;5;{idx}m{glyph}{RESET}'


def ncrush_sig(t: float = None, animated: bool = True, truecolor: bool = None) -> str:
    """Signature ncrush bottom-right ⬡/⬢ marker (border-toned nhex.c sigmoid pulse; 24-bit or 256-color)."""
    if not animated:
        return f'{DARK_GRAY}⬡{RESET}'
    if t is None:
        t = -time.monotonic() * 3.0  # matches nhex.c: t -= 0.06 every 20ms (~2.1s cycle)
    s = math.sin(t)
    v = max(0, min(255, int(SIG_LO + (SIG_HI - SIG_LO) / (1.0 + math.exp(-5.0 * s)))))
    glyph = '⬢' if s > 0 else '⬡'
    use_tc = supports_truecolor() if truecolor is None else truecolor
    if use_tc:
        return f'\033[38;2;{v};{v};{v}m{glyph}{RESET}'
    idx = 232 + max(0, min(23, int(round((v - 8) / 10.0))))
    return f'\033[38;5;{idx}m{glyph}{RESET}'


def render_junction_line(
    top_widths, bot_widths, left_ch, right_ch,
    fill_ch='─', col=None, indent='  ',
    sig: bool = False, sig_animated: bool = False,
) -> str:
    """Render a horizontal border/divider between row above (`top_widths` -> ┴) and row below (`bot_widths` -> ┬)."""
    if col is None:
        col = DARK_GRAY
    if WIDE_AMBIGUOUS:
        left_ch = left_ch.translate(_ASCII_BOX_MAP)
        right_ch = right_ch.translate(_ASCII_BOX_MAP)
        fill_ch = fill_ch.translate(_ASCII_BOX_MAP)
    top_cuts, pos = set(), 0
    for w in top_widths[:-1]:
        pos += w + 2
        top_cuts.add(pos)
        pos += 1
    bot_cuts, pos = set(), 0
    for w in bot_widths[:-1]:
        pos += w + 2
        bot_cuts.add(pos)
        pos += 1

    ref = top_widths if top_widths else bot_widths
    total_inner = sum(ref) + 2 * len(ref) + max(0, len(ref) - 1)
    ch_cr, ch_up, ch_dn = ('+', '+', '+') if WIDE_AMBIGUOUS else ('┼', '┴', '┬')
    chars = []
    for i in range(total_inner):
        in_t, in_b = i in top_cuts, i in bot_cuts
        chars.append(ch_cr if (in_t and in_b) else ch_up if in_t else ch_dn if in_b else fill_ch)

    if sig and len(chars) >= 6 and chars[1] == fill_ch and chars[-2] == fill_ch:
        body = (
            f'{chars[0]}{RESET}{ncrush_braille(animated=sig_animated)}{col}'
            f'{"".join(chars[2:-2])}{RESET}{ncrush_sig(animated=sig_animated)}{col}{chars[-1]}'
        )
    elif sig and len(chars) >= 3 and chars[-2] == fill_ch:
        body = f'{"".join(chars[:-2])}{RESET}{ncrush_sig(animated=sig_animated)}{col}{chars[-1]}'
    else:
        body = ''.join(chars)
    return f'{indent}{col}{left_ch}{body}{right_ch}{RESET}'


def render_full_span_row(text: str, total_inner_w: int, col=None, indent='  ', bg: str = '') -> str:
    if col is None:
        col = DARK_GRAY
    vbar = '|' if WIDE_AMBIGUOUS else '│'
    padded = pad_cell(text, max(0, total_inner_w - 2), 'left', bg=bg)
    return f'{indent}{col}{vbar}{RESET}{bg} {padded} {RESET if bg else ""}{col}{vbar}{RESET}'


def render_grid_row(cells, widths, aligns=None, col=None, indent='  ', selected: bool = False) -> str:
    if col is None:
        col = DARK_GRAY
    vbar = '|' if WIDE_AMBIGUOUS else '│'
    aligns = aligns or ['left'] * len(cells)
    bg = BG_SEL if selected else ''
    sep = f'{RESET}{bg}{col}{vbar}{RESET}{bg}' if selected else f'{col}{vbar}{RESET}'
    inner = sep.join(f'{bg} {pad_cell(c, w, al, bg=bg)} {RESET if bg else ""}' for c, w, al in zip(cells, widths, aligns))
    return f'{indent}{col}{vbar}{RESET}{inner}{col}{vbar}{RESET}'


def find_ncrush_marker(visible_lines: list):
    """Return 1-based (row, col) of the trailing box border signature ('─⬡─╯'/'─⬢─╯'/'-⬡-+'/'-⬢-+'), or None."""
    for r_idx in range(len(visible_lines) - 1, -1, -1):
        plain = ANSI_RE.sub('', visible_lines[r_idx]).rstrip()
        for suffix in ('─⬡─╯', '─⬢─╯', '-⬡-+', '-⬢-+'):
            if plain.endswith(suffix):
                pos = len(plain) - 3
                return (r_idx + 1, sum(char_width(c) for c in plain[:pos]) + 1)
    return None


def find_ncrush_braille(visible_lines: list):
    """Return 1-based (row, col) of the bottom-left box border Braille glyph ('╰─⠋─'/'+-⠋-'), or None."""
    for r_idx in range(len(visible_lines) - 1, -1, -1):
        plain = ANSI_RE.sub('', visible_lines[r_idx])
        stripped = plain.lstrip(' ')
        lead = len(plain) - len(stripped)
        if len(stripped) >= 4 and stripped[2] in SPINNER_FRAMES:
            if (stripped.startswith('╰─') and stripped[3] == '─') or (stripped.startswith('+-') and stripped[3] == '-'):
                pos = lead + 2
                return (r_idx + 1, sum(char_width(c) for c in plain[:pos]) + 1)
    return None


def recenter_scroll(sel_line: int, total_lines: int, avail_h: int, cycle_step: int = 0) -> int:
    """Emacs Ctrl+L recenter-top-bottom: 0=center, 1=top, 2=bottom, clamped to valid scroll bounds."""
    max_top = max(0, total_lines - avail_h)
    mode = cycle_step % 3
    if mode == 0:
        target = sel_line - (avail_h // 2)
    elif mode == 1:
        target = sel_line - 2
    else:
        target = sel_line - avail_h + 3
    return max(0, min(max_top, target))


def _parse_key_from_fd(fd: int):
    ch = os.read(fd, 1).decode('utf-8', errors='ignore')
    if ch == '\x1b':
        if select.select([fd], [], [], 0.04)[0]:
            ch2 = os.read(fd, 1).decode('utf-8', errors='ignore')
            if ch2 in ('v', 'V'):
                return 'ALT_V'
            if ch2 in ('[', 'O') and select.select([fd], [], [], 0.04)[0]:
                ch3 = os.read(fd, 1).decode('utf-8', errors='ignore')
                if ch3 == 'A': return 'UP'
                if ch3 == 'B': return 'DOWN'
                if ch3 == 'C': return 'RIGHT'
                if ch3 == 'D': return 'LEFT'
                if ch3 == 'H': return 'HOME'
                if ch3 == 'F': return 'END'
                if ch3 in ('1', '4', '5', '6', '7', '8'):
                    if select.select([fd], [], [], 0.02)[0]:
                        os.read(fd, 1)
                    if ch3 in ('1', '7'): return 'HOME'
                    if ch3 in ('4', '8'): return 'END'
                    return 'PGUP' if ch3 == '5' else 'PGDN'
        return 'ESC'
    if ch in ('\r', '\n'): return 'ENTER'
    if ch == ' ': return 'SPACE'
    if ch in ('\x7f', '\x08'): return 'BACKSPACE'
    if ch == '\x02': return 'CTRL_B'
    if ch == '\x03': return 'CTRL_C'
    if ch == '\x04': return 'CTRL_D'
    if ch == '\x06': return 'CTRL_F'
    if ch == '\x0c': return 'CTRL_L'
    if ch == '\x0e': return 'CTRL_N'
    if ch == '\x10': return 'CTRL_P'
    if ch == '\x15': return 'CTRL_U'
    if ch == '\x16': return 'CTRL_V'
    return ch


def read_key_pulsed(timeout: float = 0.5, marker_pos=None, term_size=None, braille_pos=None):
    """Wait for a keystroke while pulsing bottom-left Braille & bottom-right ⬡/⬢ at ~16 fps (zero full redraw)."""
    fd = sys.stdin.fileno()
    deadline = time.monotonic() + timeout
    tick = 0.06
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return None
        rlist, _, _ = select.select([fd], [], [], min(tick, rem))
        if rlist:
            return _parse_key_from_fd(fd)
        if term_size is not None and shutil.get_terminal_size(term_size) != term_size:
            return 'RESIZE'
        pulse_buf = []
        if braille_pos is not None:
            br, bc = braille_pos
            pulse_buf.append(f'\033[{br};{bc}H{ncrush_braille(animated=True)}')
        if marker_pos is not None:
            r, c = marker_pos
            pulse_buf.append(f'\033[{r};{c}H{ncrush_sig(animated=True)}')
        if pulse_buf:
            sys.stdout.write(''.join(pulse_buf))
            sys.stdout.flush()


def run_with_spinner(
    label: str,
    fn,
    *args,
    color=None,
    clear_screen: bool = False,
    enabled: bool = True,
    progress: bool = False,
    **kwargs,
):
    """Run blocking `fn(*args, **kwargs)` with a live Braille spinner, percentage bar & active phase."""
    if not enabled or not sys.stdout.isatty():
        return fn(*args, **kwargs)

    if color is None:
        color = CYAN

    state = {'pct': None, 'detail': ''}
    state_lock = threading.Lock()
    result, err = [None], [None]
    finished = threading.Event()

    def _report(pct=None, detail=None, done=None, total=None):
        with state_lock:
            if done is not None and total:
                pct = int(round((done / total) * 100))
            if pct is not None:
                state['pct'] = max(0, min(100, int(pct)))
            if detail is not None:
                state['detail'] = str(detail)

    call_kwargs = dict(kwargs)
    if progress:
        call_kwargs['on_progress'] = _report

    def _worker():
        try:
            result[0] = fn(*args, **call_kwargs)
        except BaseException as exc:
            err[0] = exc
        finally:
            finished.set()

    t = threading.Thread(target=_worker, daemon=True)
    t.start()

    if clear_screen:
        sys.stdout.write('\033[H\033[J')
    else:
        sys.stdout.write('\033[?25l')

    idx = 0
    try:
        while True:
            frame = SPINNER_FRAMES[idx % len(SPINNER_FRAMES)]
            with state_lock:
                cur_pct = state['pct']
                cur_detail = state['detail']
            cols = shutil.get_terminal_size((80, 24)).columns
            bar_part = ''
            if cur_pct is not None:
                if cols >= 72:
                    filled = int(round((cur_pct / 100.0) * 10))
                    bf, be = ('#', '-') if WIDE_AMBIGUOUS else ('█', '░')
                    bar_part = f'  {color}{bf * filled}{DARK_GRAY}{be * (10 - filled)}{RESET} {WHITE}{cur_pct:3d}%{RESET}'
                else:
                    bar_part = f'  {WHITE}{cur_pct:3d}%{RESET}'
            dot = '.' if WIDE_AMBIGUOUS else '·'
            detail_part = f'  {GRAY}{dot} {cur_detail}{RESET}' if cur_detail else ''
            if clear_screen:
                raw_line = f'  {color}{BOLD}{frame} {label}{RESET}{bar_part}{detail_part}'
                sys.stdout.write(f'\033[2;1H\033[2K{truncate_ansi(raw_line, max(20, cols - 1))}')
            else:
                raw_line = f'  {color}{BOLD}{frame}{RESET} {label}{bar_part}{detail_part}'
                sys.stdout.write(f'\r\033[2K{truncate_ansi(raw_line, max(20, cols - 1))}')
            sys.stdout.flush()
            if finished.wait(0.08):
                break
            idx += 1
    finally:
        if not clear_screen:
            sys.stdout.write('\033[2K\r\033[?25h')
            sys.stdout.flush()

    if err[0] is not None:
        raise err[0]
    return result[0]
```

---

## 5. Layout Formula, Junction Examples & Viewport Loop

- **Width invariant**: Given column widths `W = [w0, w1, ..., wk]` from `compute_layout(term_cols)`, the exact interior width between outer `│` borders is:
  ```python
  inner_w = sum(W) + 2 * len(W) + (len(W) - 1)
  ```
  Pass `[inner_w - 2]` to `render_junction_line()` whenever transitioning to/from a full-span row (`render_full_span_row`), because a 1-column row has `2` spaces of padding (`(inner_w - 2) + 2 = inner_w`).
- **Junction semantics (`top_widths` vs `bot_widths`)**: `top_widths` describes the row **above** the line (produces `┴`), `bot_widths` describes the row **below** the line (produces `┬`), and shared dividers produce `┼`:
  ```python
  # 1. Top border above a full-span banner row
  render_junction_line([], [inner_w - 2], '╭', '╮')
  # 2. Full-span banner -> multi-column grid header (yields ┬ at column boundaries)
  render_junction_line([inner_w - 2], W, '├', '┤')
  # 3. Multi-column grid -> full-span preview/action row (yields ┴ at column boundaries)
  render_junction_line(W, [inner_w - 2], '├', '┤')
  # 4. Signed bottom border under a full-span row (ends with ...─⬡─╯)
  render_junction_line([inner_w - 2], [], '╰', '╯', sig=True, sig_animated=True)
  ```
- **Selection gutter**: Prefix column 0 of every selectable row with `row_prefix(is_sel)` (`❯ ` vs `'  '`, strictly 2 cells wide) so selected and unselected names stay flush.
- **Startup theme call**: Call `apply_ncrush_theme()` once at the top of `main()` (skipping only for pure machine-output modes like `--json`).
- **Frame flush (anti-flicker)**: Build the full visible slice starting with `\033[H`, append `\033[K\r\n` per line and `\033[J` at the end, and perform **one single `sys.stdout.write(''.join(buf))`**. Then locate `marker_pos = find_ncrush_marker(visible)` and pass it into `read_key_pulsed()`.
- **Clean exit**: Always wrap interactive mode in `try / finally` + `SIGINT`/`SIGTERM` handlers restoring `termios` and writing `\033[?25h\033[?1049l`.

---

## 6. Verification Checklist (Mandatory for Every `ncrush` App)

Before shipping any app built with this skill, verify all 7 items:

1. **Zero Box Misalignment**: Test `compute_layout(cols)` at widths `84`, `108`, `136` — every rendered box line (including the bottom border with `sig=True`) must have identical `vis_len() == inner_w + 2 + len(indent)`.
2. **Light & Dark Readability (`tmux`/`screen` safe)**: Verify `apply_ncrush_theme('light')`, `apply_ncrush_theme('dark')`, and `NCRUSH_THEME=light` switch palettes cleanly, primary text uses `\033[39m`, OSC 11 luminance parsing handles 2-digit and 4-digit RGB channels, and GNU `screen` skips OSC 11 without stalling.
3. **Root Symmetric Bottom Border Present (24-bit + 256-Color Safe)**: Bottom border starts with `╰─⠋─` / `+-⠋-` (bottom-left Braille at `chars[1]`) and ends with `─⬡─╯` / `-⬡-+` (bottom-right `⬡`/`⬢` at `chars[-2]`), pulsing within `SIG_LO..SIG_HI` (24-bit) and `234..239` / `248..254` (256-color fallback), with `find_ncrush_braille()` and `find_ncrush_marker()` resolving exact 1-based `(row, col)`.
4. **Live Braille Progress Spinners**: All blocking startup scans, refreshes, audits, and live task steps animate with `SPINNER_FRAMES` (`⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏`) + percentage bar and live phase/target label via `run_with_spinner(..., progress=True)`, never static banners or legacy `|/-\` ASCII bars, and emit zero spinner ANSI escapes when piped.
5. **Navigation Ergonomics (Unix / Emacs / `less` / Vim)**: Every L1 folder view places `..` at row 0, `b` / `Esc` / `Backspace` / `←` steps up cleanly, viewport-aware paging (`v`/`Ctrl+V`/`Ctrl+F`/`PgDn`, `V`/`Alt+V`/`Ctrl+B`/`PgUp`, `Ctrl+D`/`Ctrl+U`), top/bottom (`g`/`Home`, `G`/`End`), `Ctrl+N`/`Ctrl+P`, and `Ctrl+L` recenter-top-bottom + full redraw work consistently without colliding with `find_ncrush_marker()`.
6. **Static / Pipe Cleanliness**: Running with `-s` or piped produces a complete report with no alternate-screen codes (`\033[?1049h`) and exits `0`.
7. **Terminal Restore**: Pressing `q`, `Ctrl+C`, or receiving `SIGTERM` cleanly restores cursor visibility and shell buffer.
