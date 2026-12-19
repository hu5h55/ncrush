#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""nmc2 — ncrush dual-pane file manager with letter keys, Space multi-select & bottom checkpoints.

Purpose:
  Provide an interactive, zero-dependency dual-pane terminal file manager built
  on the ncrush v1.2.0 visual system (adaptive light/dark theme, exact cell-width
  ANSI alignment, rounded box-drawing chrome, live Braille progress bars, and a
  breathing bottom-right marker). Supports both interactive POSIX TTY sessions
  and non-interactive static snapshots.

Architecture & Data Flow:
  1. CLI entrypoint main() parses paths, display flags, and TTY availability,
     then constructs NcrushMC2 with two Pane models.
  2. Each Pane scans its resolved directory with os.scandir(), applies dotfile
     and substring filters, tracks cursor/scroll positions, and manages Space
     multi-selection marks.
  3. NcrushMC2.run() switches stdin to raw mode on the alternate screen buffer,
     draws dual-pane frames via render()/draw(), pulses the bottom-right marker
     while polling input (_read_key_with_pulse), and routes keystrokes through
     handle_key() and _handle_popup_key().
  4. Mutating actions (copy, move, delete, mkdir) open a full-span bottom
     checkpoint Popup showing affected items, conflict counts, and explicit
     confirmation buttons before _execute_popup() performs filesystem I/O.

External Dependencies & Touchpoints:
  - Runtime: Python 3.9+ standard library only (POSIX Linux/macOS terminals).
  - Environment variables: NCRUSH_THEME, NCRUSH_WIDE_AMBIGUOUS, COLORTERM,
    TERM_PROGRAM, TERM, STY, TMUX, COLORFGBG, VISUAL, EDITOR.
  - Terminal devices: sys.stdin, sys.stdout, sys.stderr, and /dev/tty (for
    optional OSC 11 background color probing).
  - Filesystem: Directory listing and lstat/stat metadata reads; read-only file
    reads up to 4 MiB in the inline viewer; copy/move/delete/mkdir writes only
    after explicit confirmation.
  - Subprocess: Optional invocation of the user's editor ($VISUAL, $EDITOR, or
    fallback nano/vim/vi/emacs -nw) when editing a file.

Security & Trust Boundaries:
  - Privileges: Strictly unprivileged; runs under caller UID/GID and never
    invokes sudo or privilege elevation.
  - Subprocess safety: Editor invocation uses subprocess.run() with shell=False
    (default) and an explicit argv list produced by shlex.split(editor) plus the
    selected file path; no shell expansion occurs.
  - File system writes: Strictly read-only during navigation, filtering, inline
    viewing, and static snapshots. Mutations occur exclusively inside
    NcrushMC2._execute_popup() after explicit bottom-checkpoint confirmation.
    Delete checkpoints default focus to Cancel; copy/move refuse identical
    source/destination paths and recursive directory-into-self transfers.
  - Terminal safety: Displayed filenames, paths, filter queries, and status
    messages pass through safe_display() to escape control bytes and prevent
    terminal escape-sequence injection.
  - Network egress & privacy: Completely offline; zero network sockets or calls.
  - Secret handling: Never reads, prints, logs, or exports credentials or keys.

Exit Codes:
  - 0: Clean exit after interactive quit (q/Q/F10/Ctrl+C/SIGTERM) or --static
    snapshot output.
  - 2: Interactive mode requested without TTY stdin/stdout, or invalid CLI
    arguments rejected by argparse.

Usage:
  nmc2 [LEFT] [RIGHT] [-a|--all] [-s|--static] [--theme dark|light] [--wide-ambiguous]

Keys:
  ↑/↓ j/k        Move cursor               Tab            Switch active pane
  PgUp/PgDn      Page jump                 Home/End       First / last entry
  Enter / →      Open dir / view file      Backspace / ←  Parent directory
  Space          Toggle mark (+ move down) a              Mark all / clear all
  x / Esc        Clear marks / filter      /              Quick substring filter
  v              View file                 e              Edit file ($EDITOR)
  c              Copy marked / current     m              Move / rename marked / current
  n              New directory (mkdir)     d              Delete marked / current
  .              Toggle hidden dotfiles    s              Swap left & right panes
  r / Ctrl+L     Refresh both panes        ?              Keyboard help
  q / Ctrl+C     Quit
"""
from __future__ import annotations

import argparse
import math
import os
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import termios
import time
import tty
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

VERSION = "1.0.0"

# ── ncrush v1.2.0 core (adaptive theme, width, box chrome, breathing ⬡/⬢) ───
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
OSC11_RE = re.compile(r"rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)")
SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

THEMES = {
    "dark": {
        "RED": "\033[38;5;203m", "GREEN": "\033[38;5;150m",
        "YELLOW": "\033[38;5;221m", "BLUE": "\033[38;5;111m",
        "CYAN": "\033[38;5;117m", "MAGENTA": "\033[38;5;183m",
        "GRAY": "\033[38;5;245m", "DARK_GRAY": "\033[38;5;238m",
        "WHITE": "\033[39m", "BG_SEL": "\033[48;5;236m",
        "SIG_LO": 28, "SIG_HI": 78,
    },
    "light": {
        "RED": "\033[38;5;160m", "GREEN": "\033[38;5;28m",
        "YELLOW": "\033[38;5;136m", "BLUE": "\033[38;5;25m",
        "CYAN": "\033[38;5;31m", "MAGENTA": "\033[38;5;127m",
        "GRAY": "\033[38;5;242m", "DARK_GRAY": "\033[38;5;250m",
        "WHITE": "\033[39m", "BG_SEL": "\033[48;5;254m",
        "SIG_LO": 232, "SIG_HI": 168,
    },
}
P = THEMES["dark"]
WIDE_AMBIGUOUS = os.environ.get("NCRUSH_WIDE_AMBIGUOUS", "").strip().lower() in {"1", "true", "yes"}
BOX = dict(zip("╭╮╰╯│─├┤┬┴┼", "++++|-+++++"))


def supports_truecolor() -> bool:
    """
    Input:
      - Parameters: None.
      - External Sources:
          * Environment variables: TERM_PROGRAM, TERM, COLORTERM.

    Objective:
      Determine whether the active terminal emulator supports 24-bit RGB
      truecolor ANSI escape sequences (SGR 38;2;R;G;B) so ncrush_sig() can
      choose between 24-bit and 256-color grayscale rendering.
      Processing rules:
        1. Return False immediately for Apple_Terminal or empty/dumb TERM.
        2. Return True if COLORTERM (lowercased) is 'truecolor' or '24bit'.
        3. Otherwise return True only for known truecolor TERM_PROGRAM values.

    Output:
      - Return (bool): True if 24-bit color escapes are safe to emit; False to
        fall back to 256-color ANSI codes.
      - Side Effects: None (read-only environment lookup).

    Example Output:
      True   # when COLORTERM='truecolor' and TERM='xterm-256color'
      False  # when TERM_PROGRAM='Apple_Terminal'
    """
    if os.environ.get("TERM_PROGRAM") == "Apple_Terminal" or os.environ.get("TERM", "") in ("", "dumb"):
        return False
    ct = os.environ.get("COLORTERM", "").lower()
    if ct in ("truecolor", "24bit"):
        return True
    return os.environ.get("TERM_PROGRAM", "") in (
        "iTerm.app", "WezTerm", "vscode", "ghostty", "Alacritty", "kitty", "Hyper",
    )


def parse_osc11_luminance(response: str) -> Optional[float]:
    """
    Input:
      - Parameters:
          * response (str): Raw ASCII response decoded from a terminal OSC 11
            background color query (e.g. '\\x1b]11;rgb:1e1e/1e1e/2e2e\\x07').
      - External Sources: None.

    Objective:
      Extract the hexadecimal RGB channels from an OSC 11 terminal reply and
      compute Rec. 709 relative luminance in [0.0, 1.0] to classify dark versus
      light terminal backgrounds.
      Processing rules:
        1. Match OSC11_RE ('rgb:R/G/B' with variable hex digit width per channel).
        2. Normalize each channel against (16 ** len(part)) - 1 so 4-, 8-, 12-,
           and 16-bit hex channels scale uniformly to [0.0, 1.0].
        3. Return 0.2126*R + 0.7152*G + 0.0722*B, or None if no match is found.

    Output:
      - Return (Optional[float]): Normalized luminance in [0.0, 1.0], or None
        when response does not contain a valid rgb:R/G/B payload.
      - Side Effects: None (pure function).

    Example Output:
      0.119532  # dark background 'rgb:1e1e/1e1e/2e2e'
      0.980392  # light background 'rgb:fafa/fafa/fafa'
      None      # unparseable or empty reply
    """
    match = OSC11_RE.search(response)
    if not match:
        return None
    rgb = [int(part, 16) / max(1, (16 ** len(part)) - 1) for part in match.groups()]
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def detect_theme(timeout: float = 0.12) -> str:
    """
    Input:
      - Parameters:
          * timeout (float): Maximum seconds to wait for an OSC 11 terminal
            background query response (default 0.12; capped to 0.04 inside tmux).
      - External Sources:
          * Environment variables: NCRUSH_THEME, TERM, STY, TMUX, COLORFGBG.
          * Terminal streams / device: sys.stdin, sys.stderr, or /dev/tty
            (opened O_RDWR | O_NOCTTY when stdio is redirected) via termios,
            os.write, select.select, and os.read.

    Objective:
      Auto-detect whether the host terminal uses a 'light' or 'dark' background
      so palette contrast remains legible across terminal emulators, tmux, GNU
      screen, and redirected pipelines.
      Processing rules:
        1. Honor explicit NCRUSH_THEME='dark'|'light' override immediately.
        2. When TERM is interactive and not plain GNU screen (where OSC 11 can
           leak), temporarily disable ECHO/ICANON, send OSC 11 query, read until
           BEL/ST or timeout, restore termios in finally, and return 'light' if
           luminance >= 0.5 else 'dark'.
        3. Fall back to COLORFGBG background index (7, 15, or 244..255 -> light).
        4. Default safely to 'dark' on any probe error or unsupported terminal.

    Output:
      - Return (str): Either 'dark' or 'light' (guaranteed key in THEMES).
      - Side Effects: Temporarily toggles ECHO/ICANON on the controlling TTY,
        writes the 7-byte OSC 11 query sequence, and restores original termios
        settings and closes /dev/tty if opened.

    Example Output:
      'dark'
      'light'
    """
    # Step 1: Honor explicit environment override before touching any TTY
    forced = os.environ.get("NCRUSH_THEME", "").strip().lower()
    if forced in THEMES:
        return forced

    # Step 2: Classify terminal multiplexer context and effective probe timeout
    term = os.environ.get("TERM", "")
    in_screen = bool(os.environ.get("STY")) or term.startswith("screen")
    in_tmux = bool(os.environ.get("TMUX"))
    eff_timeout = min(timeout, 0.04) if in_tmux else timeout

    # Step 3: Perform non-blocking OSC 11 background luminance probe when safe
    if term not in ("", "dumb") and not (in_screen and not in_tmux):
        in_fd = out_fd = None
        close_fd = False
        try:
            if sys.stdin.isatty() and sys.stderr.isatty():
                in_fd, out_fd = sys.stdin.fileno(), sys.stderr.fileno()
            else:
                in_fd = out_fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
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
                os.write(out_fd, b"\033]11;?\007")
                data = bytearray()
                deadline = time.monotonic() + eff_timeout
                while time.monotonic() < deadline:
                    rem = deadline - time.monotonic()
                    ready, _, _ = select.select([in_fd], [], [], min(0.02, max(0.001, rem)))
                    if not ready:
                        if b"\007" in data or b"\033\\" in data:
                            break
                        continue
                    chunk = os.read(in_fd, 256)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if b"\007" in data or b"\033\\" in data:
                        break
                lum = parse_osc11_luminance(data.decode("ascii", errors="ignore"))
                if lum is not None:
                    return "light" if lum >= 0.5 else "dark"
            except (OSError, termios.error, ValueError):
                pass
            finally:
                if old is not None:
                    try:
                        termios.tcsetattr(in_fd, termios.TCSANOW, old)
                    except (OSError, termios.error):
                        pass
                if close_fd:
                    try:
                        os.close(in_fd)
                    except OSError:
                        pass

    # Step 4: Fall back to COLORFGBG heuristic, defaulting to 'dark'
    colorfgbg = os.environ.get("COLORFGBG", "")
    if ";" in colorfgbg:
        try:
            bg = int(colorfgbg.rsplit(";", 1)[-1])
            if bg in (7, 15) or 244 <= bg <= 255:
                return "light"
        except ValueError:
            pass
    return "dark"


def set_theme(name: Optional[str] = None) -> str:
    """
    Input:
      - Parameters:
          * name (Optional[str]): Explicit theme name ('dark' or 'light'), or
            None to auto-detect via detect_theme().
      - External Sources:
          * Indirectly calls detect_theme() (environment variables and optional
            TTY OSC 11 probe) when name is None or not in THEMES.

    Objective:
      Select the active color palette and bind the module-level global P to the
      chosen entry in THEMES so all rendering helpers emit consistent colors.

    Output:
      - Return (str): The resolved theme name ('dark' or 'light').
      - Side Effects: Mutates module global P (and may perform TTY probing via
        detect_theme() when name is omitted).

    Example Output:
      'dark'
      'light'
    """
    global P
    chosen = name if name in THEMES else detect_theme()
    P = THEMES[chosen]
    return chosen


def char_width(ch: str) -> int:
    """
    Input:
      - Parameters:
          * ch (str): Single Unicode code point to measure.
      - External Sources:
          * Module global WIDE_AMBIGUOUS (bool) controlling East Asian Ambiguous
            character width handling.

    Objective:
      Compute the terminal cell width (0, 1, or 2 columns) of a single Unicode
      character using Unicode combining class and East Asian Width properties so
      table borders stay aligned with CJK and combining glyphs.
      Processing rules:
        1. Return 0 for Unicode combining marks.
        2. Return 2 for Wide ('W'), Fullwidth ('F'), or Ambiguous ('A') when
           WIDE_AMBIGUOUS is True.
        3. Return 1 for all other characters.

    Output:
      - Return (int): Terminal column width in {0, 1, 2}.
      - Side Effects: None (pure function of ch and WIDE_AMBIGUOUS).

    Example Output:
      1  # char_width('a')
      2  # char_width('漢')
      0  # char_width('\\u0301')
    """
    if unicodedata.combining(ch):
        return 0
    ea = unicodedata.east_asian_width(ch)
    return 2 if ea in ("W", "F") or (WIDE_AMBIGUOUS and ea == "A") else 1


def vis_len(text: str) -> int:
    """
    Input:
      - Parameters:
          * text (str): Plain or ANSI-escaped string to measure.
      - External Sources:
          * Module globals ANSI_RE and WIDE_AMBIGUOUS (via char_width()).

    Objective:
      Calculate the visible terminal column width of text after stripping all
      ANSI CSI SGR escape sequences.

    Output:
      - Return (int): Total visible terminal cell count (>= 0).
      - Side Effects: None (pure function).

    Example Output:
      4  # vis_len('\\x1b[38;5;117mnmc2\\x1b[0m')
      4  # vis_len('東京')
    """
    return sum(char_width(ch) for ch in ANSI_RE.sub("", text))


def safe_display(value: object) -> str:
    """
    Input:
      - Parameters:
          * value (object): Arbitrary value (e.g. filename, Path, error string)
            converted via str(value) before sanitization.
      - External Sources: None.

    Objective:
      Sanitize untrusted text for terminal output by escaping tabs, newlines,
      and non-printable control characters so malicious filenames cannot inject
      ANSI/OSC escape sequences or corrupt frame row counts.
      Processing rules:
        1. Replace '\\t' with literal '\\\\t' and '\\r'/'\\n' with literal '\\\\n'.
        2. Preserve printable characters verbatim.
        3. Format non-printable code points <= 0xFF as '\\\\xNN' and > 0xFF as
           '\\\\uNNNN'.

    Output:
      - Return (str): Single-line printable string safe for terminal rendering.
      - Side Effects: None (pure function).

    Example Output:
      'readme.txt'
      'bad\\x1b[31mname\\nline2'
    """
    out = []
    for ch in str(value):
        if ch == "\t":
            out.append("\\t")
        elif ch in ("\r", "\n"):
            out.append("\\n")
        elif ch.isprintable():
            out.append(ch)
        else:
            code = ord(ch)
            out.append(f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}")
    return "".join(out)


def visible_text(text: str, width: int, ellipsis: str = "..") -> str:
    """
    Input:
      - Parameters:
          * text (str): Plain text without ANSI escape sequences.
          * width (int): Exact target terminal column width.
          * ellipsis (str): Truncation suffix appended when text overflows
            width (default '..').
      - External Sources:
          * Module global WIDE_AMBIGUOUS (indirectly via char_width()).

    Objective:
      Truncate plain text cleanly at exact Unicode terminal cell boundaries,
      inserting ellipsis when clipped, and right-pad with spaces to occupy
      exactly width columns.
      Processing rules:
        1. Return '' immediately if width <= 0.
        2. Accumulate characters while cell width stays <= width.
        3. If clipped and width >= len(ellipsis), pop trailing characters until
           ellipsis fits, then append ellipsis.
        4. Right-pad with ASCII spaces to reach width columns.

    Output:
      - Return (str): Plain string whose visible terminal width equals max(0, width).
      - Side Effects: None (pure function).

    Example Output:
      'long_fil..'  # visible_text('long_filename.txt', 10)
      'hi        '  # visible_text('hi', 10)
    """
    if width <= 0:
        return ""
    out, used = [], 0
    clipped = False
    for ch in text:
        cw = char_width(ch)
        if used + cw > width:
            clipped = True
            break
        out.append(ch)
        used += cw
    if clipped and width >= len(ellipsis):
        while used + len(ellipsis) > width and out:
            used -= char_width(out.pop())
        out.append(ellipsis)
        used += len(ellipsis)
    return "".join(out) + (" " * max(0, width - used))


def fit_ansi(text: str, width: int, bg: str = "") -> str:
    """
    Input:
      - Parameters:
          * text (str): String containing optional ANSI CSI SGR escape codes.
          * width (int): Exact target visible terminal column width.
          * bg (str): Optional ANSI background SGR prefix applied across the
            full cell span and re-injected after internal RESET tokens (default '').
      - External Sources:
          * Module globals ANSI_RE, P, RESET, and WIDE_AMBIGUOUS (via vis_len()
            and char_width()).

    Objective:
      Fit ANSI-styled text into an exact terminal column width while preserving
      color escapes and optional row background fill without corrupting multi-
      column characters or leaking unclosed ANSI states.
      Processing rules:
        1. Return '' if width <= 0.
        2. Fast path: if vis_len(text) <= width, re-inject bg after RESET tokens
           and right-pad with spaces.
        3. Truncation path: walk ANSI tokens and visible characters up to
           width - 2 (when width >= 4), append gray '..' ellipsis, pad remaining
           cells, and terminate with RESET.

    Output:
      - Return (str): ANSI-formatted string whose visible width equals max(0, width).
      - Side Effects: None (pure function).

    Example Output:
      '\\x1b[38;5;117mabc\\x1b[0m   '            # fit_ansi('\\x1b[38;5;117mabc\\x1b[0m', 6)
      '\\x1b[38;5;117mlong\\x1b[38;5;245m..\\x1b[0m\\x1b[0m'  # truncated to width 6
    """
    # Step 1: Reject non-positive widths and handle fast non-truncating fit
    if width <= 0:
        return ""
    current = vis_len(text)
    if current <= width:
        body = text.replace(RESET, RESET + bg) if bg else text
        return f"{bg}{body}{' ' * (width - current)}{RESET if bg else ''}"

    # Step 2: Stream ANSI escape tokens verbatim while capping visible cell width
    limit = max(0, width - 2) if width >= 4 else width
    out: list[str] = []
    pos = used = 0
    clipped = False
    for match in ANSI_RE.finditer(text):
        for ch in text[pos:match.start()]:
            cw = char_width(ch)
            if used + cw > limit:
                clipped = True
                break
            out.append(ch)
            used += cw
        if clipped:
            break
        tok = match.group(0)
        out.append(tok + bg if (bg and tok == RESET) else tok)
        pos = match.end()
    if not clipped:
        for ch in text[pos:]:
            cw = char_width(ch)
            if used + cw > limit:
                break
            out.append(ch)
            used += cw

    # Step 3: Append gray ellipsis (when width >= 4), right-pad, and reset SGR
    suffix = f"{P['GRAY']}..{RESET}{bg}" if width >= 4 else ""
    if width >= 4:
        used += 2
    pad = " " * max(0, width - used)
    return f"{bg}{''.join(out)}{suffix}{pad}{RESET}"


def color_text(text: str, color: str, bold: bool = False, dim: bool = False) -> str:
    """
    Input:
      - Parameters:
          * text (str): Text content to wrap in ANSI SGR styling.
          * color (str): Foreground ANSI SGR escape prefix (e.g. P['CYAN']).
          * bold (bool): Prepend BOLD attribute when True (default False).
          * dim (bool): Prepend DIM attribute when True (default False).
      - External Sources:
          * Module constants DIM, BOLD, RESET.

    Objective:
      Wrap text in optional dim/bold attributes plus foreground color and close
      with RESET so terminal styles never bleed into adjacent columns.

    Output:
      - Return (str): Styled ANSI string terminated by RESET.
      - Side Effects: None (pure function).

    Example Output:
      '\\x1b[1m\\x1b[38;5;117mNAME\\x1b[0m'
    """
    return f"{DIM if dim else ''}{BOLD if bold else ''}{color}{text}{RESET}"


def ncrush_sig(t: Optional[float] = None, animated: bool = True, truecolor: Optional[bool] = None) -> str:
    """
    Input:
      - Parameters:
          * t (Optional[float]): Phase angle in radians for the sine-wave breath
            cycle, or None to sample -time.monotonic() * 3.0.
          * animated (bool): Emit animated breathing glyph when True, or static
            border-toned '⬡' when False (default True).
          * truecolor (Optional[bool]): Explicit 24-bit color toggle, or None to
            probe via supports_truecolor().
      - External Sources:
          * Monotonic clock time.monotonic() when animated is True and t is None.
          * Environment variables via supports_truecolor() when truecolor is None.
          * Module globals P ('DARK_GRAY', 'SIG_LO', 'SIG_HI') and RESET.

    Objective:
      Render the signature ncrush bottom-right breathing marker ('⬡' / '⬢')
      modulated along a smooth sigmoid-shaped sine wave tuned to the active
      light or dark palette range.
      Processing rules:
        1. In static mode (animated=False), emit P['DARK_GRAY'] + '⬡' + RESET.
        2. Otherwise compute s = sin(t), map through logistic curve between
           SIG_LO and SIG_HI clamped to [0, 255], and choose '⬢' for s > 0 else '⬡'.
        3. Emit 24-bit grayscale SGR when truecolor is enabled, else quantize
           into the 256-color grayscale ramp (indices 232..255).

    Output:
      - Return (str): Single-cell ANSI-styled marker glyph terminated by RESET.
      - Side Effects: None (reads monotonic clock / environment only).

    Example Output:
      '\\x1b[38;5;238m⬡\\x1b[0m'          # animated=False
      '\\x1b[38;2;75;75;75m⬢\\x1b[0m'    # animated=True, truecolor=True
    """
    if not animated:
        return f"{P['DARK_GRAY']}⬡{RESET}"
    if t is None:
        t = -time.monotonic() * 3.0
    s = math.sin(t)
    value = max(0, min(255, int(P["SIG_LO"] + (P["SIG_HI"] - P["SIG_LO"]) / (1.0 + math.exp(-5.0 * s)))))
    glyph = "⬢" if s > 0 else "⬡"
    use_tc = supports_truecolor() if truecolor is None else truecolor
    if use_tc:
        return f"\033[38;2;{value};{value};{value}m{glyph}{RESET}"
    idx = 232 + max(0, min(23, int(round((value - 8) / 10.0))))
    return f"\033[38;5;{idx}m{glyph}{RESET}"


def box_char(ch: str) -> str:
    """
    Input:
      - Parameters:
          * ch (str): Single Unicode box-drawing glyph (e.g. '╭', '─', '│').
      - External Sources:
          * Module globals WIDE_AMBIGUOUS and BOX.

    Objective:
      Translate Unicode box-drawing characters to 1-column ASCII equivalents
      when WIDE_AMBIGUOUS is enabled for CJK ambiguous-width terminals, or pass
      the rounded Unicode glyph through unchanged otherwise.

    Output:
      - Return (str): Single-column box glyph (Unicode or ASCII fallback).
      - Side Effects: None (pure function).

    Example Output:
      '╭'  # WIDE_AMBIGUOUS=False
      '+'  # WIDE_AMBIGUOUS=True
    """
    return BOX.get(ch, ch) if WIDE_AMBIGUOUS else ch


def box_run(ch: str, count: int) -> str:
    """
    Input:
      - Parameters:
          * ch (str): Box-drawing character to repeat.
          * count (int): Repetition count (clamped to >= 0).
      - External Sources:
          * Module globals WIDE_AMBIGUOUS and BOX (via box_char()).

    Objective:
      Build a horizontal border segment of count cells using box_char(ch),
      safely returning an empty string for negative counts.

    Output:
      - Return (str): String of max(0, count) repeated box characters.
      - Side Effects: None (pure function).

    Example Output:
      '─────'  # box_run('─', 5) with WIDE_AMBIGUOUS=False
      '-----'  # box_run('─', 5) with WIDE_AMBIGUOUS=True
    """
    return box_char(ch) * max(0, count)


def fmt_bytes(size: int) -> str:
    """
    Input:
      - Parameters:
          * size (int): Byte count (negative values clamped to 0).
      - External Sources: None.

    Objective:
      Format a raw byte count into a compact human-readable binary-unit string
      (B, K, M, G, T) suitable for the 7-column SIZE field and status summaries.
      Processing rules:
        1. Clamp negative sizes to 0 and scale by 1024 until value < 1024 or
           unit reaches 'T'.
        2. Format raw bytes as integer ('512B') and scaled units with 1 decimal
           place ('1.5K', '2.3M').

    Output:
      - Return (str): Compact formatted size string.
      - Side Effects: None (pure function).

    Example Output:
      '512B'   # fmt_bytes(512)
      '1.5K'   # fmt_bytes(1536)
      '4.0M'   # fmt_bytes(4194304)
    """
    value = float(max(0, size))
    units = ("B", "K", "M", "G", "T")
    unit = units[0]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            break
        value /= 1024
    return f"{int(value)}{unit}" if unit == "B" else f"{value:.1f}{unit}"


def fmt_size(path: Path, is_dir: bool, is_link: bool) -> tuple[str, int]:
    """
    Input:
      - Parameters:
          * path (Path): Filesystem path of the directory entry.
          * is_dir (bool): True if the entry resolves to a directory.
          * is_link (bool): True if the entry itself is a symbolic link.
      - External Sources:
          * Filesystem syscall: path.lstat() (does not follow symlinks).

    Objective:
      Produce the display size label and raw byte count for a pane row.
      Processing rules:
        1. Real directories (is_dir and not is_link) return ('<DIR>', 0).
        2. Files and symlinks call path.lstat().st_size and format via fmt_bytes().
        3. On OSError (e.g. broken permission or vanished entry), fail open with
           ('?', 0).

    Output:
      - Return (tuple[str, int]): Pair of (formatted_size_label, raw_size_bytes).
      - Side Effects: Read-only lstat() syscall on path when not a plain directory.

    Example Output:
      ('<DIR>', 0)
      ('2.4K', 2458)
      ('?', 0)
    """
    if is_dir and not is_link:
        return "<DIR>", 0
    try:
        sz = path.lstat().st_size
        return fmt_bytes(sz), sz
    except OSError:
        return "?", 0


def fmt_mtime(path: Path) -> str:
    """
    Input:
      - Parameters:
          * path (Path): Filesystem path of the directory entry.
      - External Sources:
          * Filesystem syscall: path.lstat() (st_mtime).
          * Host local timezone via time.localtime().

    Objective:
      Format an entry's last-modification timestamp as a fixed-width 11-column
      'MM-DD HH:MM' local-time string for the MODIFIED pane column, returning
      '----------' on OSError.

    Output:
      - Return (str): Formatted 'MM-DD HH:MM' timestamp or '----------' fallback.
      - Side Effects: Read-only lstat() syscall on path.

    Example Output:
      '12-18 18:45'
      '----------'
    """
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(path.lstat().st_mtime))
    except OSError:
        return "----------"


def detect_editor() -> str:
    """
    Input:
      - Parameters: None.
      - External Sources:
          * Environment variables: VISUAL, EDITOR, PATH (via shutil.which()).

    Objective:
      Resolve the command line used when the user edits a file with 'e'/'F4'.
      Processing rules:
        1. Return the first non-empty value from VISUAL, then EDITOR.
        2. Otherwise probe PATH in order for 'nano', 'vim', 'vi', 'emacs -nw'.
        3. Fall back to 'vi' if none are discovered on PATH.

    Output:
      - Return (str): Editor command string (may contain flags, split later via
        shlex.split()).
      - Side Effects: Read-only environment and PATH executable lookup.

    Example Output:
      'vim'
      'code --wait'
      'nano'
    """
    for env_key in ("VISUAL", "EDITOR"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    for candidate in ("nano", "vim", "vi", "emacs -nw"):
        if shutil.which(candidate.split()[0]):
            return candidate
    return "vi"


# ── Data Model ──────────────────────────────────────────────────────────────
@dataclass
class Entry:
    """Single filesystem directory entry displayed as a row inside a Pane.

    Attributes:
      - name (str): Entry basename (or '..' for the synthetic parent link).
      - path (Path): Resolved or joined Path pointing to the entry.
      - is_dir (bool): True if the entry is a directory (following symlinks).
      - is_link (bool): True if the entry itself is a symbolic link.
      - size_str (str): Pre-formatted size display string ('<DIR>', '<UP>', '1.5K', '?').
      - size_bytes (int): Raw byte size from lstat() (0 for directories or errors).
      - mtime (str): Pre-formatted local modification time ('MM-DD HH:MM' or '').
    """
    name: str
    path: Path
    is_dir: bool = False
    is_link: bool = False
    size_str: str = ""
    size_bytes: int = 0
    mtime: str = ""


@dataclass
class Pane:
    """Stateful single directory browser pane supporting filtering and multi-select.

    Tracks the current resolved directory path, sorted Entry list, cursor index,
    vertical scroll offset, Space-marked Path set, dotfile visibility toggle,
    case-insensitive substring filter query, and last directory-read error.
    """
    path: Path
    entries: list[Entry] = field(default_factory=list)
    index: int = 0
    scroll: int = 0
    marked: set[Path] = field(default_factory=set)
    show_hidden: bool = False
    filter_query: str = ""
    error: str = ""

    def refresh(self, clear_missing_marks: bool = True) -> None:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance to reload from disk.
              * clear_missing_marks (bool): Prune marked paths absent from the
                refreshed visible listing when True; preserve marks across live
                filter typing when False (default True).
          - External Sources:
              * Filesystem syscalls: Path.expanduser(), Path.resolve(strict=True),
                Path.is_dir(), os.scandir(), DirEntry.is_symlink(),
                DirEntry.is_dir(), plus lstat() via fmt_size() and fmt_mtime().

        Objective:
          Scan self.path, sort directories before files (case-insensitive), apply
          dotfile and substring filters, reconcile marks, and clamp cursor/scroll
          indices. Records OSError/PermissionError in self.error instead of raising.
          Processing rules:
            1. Resolve self.path strictly and verify it is a directory; prepend
               synthetic '..' entry unless already at filesystem root.
            2. Scan entries via os.scandir(), sort dirs-first then name.casefold(),
               and filter hidden dotfiles and non-matching filter_query entries.
            3. Build Entry metadata per item, falling back to ('?', 0, '----------')
               on per-entry OSError.
            4. Optionally prune stale marks, clamp index/scroll, clear self.error;
               on directory-level OSError/PermissionError, reset listing and store
               str(exc) in self.error.

        Output:
          - Return (None): Updates pane state in place.
          - Side Effects: Mutates self.path, self.entries, self.marked, self.index,
            self.scroll, and self.error; performs read-only filesystem scans.

        Example Output:
          None  # self.entries populated, self.error == '' on success
        """
        try:
            # Step 1: Resolve directory path and prepend parent '..' entry if non-root
            self.path = self.path.expanduser().resolve(strict=True)
            if not self.path.is_dir():
                raise NotADirectoryError(str(self.path))
            items: list[Entry] = []
            parent = self.path.parent
            if parent != self.path:
                items.append(Entry("..", parent, is_dir=True, size_str="<UP>", size_bytes=0, mtime=""))

            # Step 2: Scan directory entries and sort directories-first, case-insensitively
            with os.scandir(self.path) as scan:
                raw = list(scan)
            raw.sort(key=lambda ent: (not ent.is_dir(follow_symlinks=True), ent.name.casefold()))

            # Step 3: Apply dotfile/substring filters and collect per-entry metadata
            q = self.filter_query.strip().lower()
            valid_paths: set[Path] = set()
            for ent in raw:
                if not self.show_hidden and ent.name.startswith("."):
                    continue
                if q and q not in ent.name.lower():
                    continue
                p = self.path / ent.name
                valid_paths.add(p)
                try:
                    is_link = ent.is_symlink()
                    is_dir = ent.is_dir(follow_symlinks=True)
                    sz_str, sz_b = fmt_size(p, is_dir, is_link)
                    items.append(Entry(ent.name, p, is_dir, is_link, sz_str, sz_b, fmt_mtime(p)))
                except OSError:
                    items.append(Entry(ent.name, p, False, False, "?", 0, "----------"))

            # Step 4: Commit entries, reconcile marks, and clamp cursor/scroll bounds
            self.entries = items
            if clear_missing_marks:
                self.marked = {m for m in self.marked if m in valid_paths}
            self.index = max(0, min(self.index, max(0, len(items) - 1)))
            self.scroll = max(0, min(self.scroll, self.index))
            self.error = ""
        except (OSError, PermissionError) as exc:
            self.entries = []
            self.index = self.scroll = 0
            self.marked.clear()
            self.error = str(exc)

    def chdir(self, new_path: Path) -> None:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance changing directories.
              * new_path (Path): Target directory path to navigate into.
          - External Sources:
              * Filesystem syscalls via Path.expanduser(), Path.resolve(strict=True),
                and self.refresh().

        Objective:
          Navigate the pane to new_path while resetting cursor, scroll, filter
          query, and Space marks so stale marks never leak across folders. Raises
          OSError if new_path cannot be resolved strictly.

        Output:
          - Return (None): Updates pane location and entries in place.
          - Side Effects: Mutates self.path, self.index, self.scroll,
            self.filter_query, self.marked, self.entries, and self.error.

        Example Output:
          None  # self.path == new_path.resolve(), self.marked == set()
        """
        self.path = new_path.expanduser().resolve(strict=True)
        self.index = self.scroll = 0
        self.filter_query = ""
        self.marked.clear()
        self.refresh()

    def selected(self) -> Optional[Entry]:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance to inspect.
          - External Sources: None.

        Objective:
          Return the Entry currently highlighted by self.index, or None when
          the pane listing is empty or self.index is out of bounds.

        Output:
          - Return (Optional[Entry]): Currently highlighted Entry, or None.
          - Side Effects: None (pure read-only accessor).

        Example Output:
          Entry(name='README.md', path=Path('/repo/README.md'), ...)
          None  # when self.entries is empty
        """
        if 0 <= self.index < len(self.entries):
            return self.entries[self.index]
        return None

    def move(self, delta: int, visible_rows: int) -> None:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance whose cursor is moving.
              * delta (int): Signed row offset (e.g. -1, +1, -visible_rows,
                +visible_rows).
              * visible_rows (int): Number of entry rows currently visible in
                the pane viewport.
          - External Sources: None.

        Objective:
          Advance self.index by delta clamped to [0, len(self.entries) - 1] and
          adjust self.scroll minimally so the highlighted row stays inside the
          visible viewport. Does nothing if self.entries is empty.

        Output:
          - Return (None): Updates cursor and scroll state in place.
          - Side Effects: Mutates self.index and self.scroll.

        Example Output:
          None  # self.index and self.scroll clamped to visible window
        """
        if not self.entries:
            return
        self.index = max(0, min(len(self.entries) - 1, self.index + delta))
        if self.index < self.scroll:
            self.scroll = self.index
        elif self.index >= self.scroll + visible_rows:
            self.scroll = self.index - visible_rows + 1

    def select_edge(self, last: bool, visible_rows: int) -> None:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance to reposition.
              * last (bool): Jump to the last entry when True, or the first entry
                (index 0) when False.
              * visible_rows (int): Number of visible entry rows in the viewport.
          - External Sources: None.

        Objective:
          Implement Home (last=False) and End (last=True) navigation by jumping
          self.index and self.scroll directly to the start or end of self.entries.

        Output:
          - Return (None): Updates cursor and scroll state in place.
          - Side Effects: Mutates self.index and self.scroll.

        Example Output:
          None  # index=0, scroll=0 (Home) or index=len-1 (End)
        """
        if not self.entries:
            return
        self.index = len(self.entries) - 1 if last else 0
        self.scroll = max(0, self.index - visible_rows + 1) if last else 0

    def toggle_mark_current(self, visible_rows: int) -> Optional[Entry]:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance whose highlighted entry is toggled.
              * visible_rows (int): Visible row count forwarded to self.move(1, ...).
          - External Sources: None.

        Objective:
          Toggle the Space multi-selection mark on the currently highlighted
          entry and advance the cursor down by one row. Protects the synthetic
          '..' parent entry from ever being marked (advancing past it instead).

        Output:
          - Return (Optional[Entry]): The Entry whose mark state was toggled, or
            None if no entry was highlighted or the entry was '..'.
          - Side Effects: Mutates self.marked, self.index, and self.scroll.

        Example Output:
          Entry(name='app.py', path=Path('/repo/app.py'), ...)
          None  # when cursor was on '..' or listing was empty
        """
        ent = self.selected()
        if not ent or ent.name == "..":
            self.move(1, visible_rows)
            return None
        if ent.path in self.marked:
            self.marked.remove(ent.path)
        else:
            self.marked.add(ent.path)
        self.move(1, visible_rows)
        return ent

    def toggle_mark_all(self) -> int:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance to mark or clear.
          - External Sources: None.

        Objective:
          Toggle multi-selection across all selectable visible entries (excluding
          '..'): if all selectable entries are already marked, clear self.marked;
          otherwise mark every selectable entry.

        Output:
          - Return (int): Resulting count of marked entries in self.marked.
          - Side Effects: Mutates self.marked in place.

        Example Output:
          12  # all 12 visible entries marked
          0   # marks cleared or no selectable entries exist
        """
        selectable = [e.path for e in self.entries if e.name != ".."]
        if not selectable:
            return 0
        if len(self.marked) >= len(selectable):
            self.marked.clear()
        else:
            self.marked = set(selectable)
        return len(self.marked)

    def action_targets(self) -> list[Entry]:
        """
        Input:
          - Parameters:
              * self (Pane): Active pane queried before copy, move, or delete.
          - External Sources: None.

        Objective:
          Resolve the ordered list of entries targeted by a file operation:
          return all marked entries (excluding '..') in display order when at
          least one mark exists, or fall back to [current] when no marks exist
          and the cursor is not on '..'.

        Output:
          - Return (list[Entry]): Ordered non-empty list of target entries, or
            [] if nothing selectable is marked or highlighted.
          - Side Effects: None (read-only accessor).

        Example Output:
          [Entry(name='a.txt', ...), Entry(name='b.txt', ...)]
          []
        """
        if self.marked:
            return [e for e in self.entries if e.name != ".." and e.path in self.marked]
        cur = self.selected()
        if cur and cur.name != "..":
            return [cur]
        return []

    def marked_stats(self) -> tuple[int, int]:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance whose marked items are summarized.
          - External Sources: None.

        Objective:
          Count visible entries present in self.marked and sum their recorded
          size_bytes for pane header badges and status bar summaries.

        Output:
          - Return (tuple[int, int]): Pair of (marked_count, total_size_bytes).
          - Side Effects: None (read-only aggregation).

        Example Output:
          (3, 14820)
          (0, 0)
        """
        cnt = total = 0
        for e in self.entries:
            if e.path in self.marked:
                cnt += 1
                total += e.size_bytes
        return cnt, total


# ── Bottom Confirmation / Input Checkpoint State ────────────────────────────
@dataclass
class Popup:
    """State container for a full-span bottom confirmation or input checkpoint.

    Attributes:
      - kind (str): Operation type: 'copy', 'move', 'delete', or 'mkdir'.
      - items (list[Entry]): Entries queued for copy, move, or delete.
      - dest (str): Editable destination path string for copy/move operations.
      - editing (bool): True while keystrokes edit dest inline instead of buttons.
      - btn (int): Focused action button index (0=Yes, 1=No, 2=Edit Dest).
      - input_buf (str): Inline text buffer for 'mkdir' directory name entry.
    """
    kind: str                  # "copy" | "move" | "delete" | "mkdir"
    items: list[Entry] = field(default_factory=list)
    dest: str = ""
    editing: bool = False
    btn: int = 0               # 0 = Yes, 1 = No, 2 = Edit Dest (copy/move)
    input_buf: str = ""


# ── Main Application ────────────────────────────────────────────────────────
class NcrushMC2:
    """Interactive dual-pane terminal file manager controller and renderer.

    Coordinates two Pane models, terminal theme selection, frame rendering
    (dual-pane table, bottom checkpoint popups, inline file viewer, and help
    overlay), POSIX raw-TTY input parsing, breathing marker animation, and
    confirmed filesystem operations (copy, move, delete, mkdir, edit).
    """

    def __init__(self, left: Path, right: Path, theme: Optional[str] = None, show_hidden: bool = False):
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Newly allocated application instance.
              * left (Path): Initial directory path for the left pane (index 0).
              * right (Path): Initial directory path for the right pane (index 1).
              * theme (Optional[str]): Explicit 'dark'/'light' theme override,
                or None for auto-detection via set_theme().
              * show_hidden (bool): Show dotfiles in both panes initially when
                True (default False).
          - External Sources:
              * Theme detection environment/TTY probes via set_theme().
              * Initial directory listings via Pane.refresh() on left and right.
              * Terminal file descriptor sys.stdin.fileno() and terminal size
                via shutil.get_terminal_size((100, 30)).

        Objective:
          Initialize the active color palette, load both directory panes, and
          seed default UI, modal popup, filter, viewer, and terminal state.

        Output:
          - Return (None): Constructor initializes instance attributes in place.
          - Side Effects: Sets module palette P via set_theme(), scans left and
            right directories on disk, and reads stdin fd / terminal geometry.

        Example Output:
          None  # app.active == 0, app.running == True, len(app.panes) == 2
        """
        self.theme = set_theme(theme)
        self.panes = [Pane(left, show_hidden=show_hidden), Pane(right, show_hidden=show_hidden)]
        for pane in self.panes:
            pane.refresh()
        self.active = 0
        self.message = "Ready  (Space: mark files · c: copy · m: move · d: delete · ?: help)"
        self.message_ok = True
        self.running = True
        self.stdin_fd = sys.stdin.fileno()
        self.original_termios = None
        self.term_size = shutil.get_terminal_size((100, 30))
        self.last_lines: list[str] = []
        self.popup: Optional[Popup] = None
        self.filtering = False
        self.viewer: Optional[dict] = None
        self.show_help_overlay = False

    @property
    def pane(self) -> Pane:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources: None.

        Objective:
          Return the currently focused Pane (left when self.active == 0, right
          when self.active == 1).

        Output:
          - Return (Pane): Reference to self.panes[self.active].
          - Side Effects: None (read-only property).

        Example Output:
          Pane(path=PosixPath('/repo'), index=0, ...)
        """
        return self.panes[self.active]

    @property
    def other(self) -> Pane:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources: None.

        Objective:
          Return the inactive opposite Pane (used as the default destination for
          copy and move operations).

        Output:
          - Return (Pane): Reference to self.panes[1 - self.active].
          - Side Effects: None (read-only property).

        Example Output:
          Pane(path=PosixPath('/repo/examples'), index=0, ...)
        """
        return self.panes[1 - self.active]

    def _set_msg(self, text: str, ok: bool = True) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * text (str): Status footer message to display on the next draw.
              * ok (bool): Render message in green when True, red when False
                (default True).
          - External Sources: None.

        Objective:
          Update the bottom status line text and severity flag for user feedback.

        Output:
          - Return (None): Mutates status attributes in place.
          - Side Effects: Sets self.message and self.message_ok.

        Example Output:
          None  # self.message == 'Panes swapped', self.message_ok == True
        """
        self.message = text
        self.message_ok = ok

    def _entry_kind(self, entry: Entry) -> tuple[str, str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * entry (Entry): Directory entry to classify visually.
          - External Sources:
              * Filesystem syscall: entry.path.stat() (for regular files to check
                POSIX executable bits 0o111).
              * Module global palette P.

        Objective:
          Map a filesystem entry to its 1-character type indicator and palette
          color: '@' magenta for symlinks, '/' blue for directories, '*' green
          for executable files, and ' ' white for regular files or stat errors.

        Output:
          - Return (tuple[str, str]): Pair of (kind_sigil, ansi_color_prefix).
          - Side Effects: Read-only stat() syscall for non-link, non-dir entries.

        Example Output:
          ('/', '\\x1b[38;5;111m')
          ('*', '\\x1b[38;5;150m')
          (' ', '\\x1b[39m')
        """
        if entry.is_link:
            return "@", P["MAGENTA"]
        if entry.is_dir:
            return "/", P["BLUE"]
        try:
            if entry.path.stat().st_mode & 0o111:
                return "*", P["GREEN"]
        except OSError:
            pass
        return " ", P["WHITE"]

    def _pane_widths(self) -> tuple[int, int]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Terminal geometry via shutil.get_terminal_size((100, 30)).

        Objective:
          Split available terminal columns evenly between the left and right
          pane interiors after reserving 4 outer margin spaces and 3 vertical
          border characters (minimum combined interior width of 30 columns).

        Output:
          - Return (tuple[int, int]): Pair of (left_inner_width, right_inner_width).
          - Side Effects: None (read-only terminal size query).

        Example Output:
          (46, 47)  # on a 100-column terminal
        """
        cols = shutil.get_terminal_size((100, 30)).columns
        total = max(30, cols - 4 - 3)  # 2-space indent each side + 3 vertical borders
        left = total // 2
        return left, total - left

    def _full_inner_width(self) -> int:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Terminal geometry indirectly via self._pane_widths().

        Objective:
          Compute the total interior column width spanned by full-width bottom
          checkpoint popup rows (left pane width + 1 middle divider + right pane
          width).

        Output:
          - Return (int): Combined interior width in terminal columns.
          - Side Effects: None (read-only terminal size query).

        Example Output:
          94  # on a 100-column terminal (46 + 47 + 1)
        """
        lw, rw = self._pane_widths()
        return lw + rw + 1  # spans lw + mid border + rw

    def _pane_line(self, left: str, right: str) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * left (str): ANSI-styled content for the left pane cell.
              * right (str): ANSI-styled content for the right pane cell.
          - External Sources:
              * Terminal geometry via self._pane_widths() and module palette P.

        Objective:
          Clip/pad left and right pane contents to exact column widths and frame
          them with 2-space outer indent plus active-cyan / inactive-dark-gray
          vertical box borders.

        Output:
          - Return (str): Single rendered dual-pane table row string.
          - Side Effects: None (pure string formatting).

        Example Output:
          '  \\x1b[38;5;117m│\\x1b[0m...\\x1b[38;5;238m│\\x1b[0m...\\x1b[38;5;238m│\\x1b[0m'
        """
        lw, rw = self._pane_widths()
        left = fit_ansi(left, lw)
        right = fit_ansi(right, rw)
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        sep = P["DARK_GRAY"]
        return f"  {lc}{box_char('│')}{RESET}{left}{sep}{box_char('│')}{RESET}{right}{rc}{box_char('│')}{RESET}"

    def _full_span_row(self, text: str, border_col: Optional[str] = None, bg: str = "") -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * text (str): ANSI-styled popup row content.
              * border_col (Optional[str]): ANSI border color override (defaults
                to P['DARK_GRAY']).
              * bg (str): Optional ANSI background SGR fill for the row interior
                (default '').
          - External Sources:
              * Terminal geometry via self._full_inner_width() and module palette P.

        Objective:
          Render one full-span interior row inside a bottom checkpoint popup
          with 1-column left/right padding and matching accent side borders.

        Output:
          - Return (str): Single full-span framed popup row string.
          - Side Effects: None (pure string formatting).

        Example Output:
          '  \\x1b[38;5;117m│\\x1b[0m ■ COPY 1 item ... \\x1b[38;5;117m│\\x1b[0m'
        """
        col = border_col or P["DARK_GRAY"]
        inner = self._full_inner_width()
        body = fit_ansi(text, max(0, inner - 2), bg=bg)
        return f"  {col}{box_char('│')}{RESET}{bg} {body} {RESET if bg else ''}{col}{box_char('│')}{RESET}"

    def _border_top(self) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Terminal geometry via self._pane_widths() and module palette P.

        Objective:
          Build the rounded top dual-pane frame border highlighting the active
          pane half in cyan and the inactive half in dark gray.

        Output:
          - Return (str): ANSI-styled top border string ('╭───┬───╮').
          - Side Effects: None (pure string formatting).

        Example Output:
          '  \\x1b[38;5;117m╭────...\\x1b[0m\\x1b[38;5;238m┬\\x1b[0m\\x1b[38;5;238m────...╮\\x1b[0m'
        """
        lw, rw = self._pane_widths()
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        mid = P["DARK_GRAY"]
        return (f"  {lc}{box_char('╭')}{box_run('─', lw)}{RESET}"
                f"{mid}{box_char('┬')}{RESET}{rc}{box_run('─', rw)}{box_char('╮')}{RESET}")

    def _border_mid(self) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Terminal geometry via self._pane_widths() and module palette P.

        Objective:
          Build the horizontal rule separating pane headers/column labels from
          the scrollable directory entry rows while maintaining active-pane tint.

        Output:
          - Return (str): ANSI-styled middle divider string ('├───┼───┤').
          - Side Effects: None (pure string formatting).

        Example Output:
          '  \\x1b[38;5;117m├────...\\x1b[0m\\x1b[38;5;238m┼\\x1b[0m\\x1b[38;5;238m────...┤\\x1b[0m'
        """
        lw, rw = self._pane_widths()
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        mid = P["DARK_GRAY"]
        return (f"  {lc}{box_char('├')}{box_run('─', lw)}{RESET}"
                f"{mid}{box_char('┼')}{RESET}{rc}{box_run('─', rw)}{box_char('┤')}{RESET}")

    def _border_to_popup(self, accent: Optional[str] = None) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * accent (Optional[str]): ANSI border color for the popup frame
                (defaults to P['DARK_GRAY']).
          - External Sources:
              * Terminal geometry via self._pane_widths() and module palette P.

        Objective:
          Build the transition divider joining the bottom of the dual-pane grid
          ('┴') seamlessly into the full-span bottom confirmation popup ('├...┤').

        Output:
          - Return (str): ANSI-styled transition divider string ('├───┴───┤').
          - Side Effects: None (pure string formatting).

        Example Output:
          '  \\x1b[38;5;203m├────...┴────...┤\\x1b[0m'
        """
        lw, rw = self._pane_widths()
        col = accent or P["DARK_GRAY"]
        return (f"  {col}{box_char('├')}{box_run('─', lw)}"
                f"{box_char('┴')}{box_run('─', rw)}{box_char('┤')}{RESET}")

    def _border_bottom_dual(self, animated: bool = True) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * animated (bool): Render animated breathing marker when True or
                static marker when False (default True).
          - External Sources:
              * Terminal geometry via self._pane_widths(), monotonic clock/env
                via ncrush_sig(), and module palette P.

        Objective:
          Build the rounded bottom border for the dual-pane grid with the
          signature ncrush breathing '⬡'/'⬢' marker embedded 1 cell left of '╯'.

        Output:
          - Return (str): ANSI-styled bottom border string ('╰───┴──⬡─╯').
          - Side Effects: None (pure string formatting / clock read).

        Example Output:
          '  \\x1b[38;5;117m╰────...\\x1b[0m\\x1b[38;5;238m┴\\x1b[0m\\x1b[38;5;238m───...\\x1b[0m...─╯\\x1b[0m'
        """
        lw, rw = self._pane_widths()
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        mid = P["DARK_GRAY"]
        right_fill = max(0, rw - 2)
        return (f"  {lc}{box_char('╰')}{box_run('─', lw)}{RESET}"
                f"{mid}{box_char('┴')}{RESET}{rc}{box_run('─', right_fill)}{RESET}"
                f"{ncrush_sig(animated=animated)}{rc}{box_char('─')}{box_char('╯')}{RESET}")

    def _border_bottom_full(self, animated: bool = True, border_col: Optional[str] = None) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * animated (bool): Render animated breathing marker when True or
                static marker when False (default True).
              * border_col (Optional[str]): ANSI accent color matching the active
                popup (defaults to P['DARK_GRAY']).
          - External Sources:
              * Terminal geometry via self._full_inner_width(), monotonic clock
                via ncrush_sig(), and module palette P.

        Objective:
          Build the rounded bottom border closing a full-span bottom checkpoint
          popup with the ncrush breathing marker embedded at the bottom right.

        Output:
          - Return (str): ANSI-styled full-width bottom border ('╰─────⬡─╯').
          - Side Effects: None (pure string formatting / clock read).

        Example Output:
          '  \\x1b[38;5;117m╰────────...\\x1b[0m...─╯\\x1b[0m'
        """
        col = border_col or P["DARK_GRAY"]
        inner = self._full_inner_width()
        fill = max(0, inner - 2)
        return (f"  {col}{box_char('╰')}{box_run('─', fill)}{RESET}"
                f"{ncrush_sig(animated=animated)}{col}{box_char('─')}{box_char('╯')}{RESET}")

    @staticmethod
    def _short_path(path: Path) -> str:
        """
        Input:
          - Parameters:
              * path (Path): Filesystem path to format compactly for display.
          - External Sources:
              * Home directory resolution via Path.home().

        Objective:
          Shorten paths beneath the user's home directory with a '~' prefix and
          pass the result through safe_display() to escape control characters.
          Falls back to safe_display(path) if Path.home() raises ValueError or
          OSError.

        Output:
          - Return (str): Sanitized compact path string safe for terminal output.
          - Side Effects: None (read-only environment/passwd home lookup).

        Example Output:
          '~/projects/ncrush'
          '/etc/nginx'
        """
        try:
            home = Path.home()
            if path == home:
                return "~"
            if home in path.parents:
                return safe_display("~/" + str(path.relative_to(home)))
            return safe_display(path)
        except (ValueError, OSError):
            return safe_display(path)

    def _title_line(self) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Terminal width via shutil.get_terminal_size((100, 30)),
                Path.home() via self._short_path(), VERSION, and module palette P.

        Objective:
          Render the top header line displaying the application name, version,
          active pane indicator ('LEFT' or 'RIGHT'), and both pane paths fitted
          to terminal width minus one column to prevent line wrapping.

        Output:
          - Return (str): Single ANSI-styled header line without trailing spaces.
          - Side Effects: None (read-only terminal size / home lookup).

        Example Output:
          '  \\x1b[1m\\x1b[38;5;117mnmc2\\x1b[0m ... LEFT │ ~/a  <->  ~/b'
        """
        cols = shutil.get_terminal_size((100, 30)).columns
        left, right = self.panes
        active_name = "LEFT" if self.active == 0 else "RIGHT"
        paths = f"{self._short_path(left.path)}  <->  {self._short_path(right.path)}"
        raw = (f"  {BOLD}{P['CYAN']}nmc2{RESET} {P['GRAY']}v{VERSION}{RESET}  "
               f"{P['DARK_GRAY']}{box_char('│')}{RESET}  {BOLD}{P['YELLOW']}{active_name}{RESET}  "
               f"{P['DARK_GRAY']}{box_char('│')}{RESET}  {P['GRAY']}{paths}{RESET}")
        return fit_ansi(raw, max(10, cols - 1)).rstrip()

    def _hints_line(self) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Terminal width via shutil.get_terminal_size((100, 30)) and module
                palette P.

        Objective:
          Render the second top line: either the live substring filter prompt
          when self.filtering is True, or the compact single-letter hotkey hint
          strip otherwise.

        Output:
          - Return (str): Single ANSI-styled hint or filter prompt line.
          - Side Effects: None (read-only terminal size lookup).

        Example Output:
          '  \\x1b[38;5;117m[Tab]\\x1b[0m\\x1b[38;5;245mPane\\x1b[0m ...'
        """
        cols = shutil.get_terminal_size((100, 30)).columns
        if self.filtering:
            raw = (f"  {BOLD}{P['YELLOW']}Filter:{RESET} {P['WHITE']}{safe_display(self.pane.filter_query)}_{RESET}  "
                   f"{P['GRAY']}(Type to filter · Enter: lock · Esc: clear){RESET}")
            return fit_ansi(raw, max(10, cols - 1)).rstrip()
        pairs = [
            ("Tab", "Pane"), ("Space", "Mark"), ("v", "View"), ("e", "Edit"),
            ("c", "Copy"), ("m", "Move"), ("n", "Mkdir"), ("d", "Del"),
            ("a", "All"), ("x", "Clear"), (".", "Dot"), ("?", "Help"), ("q", "Quit"),
        ]
        parts = [f"{P['CYAN']}[{k}]{RESET}{P['GRAY']}{lbl}{RESET}" for k, lbl in pairs]
        return fit_ansi("  " + " ".join(parts), max(10, cols - 1)).rstrip()

    def _pane_title(self, pane: Pane, idx: int, width: int) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * pane (Pane): Pane whose title header is being rendered.
              * idx (int): Pane slot index (0 for LEFT, 1 for RIGHT).
              * width (int): Available interior column width for this pane.
          - External Sources:
              * Home directory via self._short_path() and module palette P.

        Objective:
          Format a pane's title row showing active arrow ('▸'), side label,
          truncated directory path, and highest-priority status badge (marked
          count/bytes > active filter query > '[+dot]' indicator).

        Output:
          - Return (str): ANSI-styled pane title text ready for fit_ansi().
          - Side Effects: None (read-only formatting).

        Example Output:
          '\\x1b[1m\\x1b[38;5;117m ▸ LEFT  \\x1b[0m\\x1b[39m~/ncrush\\x1b[0m'
        """
        active = idx == self.active
        mark_cnt, mark_bytes = pane.marked_stats()
        arrow = "▸" if active else " "
        side = "LEFT" if idx == 0 else "RIGHT"
        badge = ""
        badge_w = 0
        if mark_cnt:
            b_txt = f" [{mark_cnt} marked · {fmt_bytes(mark_bytes)}]"
            badge = f"{BOLD}{P['YELLOW']}{b_txt}{RESET}"
            badge_w = vis_len(b_txt)
        elif pane.filter_query:
            b_txt = f" [/{safe_display(pane.filter_query)}]"
            badge = f"{P['YELLOW']}{b_txt}{RESET}"
            badge_w = vis_len(b_txt)
        elif pane.show_hidden:
            b_txt = " [+dot]"
            badge = f"{P['GRAY']}{b_txt}{RESET}"
            badge_w = vis_len(b_txt)

        lead = f" {arrow} {side}  "
        room = max(1, width - vis_len(lead) - badge_w - 1)
        path_txt = visible_text(self._short_path(pane.path), room).rstrip()
        if active:
            return f"{BOLD}{P['CYAN']}{lead}{RESET}{P['WHITE']}{path_txt}{RESET}{badge}"
        return f"{DIM}{P['GRAY']}{lead}{path_txt}{RESET}{badge}"

    def _column_header(self, width: int, active: bool) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * width (int): Available interior column width for the pane.
              * active (bool): Render bold gray when active, dim dark-gray when
                inactive.
          - External Sources:
              * Module palette P and WIDE_AMBIGUOUS (via visible_text()).

        Objective:
          Build the aligned column header row ('NAME', 'SIZE', and optional
          'MODIFIED' when width >= 42) matching the exact column geometry used
          by _entry_row().

        Output:
          - Return (str): ANSI-styled column header row of exact cell width.
          - Side Effects: None (pure string formatting).

        Example Output:
          '\\x1b[1m\\x1b[38;5;245m     NAME                SIZE    MODIFIED \\x1b[0m'
        """
        # Layout: [2 gutter][1 mark][1 kind][1 sp][name_w][1 sp][7 size][opt: 1 sp + 11 mtime][1 sp]
        show_mtime = width >= 42
        fixed = 26 if show_mtime else 14
        name_w = max(5, width - fixed)
        if show_mtime:
            plain = f"     {'NAME'.ljust(name_w)} {'SIZE'.rjust(7)} {'MODIFIED'.rjust(11)} "
        else:
            plain = f"     {'NAME'.ljust(name_w)} {'SIZE'.rjust(7)} "
        plain = visible_text(plain, width)
        return color_text(plain, P["GRAY"] if active else P["DARK_GRAY"], bold=active, dim=not active)

    def _entry_row(self, pane: Pane, row_offset: int, pane_idx: int, width: int) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * pane (Pane): Pane whose entry is being formatted.
              * row_offset (int): 0-based visible row offset added to pane.scroll.
              * pane_idx (int): Pane slot index (0 for LEFT, 1 for RIGHT).
              * width (int): Available interior column width for this pane.
          - External Sources:
              * Entry executable-bit stat() via self._entry_kind() and module
                palette P.

        Objective:
          Render a single directory entry row with selection gutter ('❯'/'›'),
          Space mark checkmark ('✓'), file-kind sigil, sanitized cell-aligned
          filename, right-aligned size, and optional mtime (when width >= 42).
          Processing rules:
            1. Return blank padding spaces when row_offset exceeds pane.entries.
            2. Compute column widths and formatted text fields consistently with
               _column_header().
            3. Apply dimmed styling for the inactive pane (preserving yellow
               checkmarks for marked items).
            4. Apply active foreground colors plus BG_SEL row highlight when the
               entry is under the active cursor.

        Output:
          - Return (str): ANSI-styled (or blank-padded) entry row text.
          - Side Effects: Read-only stat() syscall via _entry_kind() for files.

        Example Output:
          '\\x1b[48;5;236m\\x1b[1m\\x1b[38;5;117m❯ ...README.md   2.1K 12-18 18:00 \\x1b[0m'
        """
        # Step 1: Resolve entry at scroll offset or emit blank filler row
        entry_idx = pane.scroll + row_offset
        entry = pane.entries[entry_idx] if entry_idx < len(pane.entries) else None
        if entry is None:
            return " " * width

        # Step 2: Determine state flags, kind sigil, and aligned column fields
        active = pane_idx == self.active
        selected = entry_idx == pane.index
        is_marked = entry.path in pane.marked
        kind, kind_color = self._entry_kind(entry)
        size_s = entry.size_str or "<DIR>"
        mtime_s = entry.mtime

        show_mtime = width >= 42
        fixed = 26 if show_mtime else 14
        name_w = max(5, width - fixed)
        gutter = "❯ " if (selected and active) else ("› " if selected else "  ")
        mark_ch = "✓" if is_marked else " "
        name_txt = visible_text(safe_display(entry.name), name_w).rstrip()
        name_pad = " " * max(0, name_w - vis_len(name_txt))
        size_field = size_s.rjust(7)
        tail_fields = f" {size_field} {mtime_s.rjust(11)} " if show_mtime else f" {size_field} "

        # Step 3: Render dimmed styling for inactive pane (retaining yellow mark)
        if not active:
            if is_marked:
                return (f"{DIM}{P['GRAY']}{gutter}{RESET}{P['YELLOW']}{mark_ch}{RESET}"
                        f"{DIM}{P['GRAY']}{kind} {name_txt}{name_pad}{tail_fields}{RESET}")
            plain = visible_text(f"{gutter}{mark_ch}{kind} {name_txt}{name_pad}{tail_fields}", width)
            return f"{DIM}{P['GRAY']}{plain}{RESET}"

        # Step 4: Render active pane row with optional selected-row background highlight
        name_fg = P["YELLOW"] if is_marked else (P["MAGENTA"] if entry.is_link else (P["BLUE"] if entry.is_dir else kind_color))
        mark_fg = f"{BOLD}{P['YELLOW']}" if is_marked else P["DARK_GRAY"]
        if selected:
            bg = P["BG_SEL"]
            return (f"{bg}{BOLD}{P['CYAN']}{gutter}{RESET}{bg}"
                    f"{mark_fg}{mark_ch}{RESET}{bg}"
                    f"{P['GRAY']}{kind} {RESET}{bg}"
                    f"{BOLD if is_marked or entry.is_dir else ''}{name_fg}{name_txt}{name_pad}{RESET}{bg}"
                    f"{P['GRAY']}{tail_fields}{RESET}")
        return (f"{P['DARK_GRAY']}{gutter}{RESET}"
                f"{mark_fg}{mark_ch}{RESET}"
                f"{P['GRAY']}{kind} {RESET}"
                f"{BOLD if is_marked else ''}{name_fg}{name_txt}{name_pad}{RESET}"
                f"{P['GRAY']}{tail_fields}{RESET}")

    def _compute_conflicts(self, popup: Popup) -> list[str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * popup (Popup): Active copy or move checkpoint whose destination
                and items are checked for pre-existing target paths.
          - External Sources:
              * Filesystem probes: Path.is_dir(), Path.exists(),
                Path.is_symlink(), Path.resolve().

        Objective:
          Identify destination basenames that already exist (excluding identical
          source-to-self paths) so the copy/move bottom checkpoint can display
          an explicit red overwrite warning before the user confirms.

        Output:
          - Return (list[str]): Ordered list of conflicting target filenames
            ([] when destination is empty or no existing targets would be overwritten).
          - Side Effects: Read-only filesystem existence/resolve checks.

        Example Output:
          ['notes.md', 'archive']
          []
        """
        dst_path = self._resolve_dest(popup.dest)
        if dst_path is None:
            return []
        conflicts = []
        multi = len(popup.items) > 1
        for ent in popup.items:
            target = (dst_path / ent.name) if (multi or dst_path.is_dir()) else dst_path
            if target.exists() or target.is_symlink():
                if target.resolve() != ent.path.resolve():
                    conflicts.append(target.name)
        return conflicts

    def _resolve_dest(self, raw: str) -> Optional[Path]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance (provides self.other.path
                as base for relative paths).
              * raw (str): User-supplied or suggested destination path string.
          - External Sources:
              * Home directory expansion via Path.expanduser() and current
                working directory via Path.absolute().

        Objective:
          Normalize a popup destination string into an absolute Path, anchoring
          relative paths against the opposite pane directory (self.other.path)
          and returning None for whitespace-only input.

        Output:
          - Return (Optional[Path]): Resolved absolute destination Path, or None
            if raw strips to empty.
          - Side Effects: None (pure path normalization + env home lookup).

        Example Output:
          PosixPath('/home/user/dest/file.txt')
          None  # when raw == '   '
        """
        txt = raw.strip()
        if not txt:
            return None
        p = Path(txt).expanduser()
        if not p.is_absolute():
            p = self.other.path / p
        return p.absolute()

    def _render_popup_rows(self) -> tuple[list[str], str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance with non-None self.popup.
          - External Sources:
              * Destination conflict probes via self._compute_conflicts(), home
                shortening via self._short_path(), and module palette P.

        Objective:
          Build the full-span interior lines and accent border color for the
          active bottom checkpoint popup ('copy', 'move', 'delete', or 'mkdir').
          Processing rules:
            1. Compute item count, aggregate byte size, and a 5-item preview list.
            2. For 'copy'/'move': show destination (or inline edit cursor),
               overwrite conflict warning or clean-ready banner, and 3 action
               buttons (Yes / No / Edit Dest) with cyan or yellow accent.
            3. For 'delete': show permanent-deletion warning, file/dir scope
               counts, and 2 action buttons (Yes / No) with red accent.
            4. For 'mkdir': show inline directory name input prompt with cyan accent.

        Output:
          - Return (tuple[list[str], str]): Pair of (popup_interior_rows,
            accent_ansi_color).
          - Side Effects: Read-only filesystem conflict checks for copy/move.

        Example Output:
          (['■ COPY 2 items (4.1K)  →  /tmp/', ...], '\\x1b[38;5;117m')
        """
        # Step 1: Summarize queued items, total bytes, and truncated name preview
        assert self.popup is not None
        pop = self.popup
        n = len(pop.items)
        total_b = sum(e.size_bytes for e in pop.items)
        names_preview = ", ".join(
            safe_display(e.name + ("/" if e.is_dir else "")) for e in pop.items[:5]
        )
        if n > 5:
            names_preview += f" (+{n - 5} more)"

        # Step 2: Render copy/move checkpoint with editable dest and conflict warning
        if pop.kind in ("copy", "move"):
            verb = "COPY" if pop.kind == "copy" else "MOVE"
            verb_title = "Copy" if pop.kind == "copy" else "Move"
            accent = P["CYAN"] if pop.kind == "copy" else P["YELLOW"]
            sz_note = f" ({fmt_bytes(total_b)})" if total_b > 0 else ""
            unit = "item" if n == 1 else "items"
            conflicts = self._compute_conflicts(pop)

            if pop.editing:
                dest_line = (f"  {P['GRAY']}Dest:  {RESET}{BOLD}{P['YELLOW']}{safe_display(pop.dest)}_{RESET}  "
                             f"{P['GRAY']}(Enter: accept · Esc: cancel edit){RESET}")
            else:
                dest_line = (f"  {P['GRAY']}Dest:  {RESET}{P['WHITE']}{safe_display(pop.dest)}{RESET}  "
                             f"{P['DARK_GRAY']}[e: edit dest]{RESET}")

            if conflicts:
                c_preview = ", ".join(safe_display(c) for c in conflicts[:3])
                if len(conflicts) > 3:
                    c_preview += f" (+{len(conflicts) - 3})"
                impact = f"  {BOLD}{P['RED']}■ OVERWRITE WARNING:{RESET} {P['YELLOW']}{len(conflicts)} existing target(s): {c_preview}{RESET}"
            else:
                impact = f"  {P['GREEN']}■ No conflicts{RESET} {P['GRAY']}— ready to {verb_title.lower()} {n} {unit}{RESET}"

            btns = [
                (f" Yes, {verb_title} {n} {unit} (y) ", P["GREEN"]),
                (" No, Cancel (n) ", P["RED"]),
                (" Edit Dest (e) ", P["CYAN"]),
            ]
            btn_str = self._format_buttons(btns, pop.btn)
            rows = [
                f"{BOLD}{accent}■ {verb} {n} {unit}{sz_note}{RESET}  {P['GRAY']}→  {safe_display(pop.dest)}{RESET}",
                f"  {P['GRAY']}Items: {RESET}{P['WHITE']}{names_preview}{RESET}",
                dest_line,
                impact,
                "  " + btn_str,
            ]
            return rows, accent

        # Step 3: Render destructive delete checkpoint with file/dir scope summary
        if pop.kind == "delete":
            n_dirs = sum(1 for e in pop.items if e.is_dir)
            n_files = n - n_dirs
            unit = "item" if n == 1 else "items"
            sz_note = f" ({fmt_bytes(total_b)})" if total_b > 0 else ""
            btns = [
                (f" Yes, Delete {n} {unit} (y) ", P["RED"]),
                (" No, Cancel (n) ", P["GREEN"]),
            ]
            rows = [
                f"{BOLD}{P['RED']}■ DELETE {n} {unit}{sz_note} — permanent, cannot be undone!{RESET}",
                f"  {P['GRAY']}Items: {RESET}{P['WHITE']}{names_preview}{RESET}",
                f"  {P['GRAY']}Scope: {RESET}{P['WHITE']}{n_files} file(s), {n_dirs} dir(s) in {self._short_path(self.pane.path)}{RESET}",
                "  " + self._format_buttons(btns, pop.btn),
            ]
            return rows, P["RED"]

        # Step 4: Render mkdir inline directory-name input popup
        # mkdir popup
        rows = [
            f"{BOLD}{P['CYAN']}■ NEW DIRECTORY{RESET}  {P['GRAY']}in {self._short_path(self.pane.path)}/{RESET}",
            f"  {P['GRAY']}Name:  {RESET}{BOLD}{P['WHITE']}{safe_display(pop.input_buf)}_{RESET}",
            f"  {P['GRAY']}Type folder name · Enter: Create · Esc: Cancel{RESET}",
        ]
        return rows, P["CYAN"]

    def _format_buttons(self, btns: list[tuple[str, str]], active_idx: int) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * btns (list[tuple[str, str]]): Sequence of (label, ansi_color)
                tuples describing checkpoint buttons.
              * active_idx (int): Index of the currently focused button.
          - External Sources:
              * Module palette P, BOLD, RESET.

        Objective:
          Format a horizontal row of bracketed checkpoint action buttons with
          selected background/bold highlight on active_idx and subdued gray
          styling on unfocused buttons.

        Output:
          - Return (str): Single ANSI-styled string of buttons separated by 3 spaces.
          - Side Effects: None (pure string formatting).

        Example Output:
          '\\x1b[48;5;236m\\x1b[1m\\x1b[38;5;150m[ Yes (y) ]\\x1b[0m   \\x1b[38;5;238m[...'
        """
        parts = []
        for idx, (label, col) in enumerate(btns):
            if idx == active_idx:
                parts.append(f"{P['BG_SEL']}{BOLD}{col}[{label}]{RESET}")
            else:
                parts.append(f"{P['DARK_GRAY']}[{RESET}{P['GRAY']}{label}{P['DARK_GRAY']}]{RESET}")
        return "   ".join(parts)

    def render(self, animated: bool = True) -> list[str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance to render.
              * animated (bool): Render animated breathing bottom-right marker
                when True, or static glyph when False (default True).
          - External Sources:
              * Terminal geometry via shutil.get_terminal_size((100, 30)),
                entry stat() via _entry_row(), conflict checks via
                _render_popup_rows(), and monotonic clock via ncrush_sig().

        Objective:
          Compose the complete terminal screen buffer (exact length equal to
          terminal rows) containing the title bar, hotkey/filter strip, dual-pane
          directory table, optional full-span bottom checkpoint popup or selection
          detail footer, and status/error line.
          Processing rules:
            1. Snapshot terminal geometry, compute pane widths, and pre-render
               popup rows if self.popup is active.
            2. Compute visible_rows from the fixed chrome budget (9 rows without
               popup, or 9 + len(popup_rows) with popup, clamped to >= 3).
            3. Assemble top bars, dual-pane headers, and visible_rows entry rows.
            4. Append either the full-span popup box or the dual-pane bottom
               border plus mark/selection summary footer.
            5. Append the status line (overridden in red if either pane has an
               error), clamp/pad to exact terminal height, and store self.last_lines.

        Output:
          - Return (list[str]): Exactly rows ANSI-styled lines representing one
            full screen frame.
          - Side Effects: Updates self.term_size and self.last_lines.

        Example Output:
          ['  nmc2 v1.0.0 ...', '  [Tab]Pane ...', '  ╭──...┬──...╮', ...]
        """
        # Step 1: Query terminal geometry and pre-render active popup rows if any
        size = shutil.get_terminal_size((100, 30))
        cols, rows = size.columns, size.lines
        self.term_size = size
        lw, rw = self._pane_widths()

        popup_rows: list[str] = []
        popup_accent = P["DARK_GRAY"]
        if self.popup is not None:
            popup_rows, popup_accent = self._render_popup_rows()

        # Step 2: Calculate visible directory row budget from vertical chrome
        # Chrome budget:
        #   No popup:   2 top + 4 table chrome + 1 bottom border + 2 footers = 9
        #   With popup: 2 top + 4 table chrome + 1 divider + len(popup_rows) + 1 bottom border + 1 footer = 9 + len(popup_rows)
        fixed_chrome = (9 + len(popup_rows)) if self.popup is not None else 9
        visible_rows = max(3, rows - fixed_chrome)

        # Step 3: Build header bars, dual-pane table chrome, and entry rows
        lines = [
            self._title_line(),
            self._hints_line(),
            self._border_top(),
            self._pane_line(self._pane_title(self.panes[0], 0, lw),
                            self._pane_title(self.panes[1], 1, rw)),
            self._pane_line(self._column_header(lw, self.active == 0),
                            self._column_header(rw, self.active == 1)),
            self._border_mid(),
        ]
        for r in range(visible_rows):
            lines.append(self._pane_line(
                self._entry_row(self.panes[0], r, 0, lw),
                self._entry_row(self.panes[1], r, 1, rw),
            ))

        # Step 4: Append bottom popup section or dual-pane bottom border + detail footer
        if self.popup is not None:
            lines.append(self._border_to_popup(popup_accent))
            for pr in popup_rows:
                lines.append(self._full_span_row(pr, border_col=popup_accent))
            lines.append(self._border_bottom_full(animated=animated, border_col=popup_accent))
        else:
            lines.append(self._border_bottom_dual(animated=animated))
            selected = self.pane.selected()
            mcnt, mbytes = self.pane.marked_stats()
            if mcnt:
                detail = f"{mcnt} marked ({fmt_bytes(mbytes)})  ·  press c to copy, m to move, d to delete, x to clear"
                lines.append(fit_ansi(f"  {P['YELLOW']}■ {detail}{RESET}", max(1, cols - 1)).rstrip())
            elif selected:
                kind = "symlink" if selected.is_link else ("directory" if selected.is_dir else "file")
                detail = safe_display(f"{selected.name}  ·  {kind}  ·  {selected.size_str}  ·  {selected.path}")
                lines.append(fit_ansi(f"  {P['GRAY']}{detail}{RESET}", max(1, cols - 1)).rstrip())
            else:
                lines.append(fit_ansi(f"  {P['GRAY']}{safe_display(self.pane.path)}{RESET}", max(1, cols - 1)).rstrip())

        # Step 5: Append status/error footer, fit frame to exact rows, and cache
        status = self.message
        status_col = P["GREEN"] if self.message_ok else P["RED"]
        for p_idx, pane in enumerate(self.panes):
            if pane.error:
                status = f"{'LEFT' if p_idx == 0 else 'RIGHT'}: {pane.error}"
                status_col = P["RED"]
                break
        lines.append(fit_ansi(f"  {status_col}{safe_display(status)}{RESET}", max(1, cols - 1)).rstrip())

        lines = lines[:rows]
        while len(lines) < rows:
            lines.append("")
        self.last_lines = lines
        return lines

    def draw(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance to flush to stdout.
          - External Sources:
              * Terminal stdout stream (sys.stdout) and render() dependencies.

        Objective:
          Paint the current interactive frame cleanly from terminal origin
          (cursor home '\\033[H') without trailing newline scroll on the last row,
          delegating to _draw_help_overlay() when the help overlay is open.

        Output:
          - Return (None): Writes frame directly to sys.stdout.
          - Side Effects: Writes ANSI frame sequences to sys.stdout, flushes
            output, and refreshes self.last_lines via render() or
            _draw_help_overlay().

        Example Output:
          None  # full terminal frame painted cleanly without scroll
        """
        if self.show_help_overlay:
            self._draw_help_overlay()
            return
        lines = self.render(animated=True)
        # Join with \033[K\r\n (NO trailing \r\n on row `rows` so terminal never scrolls!)
        body = "\033[K\r\n".join(lines) + "\033[K"
        sys.stdout.write("\033[H" + body + "\033[J")
        sys.stdout.flush()

    def marker_position(self) -> Optional[tuple[int, int]]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance with cached self.last_lines.
          - External Sources:
              * Module globals ANSI_RE and WIDE_AMBIGUOUS (via char_width()).

        Objective:
          Locate the 1-based terminal (row, column) cell coordinates of the
          bottom-right ncrush breathing marker ('⬡' or '⬢') in self.last_lines
          so _read_key_with_pulse() can animate it in place without redrawing
          the entire screen.

        Output:
          - Return (Optional[tuple[int, int]]): 1-based (row, col) coordinates
            of the marker glyph, or None if not found in self.last_lines.
          - Side Effects: None (read-only scan of self.last_lines).

        Example Output:
          (28, 96)
          None
        """
        for row in range(len(self.last_lines) - 1, -1, -1):
            plain = ANSI_RE.sub("", self.last_lines[row])
            pos = max(plain.rfind("⬡"), plain.rfind("⬢"))
            if pos >= 0:
                return row + 1, sum(char_width(ch) for ch in plain[:pos]) + 1
        return None

    def _draw_progress_footer(self, frame_idx: int, label: str, done_n: int, total: int, item_name: str) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * frame_idx (int): Monotonic step index selecting the Braille
                spinner frame from SPINNER_FRAMES.
              * label (str): Action verb shown beside the spinner (e.g. 'Copying',
                'Moving', 'Deleting').
              * done_n (int): Number of items completed so far.
              * total (int): Total number of items in the current batch.
              * item_name (str): Name of the entry currently being processed.
          - External Sources:
              * Terminal geometry via shutil.get_terminal_size((100, 30)),
                sys.stdout stream, SPINNER_FRAMES, WIDE_AMBIGUOUS, and palette P.

        Objective:
          Overwrite the bottom terminal row with a live Braille spinner, optional
          10-cell progress bar (when cols >= 72), completion percentage, and
          sanitized current item name during multi-item file operations.

        Output:
          - Return (None): Writes progress row directly to sys.stdout.
          - Side Effects: Positions cursor to bottom row, clears line, writes
            progress text, and flushes sys.stdout.

        Example Output:
          None  # writes '  ⠙ Copying  ████░░░░░░  40%  · app.py (2/5)' on row N
        """
        size = shutil.get_terminal_size((100, 30))
        cols, rows = size.columns, size.lines
        frame = SPINNER_FRAMES[frame_idx % len(SPINNER_FRAMES)]
        pct = int(round((done_n / max(1, total)) * 100))
        bf, be = ("#", "-") if WIDE_AMBIGUOUS else ("█", "░")
        filled = int(round((pct / 100.0) * 10))
        bar = f"{P['CYAN']}{bf * filled}{P['DARK_GRAY']}{be * (10 - filled)}{RESET}" if cols >= 72 else ""
        bar_seg = f"  {bar} {P['WHITE']}{pct:3d}%{RESET}" if bar else f"  {P['WHITE']}{pct:3d}%{RESET}"
        line = f"  {BOLD}{P['CYAN']}{frame}{RESET} {label}{bar_seg}  {P['GRAY']}· {safe_display(item_name)} ({done_n}/{total}){RESET}"
        sys.stdout.write(f"\033[{rows};1H\033[2K{fit_ansi(line, max(20, cols - 1)).rstrip()}")
        sys.stdout.flush()

    # ── File Operations ─────────────────────────────────────────────────────
    @staticmethod
    def _remove_path(path: Path) -> None:
        """
        Input:
          - Parameters:
              * path (Path): Target file, symbolic link, or directory to remove.
          - External Sources:
              * Filesystem syscalls: Path.is_symlink(), Path.is_dir(),
                Path.unlink(), shutil.rmtree().

        Objective:
          Delete a single filesystem path safely: unlink symlinks (never
          recursing into symlink targets) and regular files, or recursively
          remove real directories via shutil.rmtree(). Raises OSError on failure.

        Output:
          - Return (None): Returns after path removal completes.
          - Side Effects: Permanently unlinks or recursively deletes path on disk.

        Example Output:
          None  # path removed from filesystem
        """
        if path.is_symlink() or not path.is_dir():
            path.unlink()
        else:
            shutil.rmtree(path)

    @staticmethod
    def _copy_path(src: Path, dst: Path) -> None:
        """
        Input:
          - Parameters:
              * src (Path): Source file, symbolic link, or directory to copy.
              * dst (Path): Non-existing destination path to create.
          - External Sources:
              * Filesystem syscalls: os.readlink(), os.symlink(),
                shutil.copytree(..., symlinks=True), shutil.copy2().

        Objective:
          Copy a single filesystem entry to dst while preserving symbolic links
          (recreating link targets instead of dereferencing) and preserving file
          metadata via shutil.copy2(). Raises OSError or shutil.Error on failure.

        Output:
          - Return (None): Returns after copy completes.
          - Side Effects: Creates a symlink, directory tree, or file copy at dst.

        Example Output:
          None  # dst created matching src type and metadata
        """
        if src.is_symlink():
            target = os.readlink(src)
            os.symlink(target, dst, target_is_directory=src.is_dir())
        elif src.is_dir():
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)

    def _open_transfer_popup(self, kind: str) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * kind (str): Transfer operation kind ('copy' or 'move').
          - External Sources:
              * Platform path separator os.sep.

        Objective:
          Prepare and open the bottom confirmation checkpoint for copying or
          moving the active pane's action targets into the opposite pane.
          Suggests other_dir/<name> for single items or other_dir/ for batches,
          or displays an error status if nothing selectable is targeted.

        Output:
          - Return (None): Sets self.popup or updates error status message.
          - Side Effects: Mutates self.popup, or self.message / self.message_ok
            when no targets are selected.

        Example Output:
          None  # self.popup == Popup(kind='copy', items=[...], dest='/other/a.txt', btn=0)
        """
        targets = self.pane.action_targets()
        if not targets:
            self._set_msg(f"Nothing selected to {kind} (use Space to mark or highlight a file)", ok=False)
            return
        if len(targets) == 1:
            suggested = str(self.other.path / targets[0].name)
        else:
            suggested = str(self.other.path) + os.sep
        self.popup = Popup(kind=kind, items=targets, dest=suggested, editing=False, btn=0)

    def _open_delete_popup(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources: None.

        Objective:
          Open the destructive delete confirmation checkpoint for the active
          pane's action targets, defaulting focus to button 1 ('No, Cancel') for
          safety. Displays an error message if no selectable targets exist.

        Output:
          - Return (None): Sets self.popup or updates error status message.
          - Side Effects: Mutates self.popup, or self.message / self.message_ok.

        Example Output:
          None  # self.popup == Popup(kind='delete', items=[...], btn=1)
        """
        targets = self.pane.action_targets()
        if not targets:
            self._set_msg("Nothing selected to delete", ok=False)
            return
        # Default button = 1 (No, Cancel) for safety
        self.popup = Popup(kind="delete", items=targets, btn=1)

    def _open_mkdir_popup(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources: None.

        Objective:
          Open an empty inline 'mkdir' bottom prompt so the user can enter a new
          directory name inside the active pane.

        Output:
          - Return (None): Initializes self.popup for mkdir entry.
          - Side Effects: Sets self.popup = Popup(kind='mkdir', input_buf='').

        Example Output:
          None  # self.popup == Popup(kind='mkdir', input_buf='')
        """
        self.popup = Popup(kind="mkdir", input_buf="")

    def _execute_popup(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance with non-None self.popup.
          - External Sources:
              * Filesystem mutations: Path.mkdir(), _remove_path(), _copy_path(),
                shutil.move(), plus Pane.refresh() on both panes and live
                progress writes to sys.stdout via _draw_progress_footer().

        Objective:
          Consume and execute the confirmed bottom checkpoint ('mkdir', 'delete',
          'copy', or 'move'), validating safety invariants, reporting partial
          per-item failures explicitly, refreshing both panes, and updating the
          status footer.
          Processing rules:
            1. Pop self.popup immediately so the UI returns to dual-pane view.
            2. For 'mkdir': create single-level directory inside active pane
               (exist_ok=False) and report success or OSError.
            3. For 'delete': iterate items with live Braille progress footer,
               remove each via _remove_path(), discard succeeded marks, collect
               per-item OSErrors without aborting remaining items, and refresh
               both panes.
            4. For 'copy'/'move': resolve destination (creating directory when
               multi-item), reject identical src/dst and recursive dir-into-self
               transfers, remove pre-existing overwrite targets, execute copy or
               shutil.move(), track per-item errors, refresh both panes, and
               report summary status.

        Output:
          - Return (None): Updates filesystem, panes, and status message.
          - Side Effects: Clears self.popup, creates/copies/moves/deletes paths
            on disk, writes live progress rows to sys.stdout, refreshes both
            panes, and updates self.message / self.message_ok.

        Example Output:
          None  # self.message == '■ Copied 2 items → ~/dest', self.message_ok == True
        """
        # Step 1: Consume active popup state before running filesystem I/O
        assert self.popup is not None
        pop = self.popup
        self.popup = None

        # Step 2: Execute mkdir checkpoint (single-level creation in active pane)
        if pop.kind == "mkdir":
            name = pop.input_buf.strip()
            if not name:
                self._set_msg("Mkdir cancelled", ok=True)
                return
            try:
                target = (self.pane.path / name).expanduser()
                target.mkdir(parents=False, exist_ok=False)
                self.pane.refresh()
                self._set_msg(f"■ Created directory {target.name}", ok=True)
            except OSError as exc:
                self._set_msg(f"■ Mkdir failed: {exc}", ok=False)
            return

        # Step 3: Execute delete checkpoint with live progress and per-item errors
        if pop.kind == "delete":
            ok_cnt = 0
            errors: list[str] = []
            total = len(pop.items)
            for idx, ent in enumerate(pop.items):
                self._draw_progress_footer(idx, "Deleting", idx, total, ent.name)
                try:
                    self._remove_path(ent.path)
                    self.pane.marked.discard(ent.path)
                    ok_cnt += 1
                except OSError as exc:
                    errors.append(f"{ent.name}: {exc.strerror or exc}")
            self.pane.refresh()
            self.other.refresh()
            if errors:
                self._set_msg(f"■ Deleted {ok_cnt}/{total} (errors: {'; '.join(errors[:2])})", ok=False)
            else:
                unit = "item" if ok_cnt == 1 else "items"
                self._set_msg(f"■ Deleted {ok_cnt} {unit}", ok=True)
            return

        # Step 4: Validate destination root for copy/move (ensuring dir for batches)
        # copy or move
        dst_root = self._resolve_dest(pop.dest)
        if dst_root is None:
            self._set_msg(f"■ {pop.kind.title()} failed: empty destination", ok=False)
            return
        multi = len(pop.items) > 1
        if multi:
            try:
                dst_root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self._set_msg(f"■ Cannot create destination dir {dst_root}: {exc}", ok=False)
                return
            if not dst_root.is_dir():
                self._set_msg(f"■ Destination must be a directory for multi-item {pop.kind}: {dst_root}", ok=False)
                return

        # Step 5: Transfer each item with self/recursion guards and live progress
        ok_cnt = 0
        errors = []
        total = len(pop.items)
        label = "Copying" if pop.kind == "copy" else "Moving"
        for idx, ent in enumerate(pop.items):
            self._draw_progress_footer(idx, label, idx, total, ent.name)
            src = ent.path.absolute()
            target = (dst_root / ent.name) if (multi or dst_root.is_dir()) else dst_root
            try:
                src_res = src.resolve()
                tgt_res = target.resolve() if target.exists() else target
                if tgt_res == src_res:
                    raise OSError("source and destination are identical")
                if ent.is_dir and not ent.is_link and src_res in target.parent.resolve().parents or (ent.is_dir and not ent.is_link and target.parent.resolve() == src_res):
                    raise OSError("cannot copy/move a directory into itself")
                if target.exists() or target.is_symlink():
                    self._remove_path(target)
                if pop.kind == "copy":
                    self._copy_path(src, target)
                else:
                    shutil.move(str(src), str(target))
                self.pane.marked.discard(ent.path)
                ok_cnt += 1
            except (OSError, shutil.Error) as exc:
                errors.append(f"{ent.name}: {getattr(exc, 'strerror', None) or exc}")

        # Step 6: Refresh both panes and report transfer summary or errors
        self.pane.refresh()
        self.other.refresh()
        verb_past = "Copied" if pop.kind == "copy" else "Moved"
        if errors:
            self._set_msg(f"■ {verb_past} {ok_cnt}/{total} (errors: {'; '.join(errors[:2])})", ok=False)
        else:
            unit = "item" if ok_cnt == 1 else "items"
            self._set_msg(f"■ {verb_past} {ok_cnt} {unit} → {self._short_path(dst_root)}", ok=True)

    # ── View / Edit / Help ──────────────────────────────────────────────────
    def open_selected(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Filesystem navigation via self.pane.chdir() or file read + TTY
                viewer loop via self.view_file().

        Objective:
          Execute Enter / Right-arrow on the highlighted entry: descend into
          directories (reporting OSError in the status bar on failure) or open
          regular files in the read-only inline file viewer.

        Output:
          - Return (None): Navigates pane or enters/exits inline viewer.
          - Side Effects: Changes active pane directory and status message, or
            reads file content and paints viewer frames to sys.stdout.

        Example Output:
          None  # self.pane.path updated or inline viewer closed cleanly
        """
        entry = self.pane.selected()
        if not entry:
            return
        if entry.is_dir:
            try:
                self.pane.chdir(entry.path)
                self._set_msg(f"Directory: {self._short_path(self.pane.path)}", ok=True)
            except OSError as exc:
                self._set_msg(f"Cannot open directory: {exc}", ok=False)
            return
        self.view_file(entry.path)

    def view_file(self, path: Path) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * path (Path): File path to inspect read-only in the inline viewer.
          - External Sources:
              * File (read-only): up to first 4 MiB (4,194,304 bytes) of path.
              * Interactive stdin/stdout via self._viewer_loop().

        Objective:
          Load up to 4 MiB from path, decode UTF-8 with replacement characters
          so binary files never crash, enter the interactive line-numbered
          viewer loop, and clean up self.viewer on return. Captures OSError or
          UnicodeError in the status footer.

        Output:
          - Return (None): Returns after user closes the viewer or on error.
          - Side Effects: Reads path from disk, mutates self.viewer transiently,
            draws viewer frames to sys.stdout, and sets status message on error.

        Example Output:
          None  # self.viewer is None upon return
        """
        try:
            with path.open("rb") as handle:
                data = handle.read(4 * 1024 * 1024)
            text = data.decode("utf-8", errors="replace")
            self.viewer = {
                "path": path,
                "lines": text.splitlines() or [""],
                "offset": 0,
                "truncated": len(data) == 4 * 1024 * 1024,
            }
            self._viewer_loop()
            self.viewer = None
        except (OSError, UnicodeError) as exc:
            self._set_msg(f"View failed: {exc}", ok=False)

    def _viewer_loop(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance with non-None self.viewer.
          - External Sources:
              * Terminal geometry via shutil.get_terminal_size((100, 30)),
                sys.stdout for rendering, and raw TTY keystrokes via read_key().

        Objective:
          Run the modal inline file viewer event loop displaying sanitized,
          tab-expanded, line-numbered content with vertical scroll navigation
          (Up/Down/j/k, PgUp/PgDn, Home/End/g/G) until the user exits with
          q/Q/b/B/Esc/F10/Ctrl+C.
          Processing rules:
            1. Compute visible viewport rows and render header with file path.
            2. Sanitize non-printable characters to middle dots, expand tabs to
               4 spaces, clip to width, and emit numbered lines plus footer.
            3. Poll read_key() and update self.viewer['offset'] or return on quit.

        Output:
          - Return (None): Exits when the user presses a close key.
          - Side Effects: Writes full-screen viewer frames to sys.stdout and
            updates self.viewer['offset'].

        Example Output:
          None  # exits cleanly back to dual-pane draw loop
        """
        assert self.viewer is not None
        while True:
            # Step 1: Query terminal size and build viewer title header
            size = shutil.get_terminal_size((100, 30))
            rows, cols = size.lines, size.columns
            view_rows = max(1, rows - 3)
            source = self.viewer["lines"]
            hdr = f"  {BOLD}{P['CYAN']}nmc2 view{RESET}  {P['DARK_GRAY']}{box_char('│')}{RESET}  {P['WHITE']}{safe_display(self._short_path(self.viewer['path']))}{RESET}"
            lines = [fit_ansi(hdr, max(10, cols - 1)).rstrip()]

            # Step 2: Render sanitized numbered lines, pad viewport, and draw footer
            off = self.viewer["offset"]
            num_w = max(3, len(str(len(source))))
            for i, line in enumerate(source[off:off + view_rows], start=off + 1):
                safe = "".join(ch if ch == "\t" or ch.isprintable() else "·" for ch in line).expandtabs(4)
                body = visible_text(safe, max(1, cols - num_w - 6)).rstrip()
                lines.append(f"  {P['DARK_GRAY']}{i:>{num_w}}{RESET} {P['WHITE']}{body}{RESET}")
            while len(lines) < rows - 1:
                lines.append("")
            tail = f"  Lines {off + 1}-{min(len(source), off + view_rows)} / {len(source)}   ↑↓/j/k · PgUp/PgDn · g/G · q/b/Esc close"
            if self.viewer["truncated"]:
                tail += "   [first 4 MiB]"
            lines.append(fit_ansi(f"{P['GRAY']}{tail}{RESET}", max(1, cols - 1)).rstrip())
            body_out = "\033[K\r\n".join(lines[:rows]) + "\033[K"
            sys.stdout.write("\033[H" + body_out + "\033[J")
            sys.stdout.flush()

            # Step 3: Poll key input and update scroll offset or exit viewer
            key = self.read_key()
            if key in ("q", "Q", "b", "B", "ESC", "F10", "CTRL_C"):
                return
            if key in ("UP", "k"):
                self.viewer["offset"] = max(0, off - 1)
            elif key in ("DOWN", "j"):
                self.viewer["offset"] = min(max(0, len(source) - view_rows), off + 1)
            elif key == "PGUP":
                self.viewer["offset"] = max(0, off - view_rows)
            elif key == "PGDN":
                self.viewer["offset"] = min(max(0, len(source) - view_rows), off + view_rows)
            elif key in ("HOME", "g"):
                self.viewer["offset"] = 0
            elif key in ("END", "G"):
                self.viewer["offset"] = max(0, len(source) - view_rows)

    def edit_selected(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Editor resolution via detect_editor() ($VISUAL/$EDITOR/PATH).
              * Subprocess invocation via subprocess.run([*shlex.split(editor),
                str(entry.path)], check=False) with shell=False.
              * Terminal mode transitions via _suspend_for_external() and
                _resume_after_external(), plus Pane.refresh().

        Objective:
          Launch the user's configured external terminal editor on the
          highlighted regular file after cleanly leaving raw mode and alternate
          screen, then restore raw mode/alternate screen and refresh the pane
          when the editor exits. Rejects directories or empty selections.

        Output:
          - Return (None): Updates status message and refreshes active pane.
          - Side Effects: Temporarily restores cooked terminal mode, spawns
            external editor subprocess, re-enters raw alternate screen, refreshes
            self.pane, and updates self.message / self.message_ok.

        Example Output:
          None  # self.message == 'Returned from vim', self.message_ok == True
        """
        entry = self.pane.selected()
        if not entry or entry.is_dir:
            self._set_msg("Highlight a file to edit", ok=False)
            return
        editor = detect_editor()
        try:
            self._suspend_for_external()
            subprocess.run([*shlex.split(editor), str(entry.path)], check=False)
            self._resume_after_external()
            self.pane.refresh()
            self._set_msg(f"Returned from {editor}", ok=True)
        except OSError as exc:
            self._resume_after_external()
            self._set_msg(f"Editor failed ({editor}): {exc}", ok=False)

    def _suspend_for_external(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance holding self.stdin_fd and
                self.original_termios.
          - External Sources:
              * Terminal streams: sys.stdout and termios.tcsetattr() on stdin_fd.

        Objective:
          Temporarily restore normal cursor visibility, leave the alternate
          screen buffer, and reinstate original cooked termios settings before
          handing TTY control to an external child process such as $EDITOR.

        Output:
          - Return (None): Terminal left in cooked normal-screen mode.
          - Side Effects: Writes SGR/DECSET exit escapes to sys.stdout and calls
            termios.tcsetattr(TCSADRAIN) when original_termios is saved.

        Example Output:
          None  # terminal ready for interactive external editor
        """
        sys.stdout.write(RESET + "\033[?25h\033[?1049l")
        sys.stdout.flush()
        if self.original_termios is not None:
            termios.tcsetattr(self.stdin_fd, termios.TCSADRAIN, self.original_termios)

    def _resume_after_external(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance holding self.stdin_fd.
          - External Sources:
              * Terminal streams: sys.stdout and tty.setraw() on stdin_fd.

        Objective:
          Re-enter the alternate screen buffer, hide the cursor, clear the
          viewport, and re-enable raw stdin mode after an external editor exits.

        Output:
          - Return (None): Terminal restored to interactive raw TUI mode.
          - Side Effects: Writes alternate-screen/clear escapes to sys.stdout
            and places self.stdin_fd back into raw mode via tty.setraw().

        Example Output:
          None  # terminal ready for nmc2 redraw
        """
        sys.stdout.write("\033[?1049h\033[?25l\033[2J\033[H")
        sys.stdout.flush()
        tty.setraw(self.stdin_fd)

    def _draw_help_overlay(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
          - External Sources:
              * Terminal geometry via shutil.get_terminal_size((100, 30)),
                sys.stdout stream, VERSION, monotonic clock via ncrush_sig(),
                and module palette P.

        Objective:
          Render a vertically centered, rounded-border keyboard reference box
          with the breathing bottom-right marker and flush it to stdout so any
          subsequent keypress dismisses it back to the dual-pane grid.
          Processing rules:
            1. Define the static list of styled hotkey reference rows.
            2. Compute clamped box width (44..82 cols) and frame rows inside
               top/bottom borders with the bottom-right ncrush_sig() marker.
            3. Vertically center within terminal rows, cache self.last_lines,
               and paint cleanly to sys.stdout without scrolling.

        Output:
          - Return (None): Writes help overlay directly to sys.stdout.
          - Side Effects: Updates self.last_lines and writes ANSI frame output
            to sys.stdout.

        Example Output:
          None  # centered keyboard help card drawn on alternate screen
        """
        # Step 1: Assemble styled hotkey reference lines
        help_lines = [
            f"{BOLD}{P['CYAN']}nmc2 v{VERSION} — Letter-Key Controls{RESET}",
            "",
            f"{P['CYAN']}Tab{RESET}           Switch active pane (cursors & marks preserved)",
            f"{P['CYAN']}↑/↓  j/k{RESET}      Move cursor · PgUp/PgDn · Home/End",
            f"{P['CYAN']}Enter / →{RESET}     Open directory / view file · Backspace/←/b: parent",
            f"{P['CYAN']}Space{RESET}         Toggle mark on item & advance cursor down",
            f"{P['CYAN']}a / x{RESET}         Mark all / Clear all marks in active pane",
            f"{P['CYAN']}v / e{RESET}         View file inline / Edit file ($VISUAL/$EDITOR)",
            f"{P['CYAN']}c / m{RESET}         Copy / Move marked (or current) → bottom confirm popup",
            f"{P['CYAN']}n / d{RESET}         New directory / Delete marked (or current) → confirm popup",
            f"{P['CYAN']}. / /{RESET}         Toggle hidden dotfiles / Live quick substring filter",
            f"{P['CYAN']}s / r{RESET}         Swap left & right panes / Refresh both panes",
            f"{P['CYAN']}? / q{RESET}         Toggle this help / Quit",
            "",
            f"{P['GRAY']}Press any key to return.{RESET}",
        ]

        # Step 2: Build rounded frame borders and clip interior lines to box width
        size = shutil.get_terminal_size((100, 30))
        rows, cols = size.lines, size.columns
        box_w = max(44, min(cols - 4, 82))
        inner_w = box_w - 2
        fill = max(0, inner_w - 2)
        top = f"  {P['DARK_GRAY']}{box_char('╭')}{box_run('─', inner_w)}{box_char('╮')}{RESET}"
        bot = (f"  {P['DARK_GRAY']}{box_char('╰')}{box_run('─', fill)}{RESET}"
               f"{ncrush_sig(animated=True)}{P['DARK_GRAY']}{box_char('─')}{box_char('╯')}{RESET}")
        lines = [top]
        for item in help_lines[:max(3, rows - 4)]:
            body = fit_ansi(item, max(1, inner_w - 2))
            lines.append(f"  {P['DARK_GRAY']}{box_char('│')}{RESET} {body} {P['DARK_GRAY']}{box_char('│')}{RESET}")
        lines.append(bot)

        # Step 3: Vertically center the overlay, store self.last_lines, and paint
        pad_top = max(0, (rows - len(lines)) // 2)
        out_lines = ([""] * pad_top) + lines
        out_lines = out_lines[:rows]
        while len(out_lines) < rows:
            out_lines.append("")
        self.last_lines = out_lines
        body_out = "\033[K\r\n".join(out_lines) + "\033[K"
        sys.stdout.write("\033[H" + body_out + "\033[J")
        sys.stdout.flush()

    # ── Input & Key Routing ─────────────────────────────────────────────────
    def read_key(self) -> Optional[str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance holding raw-mode stdin_fd.
          - External Sources:
              * Non-blocking POSIX I/O on self.stdin_fd via select.select() and
                os.read(), plus monotonic clock via time.monotonic().

        Objective:
          Poll self.stdin_fd for up to 60 ms and decode one raw keypress or
          CSI/SS3 escape sequence into a canonical key token without blocking
          the breathing-marker animation loop.
          Processing rules:
            1. Wait with select.select() up to the 60 ms deadline; return None
               on timeout or EOF.
            2. If byte is ESC (0x1b), wait up to 35 ms for CSI ('[') or SS3 ('O')
               follow-up bytes (up to 8 bytes until alpha or '~') and map arrows,
               Home/End/Del/PgUp/PgDn, and F1..F10; map standalone or unknown
               sequences to 'ESC'.
            3. Normalize control keys (Enter, Tab, Space, Backspace, Ctrl+C,
               Ctrl+L) or return the decoded single character verbatim.

        Output:
          - Return (Optional[str]): Canonical key token ('UP', 'DOWN', 'LEFT',
            'RIGHT', 'HOME', 'END', 'DEL', 'PGUP', 'PGDN', 'F1'..'F10', 'ESC',
            'ENTER', 'TAB', 'SPACE', 'BACKSPACE', 'CTRL_C', 'CTRL_L', or single
            character), or None if no key arrived within 60 ms.
          - Side Effects: Consumes 1..10 bytes from self.stdin_fd when input is
            ready.

        Example Output:
          'DOWN'
          'SPACE'
          'c'
          None  # 60 ms poll timeout elapsed
        """
        # Step 1: Wait up to 60 ms for an initial input byte on raw stdin_fd
        fd = self.stdin_fd
        deadline = time.monotonic() + 0.06
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                return None
            first = os.read(fd, 1)
            if not first:
                return None
            ch = first.decode("utf-8", errors="ignore")

            # Step 2: Decode ESC / CSI / SS3 multi-byte terminal key sequences
            if ch == "\x1b":
                if not select.select([fd], [], [], 0.035)[0]:
                    return "ESC"
                seq = bytearray(os.read(fd, 1))
                if seq in (b"[", b"O"):
                    prefix = seq.decode("ascii", errors="ignore")
                    seq = bytearray()
                    while len(seq) < 8:
                        if not select.select([fd], [], [], 0.02)[0]:
                            break
                        nxt = os.read(fd, 1)
                        if not nxt:
                            break
                        seq.extend(nxt)
                        if nxt.isalpha() or nxt == b"~":
                            break
                    code = seq.decode("ascii", errors="ignore")
                    mapping = {
                        "A": "UP", "B": "DOWN", "C": "RIGHT", "D": "LEFT",
                        "H": "HOME", "F": "END", "3~": "DEL", "5~": "PGUP", "6~": "PGDN",
                        "11~": "F1", "13~": "F3", "14~": "F4", "15~": "F5",
                        "17~": "F6", "18~": "F7", "19~": "F8", "20~": "F9", "21~": "F10",
                    }
                    if prefix == "O":
                        mapping.update({"P": "F1", "R": "F3", "S": "F4"})
                    return mapping.get(code, "ESC")
                return "ESC"

            # Step 3: Normalize control bytes or return single printable character
            if ch in ("\r", "\n"):
                return "ENTER"
            if ch == "\t":
                return "TAB"
            if ch == " ":
                return "SPACE"
            if ch in ("\x7f", "\x08"):
                return "BACKSPACE"
            if ch == "\x03":
                return "CTRL_C"
            if ch == "\x0c":
                return "CTRL_L"
            return ch

    def _handle_popup_key(self, key: str) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance with non-None self.popup.
              * key (str): Canonical key token returned by read_key().
          - External Sources:
              * Indirectly executes filesystem operations via _execute_popup()
                when the user confirms a checkpoint.

        Objective:
          Route keystrokes while a bottom checkpoint popup is open across three
          modes: global Ctrl+C cancellation, inline text input (mkdir name or
          copy/move destination editing), and button checkpoint navigation.
          Processing rules:
            1. Ctrl+C immediately cancels and closes any popup.
            2. In 'mkdir' mode: edit pop.input_buf (printable/Space/Backspace),
               Esc cancels, Enter calls _execute_popup().
            3. When pop.editing is True: edit pop.dest inline; Enter or Esc
               returns to button checkpoint mode.
            4. In button mode: arrows/hjkl/Tab cycle buttons, n/Esc/q cancel,
               e opens dest edit (copy/move), y executes, and Enter/Space
               activates the focused button (0=execute, 1=cancel, 2=edit dest).

        Output:
          - Return (None): Mutates popup state, status message, or executes op.
          - Side Effects: Modifies self.popup fields, closes self.popup, sets
            status message, or invokes self._execute_popup().

        Example Output:
          None  # button focus cycled or confirmed popup executed
        """
        # Step 1: Handle unconditional Ctrl+C cancellation for any popup mode
        assert self.popup is not None
        pop = self.popup
        if key == "CTRL_C":
            self.popup = None
            self._set_msg("Action cancelled", ok=True)
            return

        # Step 2: Handle inline text input for mkdir directory name entry
        # Inline text input for mkdir or dest editing
        if pop.kind == "mkdir":
            if key == "ESC":
                self.popup = None
                self._set_msg("Mkdir cancelled", ok=True)
            elif key == "ENTER":
                self._execute_popup()
            elif key == "BACKSPACE":
                pop.input_buf = pop.input_buf[:-1]
            elif key == "SPACE":
                pop.input_buf += " "
            elif len(key) == 1 and key.isprintable():
                pop.input_buf += key
            return

        # Step 3: Handle inline destination path editing for copy/move popups
        if pop.editing:
            if key == "ESC":
                pop.editing = False
            elif key == "ENTER":
                pop.editing = False
            elif key == "BACKSPACE":
                pop.dest = pop.dest[:-1]
            elif key == "SPACE":
                pop.dest += " "
            elif len(key) == 1 and key.isprintable():
                pop.dest += key
            return

        # Step 4: Handle button focus navigation and confirmation shortcuts
        # Button checkpoint mode (copy / move / delete)
        n_btns = 3 if pop.kind in ("copy", "move") else 2
        if key in ("LEFT", "UP", "h", "k"):
            pop.btn = (pop.btn - 1) % n_btns
        elif key in ("RIGHT", "DOWN", "l", "j", "TAB"):
            pop.btn = (pop.btn + 1) % n_btns
        elif key in ("n", "N", "ESC", "q", "Q"):
            self.popup = None
            self._set_msg(f"{pop.kind.title()} cancelled", ok=True)
        elif key in ("e", "E") and pop.kind in ("copy", "move"):
            pop.editing = True
        elif key in ("y", "Y"):
            self._execute_popup()
        elif key in ("ENTER", "SPACE"):
            if pop.btn == 0:
                self._execute_popup()
            elif pop.btn == 1:
                self.popup = None
                self._set_msg(f"{pop.kind.title()} cancelled", ok=True)
            elif pop.btn == 2 and pop.kind in ("copy", "move"):
                pop.editing = True

    def handle_key(self, key: Optional[str]) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * key (Optional[str]): Key token from _read_key_with_pulse() or
                None / 'RESIZE'.
          - External Sources:
              * Terminal height via shutil.get_terminal_size((100, 30)), plus
                filesystem/editor/viewer touchpoints invoked by action handlers.

        Objective:
          Dispatch a single interactive input event through the modal hierarchy
          (help overlay -> bottom popup -> live filter bar -> main dual-pane
          navigation, multi-select, file operations, and view controls).
          Processing rules:
            1. Ignore None and 'RESIZE' (main loop immediately redraws).
            2. Dismiss help overlay on any key; delegate to _handle_popup_key()
               when self.popup is open; handle live substring filter typing when
               self.filtering is active (preserving Space marks across typing).
            3. Handle cursor navigation, pane switching, directory traversal,
               Space/all/clear multi-selection, and filter activation.
            4. Dispatch view, edit, copy/move/mkdir/delete checkpoints, dotfile
               toggle, pane swap, dual refresh, help overlay, and quit keys.

        Output:
          - Return (None): Updates application, pane, or modal state in place.
          - Side Effects: May mutate self.running, self.active, self.filtering,
            self.popup, self.show_help_overlay, Pane state, status message, or
            invoke viewer, external editor, or filesystem operations.

        Example Output:
          None  # cursor moved, item marked, popup opened, or self.running = False
        """
        # Step 1: Ignore empty/resize ticks and handle modal overlays/filter bar
        if key is None or key == "RESIZE":
            return

        if self.show_help_overlay:
            self.show_help_overlay = False
            return

        if self.popup is not None:
            self._handle_popup_key(key)
            return

        if self.filtering:
            if key == "ESC":
                self.filtering = False
                self.pane.filter_query = ""
                self.pane.index = self.pane.scroll = 0
                self.pane.refresh(clear_missing_marks=False)
            elif key == "ENTER":
                self.filtering = False
            elif key == "BACKSPACE":
                self.pane.filter_query = self.pane.filter_query[:-1]
                self.pane.index = self.pane.scroll = 0
                self.pane.refresh(clear_missing_marks=False)
            elif key == "SPACE":
                self.pane.filter_query += " "
                self.pane.index = self.pane.scroll = 0
                self.pane.refresh(clear_missing_marks=False)
            elif len(key) == 1 and key.isprintable():
                self.pane.filter_query += key
                self.pane.index = self.pane.scroll = 0
                self.pane.refresh(clear_missing_marks=False)
            return

        # Step 2: Compute current viewport row count for page/cursor movement
        rows = shutil.get_terminal_size((100, 30)).lines
        visible_rows = max(3, rows - 9)

        # Step 3: Dispatch navigation, directory traversal, and selection hotkeys
        if key in ("CTRL_C", "q", "Q", "F10"):
            self.running = False
        elif key == "TAB":
            self.active = 1 - self.active
            self._set_msg(f"Active pane: {'LEFT' if self.active == 0 else 'RIGHT'}", ok=True)
        elif key in ("UP", "k"):
            self.pane.move(-1, visible_rows)
        elif key in ("DOWN", "j"):
            self.pane.move(1, visible_rows)
        elif key == "PGUP":
            self.pane.move(-visible_rows, visible_rows)
        elif key == "PGDN":
            self.pane.move(visible_rows, visible_rows)
        elif key == "HOME":
            self.pane.select_edge(False, visible_rows)
        elif key == "END":
            self.pane.select_edge(True, visible_rows)
        elif key in ("ENTER", "RIGHT"):
            self.open_selected()
        elif key in ("BACKSPACE", "LEFT", "b", "B"):
            if self.pane.path.parent != self.pane.path:
                self.pane.chdir(self.pane.path.parent)
                self._set_msg(f"Directory: {self._short_path(self.pane.path)}", ok=True)
        elif key == "SPACE":
            self.pane.toggle_mark_current(visible_rows)
            cnt, total = self.pane.marked_stats()
            if cnt:
                self._set_msg(f"Marked {cnt} item(s) ({fmt_bytes(total)})", ok=True)
            else:
                self._set_msg("All marks cleared", ok=True)
        elif key in ("a", "A"):
            cnt = self.pane.toggle_mark_all()
            self._set_msg(f"Marked {cnt} item(s)" if cnt else "Cleared all marks", ok=True)
        elif key in ("x", "X", "ESC"):
            if self.pane.filter_query:
                self.pane.filter_query = ""
                self.pane.refresh(clear_missing_marks=False)
                self._set_msg("Filter cleared", ok=True)
            elif self.pane.marked:
                self.pane.marked.clear()
                self._set_msg("Cleared all marks", ok=True)
            else:
                self._set_msg("Ready", ok=True)
        elif key == "/":
            self.filtering = True

        # Step 4: Dispatch view, edit, checkpoint file ops, and display controls
        elif key in ("v", "V", "F3"):
            ent = self.pane.selected()
            if ent and not ent.is_dir:
                self.view_file(ent.path)
            else:
                self._set_msg("Highlight a file to view", ok=False)
        elif key in ("e", "E", "F4"):
            self.edit_selected()
        elif key in ("c", "C", "F5"):
            self._open_transfer_popup("copy")
        elif key in ("m", "M", "F6"):
            self._open_transfer_popup("move")
        elif key in ("n", "N", "F7"):
            self._open_mkdir_popup()
        elif key in ("d", "D", "DEL", "F8"):
            self._open_delete_popup()
        elif key == ".":
            self.pane.show_hidden = not self.pane.show_hidden
            self.pane.refresh()
            self._set_msg(f"Hidden dotfiles: {'shown' if self.pane.show_hidden else 'hidden'}", ok=True)
        elif key in ("s", "S", "F9"):
            self.panes.reverse()
            self.active = 1 - self.active
            self._set_msg("Panes swapped", ok=True)
        elif key in ("r", "R", "CTRL_L"):
            for pane in self.panes:
                pane.refresh()
            self._set_msg("Both panes refreshed", ok=True)
        elif key in ("?", "F1"):
            self.show_help_overlay = True

    def _read_key_with_pulse(self, marker: Optional[tuple[int, int]]) -> Optional[str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Application instance.
              * marker (Optional[tuple[int, int]]): 1-based (row, col) position
                of the bottom-right breathing marker, or None if unavailable.
          - External Sources:
              * Raw stdin polling via self.read_key(), terminal geometry via
                shutil.get_terminal_size((100, 30)), monotonic clock via
                ncrush_sig(), and sys.stdout cursor-addressed updates.

        Objective:
          Wait for the next keypress or terminal resize event while smoothly
          animating the single bottom-right '⬡'/'⬢' marker cell in place every
          60 ms idle tick without flickering or redrawing the full screen.

        Output:
          - Return (Optional[str]): Canonical key token from read_key(), or
            'RESIZE' when terminal dimensions change from self.term_size.
          - Side Effects: Writes cursor-positioned marker updates to sys.stdout
            and consumes key bytes from self.stdin_fd.

        Example Output:
          'TAB'
          'RESIZE'
        """
        while True:
            key = self.read_key()
            if key is not None:
                return key
            if shutil.get_terminal_size((100, 30)) != self.term_size:
                return "RESIZE"
            if marker:
                row, col = marker
                sys.stdout.write(f"\033[{row};{col}H{ncrush_sig(animated=True)}")
                sys.stdout.flush()

    def run(self) -> int:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Initialized application instance.
          - External Sources:
              * TTY checks on sys.stdin/sys.stdout, POSIX termios/tty raw mode
                on self.stdin_fd, SIGTERM signal handler installation, and
                alternate-screen ANSI I/O on sys.stdout / sys.stderr.

        Objective:
          Run the interactive full-screen TUI lifecycle safely with guaranteed
          terminal and signal restoration in a finally block on normal exit,
          Ctrl+C, or SIGTERM.
          Processing rules:
            1. Fail closed with exit code 2 and stderr hint if stdin or stdout
               is not a TTY.
            2. Save original termios and SIGTERM handler; map SIGTERM to
               KeyboardInterrupt so shutdown runs the same cleanup path.
            3. Enter raw mode and alternate screen, loop draw -> pulse/poll ->
               handle_key until self.running is False, then always restore
               termios, cursor visibility, main screen, and prior SIGTERM.

        Output:
          - Return (int): 0 on clean interactive exit, or 2 when stdin/stdout
            are not interactive TTYs.
          - Side Effects: Switches terminal into/out of raw mode and alternate
            screen, installs/restores SIGTERM handler, paints frames to stdout,
            and executes user-confirmed actions.

        Example Output:
          0  # user pressed 'q' or Ctrl+C in interactive terminal
          2  # invoked without TTY stdin/stdout
        """
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            print("nmc2 needs an interactive terminal; use -s / --static for a snapshot.", file=sys.stderr)
            return 2
        self.original_termios = termios.tcgetattr(self.stdin_fd)
        prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, lambda _s, _f: (_ for _ in ()).throw(KeyboardInterrupt()))
        try:
            tty.setraw(self.stdin_fd)
            sys.stdout.write("\033[?1049h\033[?25l\033[2J\033[H")
            sys.stdout.flush()
            while self.running:
                self.draw()
                marker = self.marker_position()
                key = self._read_key_with_pulse(marker)
                self.handle_key(key)
        except KeyboardInterrupt:
            pass
        finally:
            try:
                termios.tcsetattr(self.stdin_fd, termios.TCSADRAIN, self.original_termios)
            except (OSError, termios.error):
                pass
            sys.stdout.write(RESET + "\033[?25h\033[?1049l")
            sys.stdout.flush()
            signal.signal(signal.SIGTERM, prev_sigterm)
        return 0

    def static(self, count: int = 10) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC2): Initialized application instance.
              * count (int): Number of directory entry rows to render per pane
                (clamped to >= 3; default 10).
          - External Sources:
              * Terminal width via self._pane_widths(), read-only pane entry
                rendering, and standard output stream (sys.stdout via print()).

        Objective:
          Emit a single non-interactive dual-pane snapshot with static '⬡'
          marker and per-pane path/entry-count summary lines, suitable for pipes,
          CI smoke tests, and non-TTY invocations.

        Output:
          - Return (None): Prints snapshot lines directly to sys.stdout.
          - Side Effects: Writes formatted dual-pane snapshot lines to sys.stdout.

        Example Output:
          None  # prints title, dual-pane box with 10 rows, and LEFT/RIGHT totals
        """
        left, right = self.panes
        lw, rw = self._pane_widths()
        rows = max(3, count)
        print(self._title_line())
        print(self._border_top())
        print(self._pane_line(self._pane_title(left, 0, lw), self._pane_title(right, 1, rw)))
        print(self._pane_line(self._column_header(lw, self.active == 0), self._column_header(rw, self.active == 1)))
        print(self._border_mid())
        for r in range(rows):
            print(self._pane_line(self._entry_row(left, r, 0, lw), self._entry_row(right, r, 1, rw)))
        print(self._border_bottom_dual(animated=False))
        for idx, pane in enumerate(self.panes):
            print(f"  {P['GRAY']}{'LEFT' if idx == 0 else 'RIGHT'}: {pane.path} ({len(pane.entries)} entries){RESET}")


def main(argv: Optional[list[str]] = None) -> int:
    """
    Input:
      - Parameters:
          * argv (Optional[list[str]]): Optional CLI argument list passed to
            argparse.ArgumentParser.parse_args(), or None to read sys.argv[1:].
      - External Sources:
          * Process arguments sys.argv (when argv is None).
          * TTY probes sys.stdin.isatty() and sys.stdout.isatty().
          * Module global WIDE_AMBIGUOUS, environment/TTY theme detection,
            filesystem directory scans, and interactive TTY I/O via NcrushMC2.

    Objective:
      Parse CLI flags (LEFT, RIGHT, -a/--all, -s/--static, --theme,
      --wide-ambiguous, -v/--version), initialize NcrushMC2 with resolved paths,
      and run either a non-interactive static snapshot (when --static is passed
      or stdio is not a TTY) or the full interactive TUI event loop.

    Output:
      - Return (int): Process exit code: 0 on clean exit or static snapshot,
        2 on invalid CLI arguments (SystemExit from argparse) or TTY error.
      - Side Effects: May set module global WIDE_AMBIGUOUS, mutates global P via
        NcrushMC2, prints static snapshot or drives full-screen raw TTY I/O.

    Example Output:
      0  # main(['--static', '/repo', '/repo/examples'])
      0  # main([]) after user quits interactive session
    """
    parser = argparse.ArgumentParser(
        prog="nmc2",
        description="ncrush dual-pane file manager with letter hotkeys, Space multi-select & bottom checkpoints",
    )
    parser.add_argument("left", nargs="?", default=".", help="left pane directory (default: current directory)")
    parser.add_argument("right", nargs="?", help="right pane directory (default: same as left)")
    parser.add_argument("-a", "--all", dest="show_hidden", action="store_true", help="show hidden dotfiles")
    parser.add_argument("-s", "--static", action="store_true", help="print static two-pane snapshot and exit")
    parser.add_argument("--theme", choices=("dark", "light"), help="force terminal theme")
    parser.add_argument("--wide-ambiguous", action="store_true", help="CJK ambiguous-wide ASCII border mode")
    parser.add_argument("-v", "--version", action="version", version=f"nmc2 v{VERSION}")
    args = parser.parse_args(argv)

    global WIDE_AMBIGUOUS
    if args.wide_ambiguous:
        WIDE_AMBIGUOUS = True
    left = Path(args.left).expanduser().absolute()
    right = Path(args.right).expanduser().absolute() if args.right else left
    app = NcrushMC2(left, right, theme=args.theme, show_hidden=args.show_hidden)
    if args.static or not (sys.stdin.isatty() and sys.stdout.isatty()):
        app.static()
        return 0
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
