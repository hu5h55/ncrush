#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
nls — Zero-Dependency ncrush-Styled Directory Explorer (ls Replacement).

Usage:
  nls [-a] [-s] [PATH]
    -a, --all     Include dotfiles (hidden entries)
    -s, --static  Print static rounded-box output (automatic when piped)
    -h, --help    Show this help text and exit

Keys:
  Up/Down or j/k move | PgUp/PgDn jump | Enter/Right open | b/Esc/Left/BS back
  . toggle hidden | r refresh | q / Ctrl+C quit

Purpose:
  Provide a portable, zero-dependency reference implementation of the ncrush
  v1.2.0 TUI/CLI design system featuring automatic OSC 11 light/dark theme
  detection, L0/L1 directory drill-down with a '..' parent row, an L2 file
  metadata focus card, dual TTY/static output, and the border-toned breathing
  hexagon signature.

Architecture & Data Flow:
  CLI args (main) -> apply_ncrush_theme() -> State(root, hidden) ->
  static print or run_tui() alt-screen loop -> build_lines() ->
  read_key_pulsed() surgical 1-cell signature pulse & key dispatch.

External Dependencies & Touchpoints:
  - Python 3 standard library only (POSIX termios, tty, select, pwd, grp).
  - Read-only filesystem probes via os.listdir(), os.lstat(), os.readlink(),
    os.path.isdir(), os.access(), and os.path.realpath().
  - Optional /dev/tty read/write for OSC 11 background luminance detection.
  - Environment variables: NCRUSH_THEME, NCRUSH_WIDE_AMBIGUOUS, TERM,
    TERM_PROGRAM, COLORTERM, COLORFGBG, STY, TMUX.

Security & Trust Boundaries:
  - Strictly read-only against the filesystem; performs no file writes,
    renames, or deletions and spawns zero subprocesses.
  - Restores terminal termios flags, cursor visibility, and normal screen
    buffer via SIGINT/SIGTERM handlers and a finally block.

Exit Codes:
  - 0: Clean completion (help, static output, or interactive quit).
  - 2: Target PATH is not a directory.
"""
import math, os, re, select, shutil, signal, socket, stat, sys, termios, time, tty, unicodedata
from datetime import datetime

VERSION = '1.2.0'

# ── ncrush v1.2.0 core (theme, geometry, signature) ─────────────────────────
THEME_DARK = {'RED': '\033[38;5;203m', 'GREEN': '\033[38;5;150m', 'YELLOW': '\033[38;5;221m',
              'BLUE': '\033[38;5;111m', 'CYAN': '\033[38;5;117m', 'MAGENTA': '\033[38;5;183m',
              'GRAY': '\033[38;5;245m', 'DARK_GRAY': '\033[38;5;238m', 'WHITE': '\033[39m',
              'BG_SEL': '\033[48;5;236m', 'SIG_LO': 28, 'SIG_HI': 78}
THEME_LIGHT = {'RED': '\033[38;5;160m', 'GREEN': '\033[38;5;28m', 'YELLOW': '\033[38;5;136m',
               'BLUE': '\033[38;5;25m', 'CYAN': '\033[38;5;31m', 'MAGENTA': '\033[38;5;127m',
               'GRAY': '\033[38;5;242m', 'DARK_GRAY': '\033[38;5;250m', 'WHITE': '\033[39m',
               'BG_SEL': '\033[48;5;254m', 'SIG_LO': 232, 'SIG_HI': 168}

RED = GREEN = YELLOW = BLUE = CYAN = MAGENTA = GRAY = DARK_GRAY = WHITE = BG_SEL = ''
SIG_LO, SIG_HI = 28, 78
BOLD, DIM, RESET = '\033[1m', '\033[2m', '\033[0m'
ANSI_RE = re.compile(r'\x1b\[[0-9;]*[a-zA-Z]')
WIDE_AMBIGUOUS = os.environ.get('NCRUSH_WIDE_AMBIGUOUS', '').strip().lower() in ('1', 'true', 'yes')
_ASCII_BOX_MAP = str.maketrans('╭╮╰╯│─├┤┬┴┼', '++++|-+++++')


def supports_truecolor():
    """
    Input:
      - Parameters: None.
      - External Sources:
          * Environment variables TERM_PROGRAM, TERM, and COLORTERM.

    Objective:
      Determine whether the active terminal emulator supports 24-bit RGB
      foreground sequences (CSI 38;2;r;g;bm). Explicitly returns False for
      macOS Apple_Terminal and dumb/unset terminals so ncrush_sig() falls
      back to the 256-color grayscale ramp instead of rendering invisible
      or miscolored glyphs.

    Output:
      - Return (bool): True if 24-bit truecolor is supported; False otherwise.
      - Side Effects: None (read-only environment inspection).

    Example Output:
      True
    """
    if os.environ.get('TERM_PROGRAM') == 'Apple_Terminal' or os.environ.get('TERM', '') in ('', 'dumb'):
        return False
    ct = os.environ.get('COLORTERM', '').lower()
    if ct in ('truecolor', '24bit'):
        return True
    return os.environ.get('TERM_PROGRAM', '') in (
        'iTerm.app', 'WezTerm', 'vscode', 'ghostty', 'Alacritty', 'kitty', 'Hyper',
    )


def _parse_osc11_lum(resp):
    """
    Input:
      - Parameters:
          * resp (str): Raw ASCII response buffer read back from an OSC 11
            background-color query (e.g., 'rgb:1a1a/1b1b/2626').
      - External Sources: None.

    Objective:
      Extract the hexadecimal RGB channels from an OSC 11 reply, normalize
      each channel by its bit width (4-, 8-, 12-, or 16-bit), and compute
      relative ITU-R BT.709 luminance in [0.0, 1.0]. Return None if no valid
      rgb:R/G/B payload is present.

    Output:
      - Return (float | None): Relative luminance in [0.0, 1.0], or None if
        resp does not match the OSC 11 RGB pattern.
      - Side Effects: None (pure function).

    Example Output:
      0.1072
    """
    m = re.search(r'rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)', resp)
    if not m:
        return None
    r, g, b = (int(ch, 16) / max(1, (16 ** len(ch)) - 1) for ch in m.groups())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def detect_terminal_theme(timeout=0.12):
    """
    Input:
      - Parameters:
          * timeout (float): Maximum seconds to wait for an OSC 11 reply
            (default 0.12; capped to 0.04 inside tmux).
      - External Sources:
          * Environment variables NCRUSH_THEME, TERM, STY, TMUX, COLORFGBG.
          * Controlling terminal via stdin/stderr or /dev/tty for OSC 11
            background query.

    Objective:
      Detect whether the terminal uses a 'light' or 'dark' background without
      requiring a theme selector. Honor explicit NCRUSH_THEME overrides first,
      skip bare OSC 11 inside GNU screen (which does not pass replies back),
      probe OSC 11 safely with termios restoration inside a bounded deadline,
      fall back to COLORFGBG background index, and default to 'dark'.

    Output:
      - Return (str): Either 'light' or 'dark'.
      - Side Effects:
          * Temporarily disables ECHO/ICANON on the TTY fd, writes an OSC 11
            query sequence, reads the reply, and restores termios settings.

    Example Output:
      "dark"
    """
    # Step 1: Honor explicit NCRUSH_THEME override and inspect multiplexer state
    forced = os.environ.get('NCRUSH_THEME', '').strip().lower()
    if forced in ('dark', 'light'):
        return forced
    term = os.environ.get('TERM', '')
    in_screen = bool(os.environ.get('STY')) or term.startswith('screen')
    in_tmux = bool(os.environ.get('TMUX'))
    eff_timeout = min(timeout, 0.04) if in_tmux else timeout

    # Step 2: Query terminal background luminance via OSC 11 when safe to do so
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
                # Fail-open on unsupported TTY/termios error: fall through cleanly to COLORFGBG and dark default.
                pass
            finally:
                if old is not None:
                    try:
                        termios.tcsetattr(in_fd, termios.TCSANOW, old)
                    except Exception:
                        # Fail-open during termios cleanup: best-effort restoration if TTY disappeared mid-probe.
                        pass
                if close_fd:
                    try:
                        os.close(in_fd)
                    except OSError:
                        pass

    # Step 3: Fall back to COLORFGBG hint or default dark theme
    fgbg = os.environ.get('COLORFGBG', '')
    if ';' in fgbg:
        try:
            bg = int(fgbg.rsplit(';', 1)[-1])
            if bg in (7, 15) or (244 <= bg <= 255):
                return 'light'
        except ValueError:
            pass
    return 'dark'


def apply_ncrush_theme(mode=None):
    """
    Input:
      - Parameters:
          * mode (str | None): Explicit palette ('dark' or 'light'), or None
            to auto-detect via detect_terminal_theme().
      - External Sources:
          * Module palettes THEME_DARK and THEME_LIGHT.
          * Terminal background probe via detect_terminal_theme() when mode is None.

    Objective:
      Bind all module-level ANSI color constants (RED..BG_SEL) and signature
      pulse bounds (SIG_LO, SIG_HI) to either the light or dark ncrush palette.

    Output:
      - Return (str): Active theme name ('dark' or 'light').
      - Side Effects: Mutates module-level color and pulse global variables.

    Example Output:
      "dark"
    """
    global RED, GREEN, YELLOW, BLUE, CYAN, MAGENTA, GRAY, DARK_GRAY, WHITE, BG_SEL, SIG_LO, SIG_HI
    chosen = mode if mode in ('dark', 'light') else detect_terminal_theme()
    pal = THEME_LIGHT if chosen == 'light' else THEME_DARK
    RED, GREEN, YELLOW = pal['RED'], pal['GREEN'], pal['YELLOW']
    BLUE, CYAN, MAGENTA = pal['BLUE'], pal['CYAN'], pal['MAGENTA']
    GRAY, DARK_GRAY, WHITE, BG_SEL = pal['GRAY'], pal['DARK_GRAY'], pal['WHITE'], pal['BG_SEL']
    SIG_LO, SIG_HI = pal['SIG_LO'], pal['SIG_HI']
    return chosen


apply_ncrush_theme('dark')


def char_width(ch):
    """
    Input:
      - Parameters:
          * ch (str): Single Unicode character to measure.
      - External Sources:
          * Module flag WIDE_AMBIGUOUS and unicodedata East Asian width tables.

    Objective:
      Return the terminal cell width of ch: 0 for combining marks, 2 for East
      Asian Wide ('W') or Fullwidth ('F') glyphs (and Ambiguous 'A' glyphs
      when WIDE_AMBIGUOUS is True), and 1 for all other characters.

    Output:
      - Return (int): Terminal cell width (0, 1, or 2).
      - Side Effects: None (pure function).

    Example Output:
      2
    """
    if unicodedata.combining(ch):
        return 0
    ea = unicodedata.east_asian_width(ch)
    return 2 if (ea in ('W', 'F') or (WIDE_AMBIGUOUS and ea == 'A')) else 1


def vis_len(s):
    """
    Input:
      - Parameters:
          * s (str): Plain or ANSI-styled string.
      - External Sources: None.

    Objective:
      Compute the exact visible terminal column width of s after stripping
      ANSI CSI escape sequences and summing char_width() across remaining
      characters.

    Output:
      - Return (int): Non-negative visible column count.
      - Side Effects: None (pure function).

    Example Output:
      14
    """
    return sum(char_width(c) for c in ANSI_RE.sub('', s))


def row_prefix(selected):
    """
    Input:
      - Parameters:
          * selected (bool): True if the current grid row is highlighted.
      - External Sources:
          * Module ANSI constants CYAN, BOLD, RESET.

    Objective:
      Return the standardized 2-cell ncrush selection gutter: bold cyan '❯ '
      for the active row or two spaces '  ' for unselected rows so column 0
      names remain strictly flush.

    Output:
      - Return (str): 2-cell-wide selection prefix string.
      - Side Effects: None (pure function).

    Example Output:
      "\x1b[38;5;117m\x1b[1m❯\x1b[0m "
    """
    return f'{CYAN}{BOLD}❯{RESET} ' if selected else '  '


def truncate_ansi(text, max_w):
    """
    Input:
      - Parameters:
          * text (str): Plain or ANSI-styled text string.
          * max_w (int): Maximum allowed visible terminal cells.
      - External Sources: None.

    Objective:
      Truncate text to at most max_w visible cells without breaking embedded
      ANSI escape sequences or splitting double-width CJK characters. Appends
      a gray '..' ellipsis plus RESET when max_w >= 4 and truncation occurs,
      or bare RESET for narrow cells.

    Output:
      - Return (str): Original string if vis_len(text) <= max_w, else safely
        truncated ANSI-terminated string.
      - Side Effects: None (pure function).

    Example Output:
      "\x1b[38;5;111mexamples/long_na\x1b[38;5;245m..\x1b[0m"
    """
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


def pad_cell(s, width, align='left', bg=''):
    """
    Input:
      - Parameters:
          * s (str): Cell content (may contain ANSI foreground/style codes).
          * width (int): Exact target cell width in terminal columns.
          * align (str): Horizontal alignment ('left', 'right', or 'center').
          * bg (str): Optional ANSI background sequence applied across the
            entire cell including padding spaces (e.g., BG_SEL).
      - External Sources: None.

    Objective:
      Clamp s to width via truncate_ansi(), re-inject bg after any internal
      RESET codes so selection highlight bars never break mid-cell, and pad
      with spaces to exact width according to align.

    Output:
      - Return (str): Fixed-width ANSI-styled cell string.
      - Side Effects: None (pure function).

    Example Output:
      "   4.2K "
    """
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


def ncrush_sig(t=None, animated=True, truecolor=None):
    """
    Input:
      - Parameters:
          * t (float | None): Optional phase angle in radians; defaults to
            -time.monotonic() * 3.0 for live breathing animation.
          * animated (bool): When False, render static border-toned '⬡'.
          * truecolor (bool | None): Override 24-bit color selection; None
            queries supports_truecolor().
      - External Sources:
          * System monotonic clock via time.monotonic() when t is None.
          * Module theme bounds SIG_LO, SIG_HI, DARK_GRAY, RESET.

    Objective:
      Render the 1-cell ncrush signature glyph ('⬡' or '⬢') using the smooth
      sigmoid-eased sine luminance curve bounded to border brightness
      (SIG_LO..SIG_HI). Uses 24-bit RGB where supported and falls back to the
      256-color grayscale ramp (indices 232..255) on macOS Terminal.app and
      non-truecolor TTYs.

    Output:
      - Return (str): ANSI-colored single-cell hexagon string ending in RESET.
      - Side Effects: None (reads monotonic clock when t is None).

    Example Output:
      "\x1b[38;2;53;53;53m⬢\x1b[0m"
    """
    if not animated:
        return f'{DARK_GRAY}⬡{RESET}'
    if t is None:
        t = -time.monotonic() * 3.0
    s = math.sin(t)
    v = max(0, min(255, int(SIG_LO + (SIG_HI - SIG_LO) / (1.0 + math.exp(-5.0 * s)))))
    glyph = '⬢' if s > 0 else '⬡'
    use_tc = supports_truecolor() if truecolor is None else truecolor
    if use_tc:
        return f'\033[38;2;{v};{v};{v}m{glyph}{RESET}'
    idx = 232 + max(0, min(23, int(round((v - 8) / 10.0))))
    return f'\033[38;5;{idx}m{glyph}{RESET}'


def render_junction_line(top_widths, bot_widths, left_ch, right_ch, fill_ch='─',
                         col=None, indent='  ', sig=False, sig_animated=False):
    """
    Input:
      - Parameters:
          * top_widths (list[int]): Column widths of the grid band immediately
            above this border (yields '┴' junctions; empty for top border).
          * bot_widths (list[int]): Column widths of the grid band immediately
            below this border (yields '┬' junctions; empty for bottom border).
          * left_ch (str): Left border cap ('╭', '├', or '╰').
          * right_ch (str): Right border cap ('╮', '┤', or '╯').
          * fill_ch (str): Horizontal fill glyph (default '─').
          * col (str | None): Border ANSI color (defaults to DARK_GRAY).
          * indent (str): Leading indentation spaces (default '  ').
          * sig (bool): Embed the 1-cell ncrush hexagon marker at index -2
            when True.
          * sig_animated (bool): Animate signature via ncrush_sig() when True.
      - External Sources:
          * Module flag WIDE_AMBIGUOUS and _ASCII_BOX_MAP translation table.

    Objective:
      Draw a pixel-aligned horizontal box border reconciling column divider
      positions between top_widths and bot_widths ('┼' when both align, '┴'
      above only, '┬' below only), automatically downgrading box glyphs to
      ASCII when WIDE_AMBIGUOUS is set and optionally embedding the bottom-
      right ncrush hexagon signature.

    Output:
      - Return (str): Complete ANSI-colored horizontal border line.
      - Side Effects: None (pure string formatting).

    Example Output:
      "  \x1b[38;5;238m╰─────────────────────────────────────\x1b[0m\x1b[38;5;238m⬡\x1b[0m\x1b[38;5;238m─╯\x1b[0m"
    """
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
    if sig and len(chars) >= 3 and chars[-2] == fill_ch:
        body = f'{"".join(chars[:-2])}{RESET}{ncrush_sig(animated=sig_animated)}{col}{chars[-1]}'
    else:
        body = ''.join(chars)
    return f'{indent}{col}{left_ch}{body}{right_ch}{RESET}'


def render_full_span_row(text, total_inner_w, col=None, indent='  ', bg=''):
    """
    Input:
      - Parameters:
          * text (str): Row content spanning the full interior width.
          * total_inner_w (int): Total interior width between outer borders.
          * col (str | None): Vertical border ANSI color (defaults to DARK_GRAY).
          * indent (str): Leading indentation (default '  ').
          * bg (str): Optional full-row background ANSI sequence.
      - External Sources:
          * Module flag WIDE_AMBIGUOUS.

    Objective:
      Render a single full-width boxed row with 1-cell horizontal padding on
      each side and matching left/right vertical box borders.

    Output:
      - Return (str): Complete ANSI-styled full-span boxed row.
      - Side Effects: None (pure string formatting).

    Example Output:
      "  \x1b[38;5;238m│\x1b[0m ~/ncrush                                \x1b[38;5;238m│\x1b[0m"
    """
    if col is None:
        col = DARK_GRAY
    vbar = '|' if WIDE_AMBIGUOUS else '│'
    padded = pad_cell(text, max(0, total_inner_w - 2), 'left', bg=bg)
    return f'{indent}{col}{vbar}{RESET}{bg} {padded} {RESET if bg else ""}{col}{vbar}{RESET}'


def render_grid_row(cells, widths, aligns=None, col=None, indent='  ', selected=False):
    """
    Input:
      - Parameters:
          * cells (list[str]): Cell strings for each column.
          * widths (list[int]): Corresponding target column widths.
          * aligns (list[str] | None): Per-column alignments (default all 'left').
          * col (str | None): Border ANSI color (defaults to DARK_GRAY).
          * indent (str): Leading indentation (default '  ').
          * selected (bool): Apply continuous BG_SEL highlight across all
            cells and inner separators when True.
      - External Sources:
          * Module flag WIDE_AMBIGUOUS and palette BG_SEL/DARK_GRAY.

    Objective:
      Render a multi-column table row enclosed by outer vertical borders and
      internal column dividers, preserving continuous selection background
      highlighting across vertical separators when selected is True.

    Output:
      - Return (str): Complete ANSI-styled multi-column grid row.
      - Side Effects: None (pure string formatting).

    Example Output:
      "  \x1b[38;5;238m│\x1b[0m   ▸ examples/  \x1b[38;5;238m│\x1b[0m      - \x1b[38;5;238m│\x1b[0m 2026-12-18 23:02 \x1b[38;5;238m│\x1b[0m drwxr-xr-x \x1b[38;5;238m│\x1b[0m"
    """
    if col is None:
        col = DARK_GRAY
    vbar = '|' if WIDE_AMBIGUOUS else '│'
    aligns = aligns or ['left'] * len(cells)
    bg = BG_SEL if selected else ''
    sep = f'{RESET}{bg}{col}{vbar}{RESET}{bg}' if selected else f'{col}{vbar}{RESET}'
    inner = sep.join(f'{bg} {pad_cell(c, w, al, bg=bg)} {RESET if bg else ""}'
                     for c, w, al in zip(cells, widths, aligns))
    return f'{indent}{col}{vbar}{RESET}{inner}{col}{vbar}{RESET}'


def find_ncrush_marker(visible_lines):
    """
    Input:
      - Parameters:
          * visible_lines (list[str]): Rendered screen lines currently drawn
            in the alternate screen buffer.
      - External Sources: None.

    Objective:
      Scan visible_lines bottom-up to locate the 1-indexed (row, col) terminal
      cell coordinates of the rightmost '⬡' or '⬢' signature glyph so
      read_key_pulsed() can perform surgical 1-cell cursor updates without
      redrawing the screen.

    Output:
      - Return (tuple[int, int] | None): 1-indexed (row, col) tuple if found,
        or None if no signature glyph appears in visible_lines.
      - Side Effects: None (pure function).

    Example Output:
      (22, 76)
    """
    for r_idx in range(len(visible_lines) - 1, -1, -1):
        plain = ANSI_RE.sub('', visible_lines[r_idx])
        for ch in ('⬡', '⬢'):
            pos = plain.rfind(ch)
            if pos != -1:
                return (r_idx + 1, sum(char_width(c) for c in plain[:pos]) + 1)
    return None


def _parse_key_from_fd(fd):
    """
    Input:
      - Parameters:
          * fd (int): Open cbreak-mode stdin file descriptor ready for reading.
      - External Sources:
          * Raw keystroke bytes read via os.read(fd, 1) and select.select().

    Objective:
      Decode a single keypress or ANSI/VT100 escape sequence (arrows, PgUp,
      PgDn, Esc, Enter, Space, Backspace, Ctrl+C, or literal printable char)
      into a normalized key token string.

    Output:
      - Return (str): Normalized key token (e.g., 'UP', 'DOWN', 'PGDN',
        'ENTER', 'ESC', 'CTRL_C', 'q', '.').
      - Side Effects: Consumes 1 to 4 bytes from fd.

    Example Output:
      "DOWN"
    """
    ch = os.read(fd, 1).decode('utf-8', errors='ignore')
    if ch == '\x1b':
        if select.select([fd], [], [], 0.04)[0]:
            ch2 = os.read(fd, 1).decode('utf-8', errors='ignore')
            if ch2 in ('[', 'O') and select.select([fd], [], [], 0.04)[0]:
                ch3 = os.read(fd, 1).decode('utf-8', errors='ignore')
                if ch3 == 'A': return 'UP'
                if ch3 == 'B': return 'DOWN'
                if ch3 == 'C': return 'RIGHT'
                if ch3 == 'D': return 'LEFT'
                if ch3 in ('5', '6'):
                    if select.select([fd], [], [], 0.02)[0]:
                        os.read(fd, 1)
                    return 'PGUP' if ch3 == '5' else 'PGDN'
        return 'ESC'
    if ch in ('\r', '\n'): return 'ENTER'
    if ch == ' ': return 'SPACE'
    if ch in ('\x7f', '\x08'): return 'BACKSPACE'
    if ch == '\x03': return 'CTRL_C'
    return ch


def read_key_pulsed(timeout=0.5, marker_pos=None, term_size=None):
    """
    Input:
      - Parameters:
          * timeout (float): Seconds to poll before returning None (default 0.5).
          * marker_pos (tuple[int, int] | None): 1-indexed (row, col) of the
            bottom-right hexagon marker for surgical 1-cell pulse updates.
          * term_size (os.terminal_size | None): Previous terminal dimensions
            checked on each 60ms tick to detect resize events.
      - External Sources:
          * sys.stdin file descriptor polled via select.select().
          * Current terminal dimensions via shutil.get_terminal_size().
          * Monotonic clock via time.monotonic().

    Objective:
      Wait up to timeout seconds for a keypress or terminal resize while
      driving the ~16 fps (60ms tick) breathing hexagon animation in-place
      via CSI row;colH writes, using zero background threads.

    Output:
      - Return (str | None): Normalized key token, 'RESIZE' if terminal size
        changed, or None on timeout expiration.
      - Side Effects:
          * Consumes pending keystroke from stdin when available.
          * Writes surgical 1-cell cursor-position ANSI updates to stdout.

    Example Output:
      "ENTER"
    """
    fd = sys.stdin.fileno()
    deadline = time.monotonic() + timeout
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return None
        if select.select([fd], [], [], min(0.06, rem))[0]:
            return _parse_key_from_fd(fd)
        if term_size is not None and shutil.get_terminal_size(term_size) != term_size:
            return 'RESIZE'
        if marker_pos is not None:
            r, c = marker_pos
            sys.stdout.write(f'\033[{r};{c}H{ncrush_sig(animated=True)}')
            sys.stdout.flush()


# ── nls: data ───────────────────────────────────────────────────────────────
def human(n):
    """
    Input:
      - Parameters:
          * n (int | float): Non-negative byte size.
      - External Sources: None.

    Objective:
      Format a raw byte count into a compact binary unit string ('B', 'K',
      'M', 'G', 'T') with 0 decimals for bytes and 1 decimal place for all
      larger units.

    Output:
      - Return (str): Human-readable size string (e.g., '512B', '4.2K').
      - Side Effects: None (pure function).

    Example Output:
      "31.1K"
    """
    for unit in ('B', 'K', 'M', 'G', 'T'):
        if n < 1024 or unit == 'T':
            return f'{n}{unit}' if unit == 'B' else f'{n:.1f}{unit}'
        n /= 1024


def owner(st):
    """
    Input:
      - Parameters:
          * st (os.stat_result): Filesystem lstat/stat result containing
            st_uid and st_gid.
      - External Sources:
          * POSIX user and group databases via stdlib pwd.getpwuid() and
            grp.getgrgid().

    Objective:
      Resolve st.st_uid and st.st_gid to 'user:group' names, falling back
      cleanly to numeric 'uid:gid' on unknown IDs or platforms without pwd/grp.

    Output:
      - Return (str): Owner string formatted as 'user:group' or 'uid:gid'.
      - Side Effects: Read-only NSS/passwd/group database lookup.

    Example Output:
      "user:user"
    """
    try:
        import pwd, grp
        return f'{pwd.getpwuid(st.st_uid).pw_name}:{grp.getgrgid(st.st_gid).gr_name}'
    except Exception:
        # Fail-open when uid/gid is unmapped or pwd/grp is unavailable: display numeric uid:gid instead of crashing.
        return f'{st.st_uid}:{st.st_gid}'


class Entry:
    """Lightweight slotted filesystem entry record caching lstat metadata and symlink targets."""

    __slots__ = ('name', 'path', 'st', 'is_dir', 'is_link', 'target', 'err')

    def __init__(self, path):
        """
        Input:
          - Parameters:
              * self: Uninitialized Entry instance.
              * path (str): Full filesystem path of the entry.
          - External Sources:
              * Read-only filesystem probes: os.lstat(), os.readlink(), and
                os.path.isdir().

        Objective:
          Populate entry display name, lstat metadata (or OS error string on
          permission/stat failure), symlink target path if applicable, and
          directory classification (following symlinks to directories).

        Output:
          - Return (None): Initializes slotted attributes in place.
          - Side Effects: Read-only filesystem metadata syscalls.

        Example Output:
          # Entry('/home/user/src/ncrush/SKILL.md').kind() -> 'file'
        """
        self.path, self.name = path, os.path.basename(path.rstrip('/')) or path
        self.err = self.target = None
        try:
            self.st = os.lstat(path)
        except OSError as e:
            self.st, self.err = None, e.strerror
        self.is_link = bool(self.st and stat.S_ISLNK(self.st.st_mode))
        if self.is_link:
            try:
                self.target = os.readlink(path)
            except OSError:
                pass
        self.is_dir = os.path.isdir(path)

    def kind(self):
        """
        Input:
          - Parameters:
              * self: Entry instance.
          - External Sources: None (inspects cached lstat mode and flags).

        Objective:
          Classify the entry into a human-readable type label for the L1
          preview strip and L2 focus card.

        Output:
          - Return (str): One of 'directory', 'symlink', 'file', or 'special'.
          - Side Effects: None (pure method).

        Example Output:
          "directory"
        """
        if self.is_dir: return 'directory'
        if self.is_link: return 'symlink'
        if self.st and stat.S_ISREG(self.st.st_mode): return 'file'
        return 'special'


def list_dir(path, hidden):
    """
    Input:
      - Parameters:
          * path (str): Directory path to enumerate.
          * hidden (bool): Include dot-prefixed entries when True.
      - External Sources:
          * Read-only directory listing via os.listdir(path) and Entry lstat.

    Objective:
      Read directory entries, optionally exclude dotfiles, wrap each item in
      an Entry, and sort directories first then case-insensitive name order.
      Return an empty list plus the OS error string if path cannot be read.

    Output:
      - Return (tuple[list[Entry], str | None]): (sorted_entries, error_str).
      - Side Effects: Read-only os.listdir() and per-entry lstat() calls.

    Example Output:
      ([<Entry examples>, <Entry README.md>], None)
    """
    try:
        names = os.listdir(path)
    except OSError as e:
        return [], e.strerror
    if not hidden:
        names = [n for n in names if not n.startswith('.')]
    ents = [Entry(os.path.join(path, n)) for n in names]
    ents.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return ents, None


def name_cell(e):
    """
    Input:
      - Parameters:
          * e (Entry): Filesystem entry to style for column 0.
      - External Sources:
          * Active theme ANSI globals (BLUE, MAGENTA, GREEN, WHITE, GRAY,
            BOLD, RESET).

    Objective:
      Format the Name column cell with semantic color and type indicator:
      bold blue '▸ name/' for directories, magenta '  name → target' for
      symlinks, green '  name*' for executables, and native foreground for
      regular files.

    Output:
      - Return (str): ANSI-styled name cell string.
      - Side Effects: None (pure function).

    Example Output:
      "\x1b[38;5;111m\x1b[1m▸ examples/\x1b[0m"
    """
    if e.is_dir: return f'{BLUE}{BOLD}▸ {e.name}/{RESET}'
    if e.is_link: return f'{MAGENTA}  {e.name}{GRAY} → {e.target}{RESET}'
    if e.st and e.st.st_mode & 0o111: return f'{GREEN}  {e.name}*{RESET}'
    return f'{WHITE}  {e.name}{RESET}'


def row_cells(e):
    """
    Input:
      - Parameters:
          * e (Entry): Filesystem entry to render into 4 grid columns.
      - External Sources:
          * Local timezone conversion via datetime.fromtimestamp().

    Objective:
      Build the 4-element cell list [Name, Size, Modified, Mode] for a grid
      row. Displays '-' for directory sizes and renders red OS error text in
      the Mode column if lstat failed.

    Output:
      - Return (list[str]): 4 ANSI-styled cell strings matching compute_layout().
      - Side Effects: None (pure function).

    Example Output:
      ["  README.md", "3.3K", "2026-12-18 22:54", "-rw-r--r--"]
    """
    if e.st is None:
        return [name_cell(e), f'{GRAY}-{RESET}', f'{GRAY}-{RESET}', f'{RED}{e.err}{RESET}']
    size = '-' if e.is_dir else human(e.st.st_size)
    mtime = datetime.fromtimestamp(e.st.st_mtime).strftime('%Y-%m-%d %H:%M')
    return [name_cell(e), f'{GRAY}{size}{RESET}', f'{GRAY}{mtime}{RESET}', f'{GRAY}{stat.filemode(e.st.st_mode)}{RESET}']


# ── nls: layout & rendering ─────────────────────────────────────────────────
def compute_layout(cols):
    """
    Input:
      - Parameters:
          * cols (int): Current terminal width in columns.
      - External Sources: None.

    Objective:
      Compute the outer box interior width dynamically across the full terminal
      width (floor 60 cols, zero hardcoded upper cap) and exact 4-column width
      vector [Name, Size(8), Modified(16), Mode(10)] such that
      sum(widths) + 2*4 + 3 == inner_w for pixel-exact box alignment.

    Output:
      - Return (tuple[int, list[int]]): (inner_w, [name_w, 8, 16, 10]).
      - Side Effects: None (pure function).

    Example Output:
      (94, [49, 8, 16, 10])
    """
    inner_w = max(60, cols - 6)
    fixed = [8, 16, 10]
    n = len(fixed) + 1
    name_w = inner_w - sum(fixed) - (2 * n + (n - 1))
    return inner_w, [name_w] + fixed


class State:
    """Mutable navigation state tracking L0/L1 directory stack, cursor/scroll, and L2 focus card."""

    def __init__(self, root, hidden):
        """
        Input:
          - Parameters:
              * self: Uninitialized State instance.
              * root (str): Resolved initial directory path (L0 root).
              * hidden (bool): Initial dotfiles visibility flag.
          - External Sources:
              * Initial directory listing via self.reload().

        Objective:
          Initialize the breadcrumb directory stack at [root], reset cursor
          and viewport scroll indices to 0, clear L2 detail focus, and load
          initial directory entries.

        Output:
          - Return (None): Initializes State fields in place.
          - Side Effects: Reads initial directory via list_dir().

        Example Output:
          # State('/home/user/src/ncrush', False).cwd -> '/home/user/src/ncrush'
        """
        self.root, self.hidden = root, hidden
        self.stack = [root]          # L0 = stack[0]; deeper = L1
        self.cur = 0
        self.top = 0
        self.detail = None           # Entry when at L2
        self.reload()

    @property
    def cwd(self):
        """
        Input:
          - Parameters:
              * self: State instance.
          - External Sources: None.

        Objective:
          Return the currently focused directory path at the top of self.stack.

        Output:
          - Return (str): Active directory path.
          - Side Effects: None (pure property).

        Example Output:
          "/home/user/src/ncrush/examples"
        """
        return self.stack[-1]

    @property
    def has_up(self):
        """
        Input:
          - Parameters:
              * self: State instance.
          - External Sources: None.

        Objective:
          Indicate whether the user has drilled down into an L1 subdirectory
          below root (len(self.stack) > 1), enabling the synthetic '..' row.

        Output:
          - Return (bool): True when stack depth exceeds 1; False at L0 root.
          - Side Effects: None (pure property).

        Example Output:
          True
        """
        return len(self.stack) > 1

    def reload(self):
        """
        Input:
          - Parameters:
              * self: State instance.
          - External Sources:
              * Read-only directory enumeration via list_dir(self.cwd, self.hidden).

        Objective:
          Refresh self.entries and self.err from disk for the active directory
          and clamp self.cur within valid row bounds.

        Output:
          - Return (None): Updates entries, err, and cur in place.
          - Side Effects: Read-only filesystem listing via list_dir().

        Example Output:
          # self.entries refreshed with latest directory contents
        """
        self.entries, self.err = list_dir(self.cwd, self.hidden)
        self.cur = max(0, min(self.cur, self.nrows() - 1))

    def nrows(self):
        """
        Input:
          - Parameters:
              * self: State instance.
          - External Sources: None.

        Objective:
          Compute total selectable rows in the active directory view, counting
          the synthetic '..' parent row at index 0 whenever has_up is True.

        Output:
          - Return (int): Total row count (>= 0).
          - Side Effects: None (pure method).

        Example Output:
          6
        """
        return len(self.entries) + (1 if self.has_up else 0)

    def entry_at(self, i):
        """
        Input:
          - Parameters:
              * self: State instance.
              * i (int): 0-based visible row index.
          - External Sources: None.

        Objective:
          Map row index i to its Entry object, returning None for row 0 when
          has_up is True (representing the synthetic '..' back row).

        Output:
          - Return (Entry | None): Entry at row i, or None for the '..' row.
          - Side Effects: None (pure method).

        Example Output:
          None
        """
        if self.has_up:
            return None if i == 0 else self.entries[i - 1]
        return self.entries[i]


def short(p):
    """
    Input:
      - Parameters:
          * p (str): Absolute filesystem path.
      - External Sources:
          * Current user home directory via os.path.expanduser('~').

    Objective:
      Abbreviate paths inside the current user's home directory with a
      leading '~' for compact breadcrumb and banner display.

    Output:
      - Return (str): Home-shortened path or original path if outside home.
      - Side Effects: None (read-only home path lookup).

    Example Output:
      "~/projects"
    """
    home = os.path.expanduser('~')
    return '~' + p[len(home):] if p == home or p.startswith(home + os.sep) else p


def build_lines(s, cols, rows, static=False):
    """
    Input:
      - Parameters:
          * s (State): Active explorer navigation state.
          * cols (int): Terminal width in columns.
          * rows (int): Terminal height in rows (10**6 in static mode).
          * static (bool): Suppress key hints, selection highlight, and live
            signature animation when True (default False).
      - External Sources:
          * Hostname via socket.gethostname() and wall-clock time via
            datetime.now() for the footer bar.
          * Owner/stat metadata from Entry objects in s.

    Objective:
      Build the complete list of ANSI-formatted display lines for the current
      frame: top breadcrumb bar, either the L2 file metadata focus card (when
      s.detail is set) or the L0/L1 directory grid with viewport scrolling,
      synthetic '..' back row, 2-line preview strip, bottom border with
      embedded hexagon signature, and summary footer.

    Output:
      - Return (list[str]): Ordered screen lines ready for static printing or
        alternate-screen drawing.
      - Side Effects: Clamps s.top viewport scroll offset to keep s.cur visible.

    Example Output:
      ["  nls v1.1.0  │  Overview", "  ╭──────...──────╮", ..., "  ╰──────...────⬡─╯", "  ■ 1 dirs  ■ 4 files ..."]
    """
    # Step 1: Compute layout geometry and render top header bar + opening border
    inner_w, W = compute_layout(cols)
    full = [inner_w - 2]
    A = ['left', 'right', 'left', 'left']
    sig_anim = not static

    # top bar
    crumb_parts = ['Overview'] + [os.path.basename(p.rstrip('/')) or '/' for p in s.stack[1:]]
    if s.detail: crumb_parts.append(s.detail.name)
    crumb = f' {DARK_GRAY}❯{RESET} '.join(f'{CYAN if i == len(crumb_parts) - 1 else GRAY}{c}{RESET}'
                                          for i, c in enumerate(crumb_parts))
    hints = '↑↓ move  ⏎ open  b back  . hidden  q quit'
    top = (f'  {BOLD}{CYAN}nls{RESET} {GRAY}v{VERSION}{RESET}  {DARK_GRAY}│{RESET}  {crumb}'
           + ('' if static else f'  {DARK_GRAY}│{RESET}  {GRAY}{hints}{RESET}'))

    out = [truncate_ansi(top, cols - 1), render_junction_line([], full, '╭', '╮')]

    # Step 2: Render L2 file metadata focus card when an entry is opened
    if s.detail:  # ── L2: focus card
        e = s.detail
        out.append(render_full_span_row(f'{BOLD}{e.name}{RESET}  {GRAY}{e.kind()}{RESET}', inner_w))
        out.append(render_junction_line(full, full, '├', '┤'))
        st = e.st
        rows_ = [('Path', short(e.path)),
                 ('Size', f'{human(st.st_size)}  ({st.st_size:,} bytes)' if st else '-'),
                 ('Mode', f'{stat.filemode(st.st_mode)}  ({st.st_mode & 0o7777:04o})' if st else '-'),
                 ('Owner', owner(st) if st else '-'),
                 ('Modified', datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M:%S') if st else '-'),
                 ('Links', str(st.st_nlink) if st else '-')]
        if e.target: rows_.append(('Target', e.target))
        for k, v in rows_:
            out.append(render_full_span_row(f'{GRAY}{k:<9}{RESET}{WHITE}{v}{RESET}', inner_w))
        out.append(render_junction_line(full, full, '├', '┤'))
        out.append(render_full_span_row(f'{CYAN}{BOLD}[ Back ]{RESET}', inner_w))
        out.append(render_junction_line(full, [], '╰', '╯', sig=True, sig_animated=sig_anim))
        out.append(f'  {GRAY}{short(s.cwd)}{RESET}')
        return out[:rows] if not static else out

    # Step 3: Render L0/L1 directory banner, column headers, and scrolled entry rows
    # ── L0 / L1: grid
    banner = f'{BOLD}{short(s.cwd)}{RESET}'
    if s.err: banner += f'  {RED}■ ERR {s.err}{RESET}'
    out.append(render_full_span_row(banner, inner_w))
    out.append(render_junction_line(full, W, '├', '┤'))
    out.append(render_grid_row([f'{GRAY}{h}{RESET}' for h in ('Name', 'Size', 'Modified', 'Mode')], W, A))
    out.append(render_junction_line(W, W if s.nrows() else full, '├', '┤'))

    n = s.nrows()
    chrome = 12
    view = n if static else max(3, rows - chrome)
    if s.cur < s.top: s.top = s.cur
    if s.cur >= s.top + view: s.top = s.cur - view + 1
    top_i = 0 if static else s.top
    for i in range(top_i, min(n, top_i + view)):
        sel = (i == s.cur) and not static
        e = s.entry_at(i)
        cells = ([f'{BLUE}{BOLD}.. {RESET}{GRAY}(back to overview){RESET}' if len(s.stack) == 2 else f'{BLUE}{BOLD}..{RESET}',
                  '', '', ''] if e is None else row_cells(e))
        cells[0] = row_prefix(sel) + cells[0]
        out.append(render_grid_row(cells, W, A, selected=sel))
    if n == 0:
        out.append(render_full_span_row(f'{GRAY}(empty){RESET}', inner_w))

    # Step 4: Render 2-line selection preview strip and signed bottom border
    out.append(render_junction_line(W if n else full, full, '├', '┤'))

    # preview strip
    e = s.entry_at(min(s.cur, n - 1)) if n and not static else None
    if e is not None and e.st is not None:
        p1 = f'{GRAY}path{RESET}  {WHITE}{short(e.path)}{RESET}'
        p2 = f'{GRAY}{e.kind()}  ·  {owner(e.st)}  ·  {e.st.st_size:,} bytes{RESET}'
    elif e is None and not static and s.has_up:
        p1 = f'{GRAY}path{RESET}  {WHITE}{short(os.path.dirname(s.cwd))}{RESET}'
        p2 = f'{GRAY}parent directory  ·  ⏎ to go back{RESET}'
    else:
        p1 = f'{GRAY}{len(s.entries)} entries{RESET}'
        p2 = ''
    out.append(render_full_span_row(p1, inner_w))
    out.append(render_full_span_row(p2, inner_w))
    out.append(render_junction_line(full, [], '╰', '╯', sig=True, sig_animated=sig_anim))

    # Step 5: Append directory/file totals and host/clock footer line
    # footer
    nd = sum(1 for x in s.entries if x.is_dir)
    nf = len(s.entries) - nd
    total = sum(x.st.st_size for x in s.entries if x.st and not x.is_dir)
    foot = (f'  {GREEN}■ {nd} dirs{RESET}  {CYAN}■ {nf} files{RESET}  {GRAY}{human(total)}{RESET}'
            f'  {DARK_GRAY}│{RESET}  {GRAY}{socket.gethostname()}  {datetime.now():%H:%M:%S}'
            f'{"  +hidden" if s.hidden else ""}{RESET}')
    out.append(foot)
    return out


# ── nls: interactive loop ───────────────────────────────────────────────────
def run_tui(s):
    """
    Input:
      - Parameters:
          * s (State): Initialized explorer state for interactive navigation.
      - External Sources:
          * Interactive TTY stdin/stdout, termios settings, terminal size via
            shutil.get_terminal_size(), and POSIX SIGINT/SIGTERM signals.
          * Read-only directory access checks via os.access() and
            os.path.realpath() when drilling into subdirectories.

    Objective:
      Enter the terminal alternate screen buffer in cbreak mode, render frames
      via build_lines(), pulse the bottom-right hexagon signature in-place via
      read_key_pulsed(), handle navigation/drill-down/hidden-toggle/refresh
      keys, and guarantee clean restoration of terminal attributes, cursor
      visibility, and normal screen buffer on quit or signal.

    Output:
      - Return (None): Returns cleanly when the user quits ('q' or Ctrl+C),
        or exits with status 0 via SIGINT/SIGTERM handler.
      - Side Effects:
          * Switches terminal to alternate screen buffer and cbreak input.
          * Registers SIGINT/SIGTERM signal handlers.
          * Writes full frames and 1-cell pulse updates to stdout.

    Example Output:
      # Enters alternate-screen ncrush TUI and returns None upon pressing 'q'.
    """
    # Step 1: Snapshot terminal state, install signal handlers, and enter alt-screen
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)

    def restore(*_):
        """Restore saved termios settings, cursor visibility, and normal screen buffer."""
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except Exception:
            # Fail-open during terminal teardown: still emit cursor/alt-screen restore sequences if tcsetattr fails.
            pass
        sys.stdout.write('\033[?25h\033[?1049l')
        sys.stdout.flush()

    def on_signal(*_):
        """Cleanly restore terminal state on SIGINT/SIGTERM and exit 0."""
        restore()
        sys.exit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    sys.stdout.write('\033[?1049h\033[?25l')

    # Step 2: Run cbreak render/pulse/dispatch event loop with guaranteed cleanup
    try:
        tty.setcbreak(fd)
        while True:
            size = shutil.get_terminal_size((100, 30))
            lines = build_lines(s, size.columns, size.lines)[:size.lines]
            sys.stdout.write('\033[H' + ''.join(l + '\033[K\r\n' for l in lines).rstrip('\r\n') + '\033[J')
            sys.stdout.flush()
            marker = find_ncrush_marker(lines)
            key = None
            while key is None:
                key = read_key_pulsed(0.5, marker, size)
            if key == 'RESIZE': continue
            n = s.nrows()
            if key in ('q', 'CTRL_C'):
                break
            if s.detail:
                if key in ('ENTER', 'b', 'ESC', 'BACKSPACE', 'LEFT', 'SPACE'):
                    s.detail = None
                continue
            if key in ('UP', 'k'): s.cur = max(0, s.cur - 1)
            elif key in ('DOWN', 'j'): s.cur = min(max(0, n - 1), s.cur + 1)
            elif key == 'PGUP': s.cur = max(0, s.cur - 10)
            elif key == 'PGDN': s.cur = min(max(0, n - 1), s.cur + 10)
            elif key == 'r': s.reload()
            elif key == '.':
                s.hidden = not s.hidden; s.cur = 0; s.top = 0; s.reload()
            elif key in ('b', 'ESC', 'BACKSPACE', 'LEFT'):
                if s.has_up: s.stack.pop(); s.cur = s.top = 0; s.reload()
            elif key in ('ENTER', 'RIGHT') and n:
                e = s.entry_at(s.cur)
                if e is None:
                    s.stack.pop(); s.cur = s.top = 0; s.reload()
                elif e.is_dir and os.access(e.path, os.R_OK | os.X_OK):
                    s.stack.append(os.path.realpath(e.path)); s.cur = s.top = 0; s.reload()
                elif not e.is_dir and key == 'ENTER':
                    s.detail = e
    finally:
        restore()


def main():
    """
    Input:
      - Parameters: None.
      - External Sources:
          * sys.argv flags (-h/--help, -s/--static, -a) and optional PATH.
          * TTY checks via sys.stdin.isatty() and sys.stdout.isatty().
          * Target path validation via os.path.expanduser(),
            os.path.realpath(), and os.path.isdir().

    Objective:
      Parse CLI flags, validate the target directory (defaulting to '.'),
      apply the detected ncrush terminal theme (or dark when piped), and
      dispatch either static stdout rendering or the interactive alt-screen
      TUI loop.

    Output:
      - Return (int): Exit status 0 on success, or 2 if PATH is not a
        directory.
      - Side Effects:
          * Prints help, error, or static box output to stdout/stderr.
          * Launches run_tui() on interactive TTYs.

    Example Output:
      0
    """
    args = sys.argv[1:]
    if '-h' in args or '--help' in args:
        print(__doc__); return 0
    static = '-s' in args or '--static' in args or not sys.stdout.isatty()
    hidden = '-a' in args
    paths = [a for a in args if not a.startswith('-')]
    root = os.path.realpath(os.path.expanduser(paths[0] if paths else '.'))
    if not os.path.isdir(root):
        print(f'nls: {root}: not a directory', file=sys.stderr); return 2
    apply_ncrush_theme(None if sys.stdout.isatty() else 'dark')
    s = State(root, hidden)
    if static or not sys.stdin.isatty():
        cols = shutil.get_terminal_size((100, 30)).columns
        print('\n'.join(build_lines(s, cols, 10**6, static=True)))
        return 0
    run_tui(s)
    return 0


if __name__ == '__main__':
    sys.exit(main())
