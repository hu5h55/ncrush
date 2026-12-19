#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
nmc (ncrush mc) — Zero-Dependency Dual-Pane Terminal File Manager.

Usage:
  nmc [LEFT] [RIGHT] [--static] [--theme dark|light] [--wide-ambiguous]
    LEFT              Left pane directory (default: current directory)
    RIGHT             Right pane directory (default: same as LEFT)
    --static          Print a static, ANSI-free dual-pane snapshot
    --theme           Force 'dark' or 'light' palette (skips OSC 11 probe)
    --wide-ambiguous  Treat East Asian Ambiguous glyphs as 2 cells, ASCII box

Keys:
  Tab switch pane | Up/Down or j/k move | PgUp/PgDn page | Home/End edge
  Enter open/view | Backspace parent | F1 help | F3 view | F4 edit
  F5 copy | F6 move/rename | F7 mkdir | F8 delete | F9 swap | Ctrl+L/r refresh
  F10 / q / Ctrl+C quit

Purpose:
  Provide a portable, Midnight Commander-inspired dual-pane TUI file manager
  styled with the ncrush design language for Python 3.9+ on POSIX terminals
  (Linux/macOS), with zero third-party dependencies, automatic OSC 11
  light/dark theme adaptation, dual TTY/static output, an inline 4 MiB
  bounded file viewer, and the bottom-right breathing hexagon signature.

Architecture & Data Flow:
  CLI args (main) -> NcrushMC(left, right, theme) -> set_theme() /
  detect_theme() -> Pane.refresh() directory scan -> static() ANSI-free
  snapshot or run() raw-mode alt-screen loop -> render()/draw() ->
  _read_key_with_pulse() surgical 1-cell signature pulse -> handle_key()
  navigation and file-operation dispatch.

External Dependencies & Touchpoints:
  - Python 3.9+ standard library only (argparse, os, select, shlex, shutil,
    signal, stat, subprocess, termios, tty, unicodedata, optional readline).
  - Filesystem reads via os.scandir(), Path.resolve(), Path.lstat(),
    Path.stat(), os.readlink(), and bounded binary reads (up to 4 MiB).
  - Filesystem writes (only on explicit user action F5/F6/F7/F8):
    shutil.copy2(), shutil.copytree(), os.symlink(), shutil.move(),
    Path.mkdir(), Path.unlink(), and shutil.rmtree().
  - Optional /dev/tty read/write for OSC 11 background luminance query and
    stdin/stdout raw-mode termios control.
  - External editor subprocess via subprocess.run() with shell=False on F4
    using $VISUAL, $EDITOR, or fallback 'emacs -nw'.
  - Environment variables: NCRUSH_THEME, NCRUSH_WIDE_AMBIGUOUS, TERM,
    TERM_PROGRAM, COLORTERM, COLORFGBG, STY, TMUX, VISUAL, EDITOR.

Security & Trust Boundaries:
  - Privileges: Runs strictly as the invoking unprivileged user; never
    invokes sudo or elevates privileges.
  - Subprocess safety: Only F4 (edit_selected) spawns a subprocess, using
    subprocess.run([*shlex.split(editor), str(entry.path)], check=False)
    with shell=False; editor command comes from user environment ($VISUAL /
    $EDITOR) or fallback 'emacs -nw'.
  - File system writes: Read-only during browsing, viewing, and --static
    mode. Copy/move overwrite and delete require explicit interactive y/N
    confirmation; all filenames and error messages are sanitized through
    safe_display() before rendering to prevent terminal escape injection.
  - Terminal safety: Original termios attributes, cursor visibility, normal
    screen buffer, and SIGTERM handler are restored in a finally block on
    exit and around external editor invocation.
  - Network egress & privacy: Zero network connections.
  - Secret handling: Never reads, logs, transmits, or persists credentials
    or environment secrets.

Exit Codes:
  - 0: Clean completion (interactive quit, --static output, or piped fallback).
  - 2: Interactive run() invoked without a TTY stdin/stdout, or invalid CLI
       arguments (from argparse).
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
import stat
import subprocess
import sys
import termios
import time
import tty
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

VERSION = "0.2.0"
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
OSC11_RE = re.compile(r"rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)")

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
WIDE_AMBIGUOUS = os.environ.get("NCRUSH_WIDE_AMBIGUOUS", "").lower() in {"1", "true", "yes"}
BOX = dict(zip("╭╮╰╯│─├┤┬┴┼", "++++|-+++++"))


def parse_osc11_luminance(response: str) -> Optional[float]:
    """
    Input:
      - Parameters:
          * response (str): Raw ASCII-decoded terminal reply to an OSC 11
            background color query (e.g. 'ESC]11;rgb:1e1e/1e1e/2e2eBEL').
      - External Sources:
          * Module regex constant OSC11_RE.

    Objective:
      Extract normalized RGB channel values from an OSC 11 terminal response
      and compute relative perceptual luminance (Rec. 709 coefficients) so
      detect_theme() can classify the terminal background as dark or light.
      Processing rules:
        1. Search response with OSC11_RE for 'rgb:R/G/B' hexadecimal components.
        2. Return None immediately if no valid match is found.
        3. Normalize each hex channel independently by (16^len(part) - 1) to
           support 4-bit, 8-bit, 12-bit, or 16-bit terminal replies, then
           compute 0.2126*R + 0.7152*G + 0.0722*B.

    Output:
      - Return (Optional[float]): Luminance in [0.0, 1.0] when parsed;
        None if response does not contain a valid rgb:R/G/B payload.
      - Side Effects: None (pure function).

    Example Output:
      0.12352941176470589   # dark background 'rgb:1e1e/1e1e/2e2e'
      None                  # unrecognized or empty terminal reply
    """
    match = OSC11_RE.search(response)
    if not match:
        return None
    rgb = [int(part, 16) / ((16 ** len(part)) - 1) for part in match.groups()]
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def detect_theme() -> str:
    """
    Input:
      - Parameters: None.
      - External Sources:
          * Environment variables: NCRUSH_THEME, TERM, STY, TMUX, COLORFGBG.
          * Terminal streams and devices: sys.stdin, sys.stderr, and optional
            /dev/tty (opened read/write with O_NOCTTY when stderr is not a TTY).
          * POSIX terminal control: termios.tcgetattr/tcsetattr, select.select,
            os.write (OSC 11 query), os.read, and time.monotonic().
          * Module constant THEMES.

    Objective:
      Determine whether the active terminal uses a 'light' or 'dark'
      background without corrupting terminal state or hanging in multiplexers.
      Processing rules:
        1. Honor NCRUSH_THEME if it matches a key in THEMES ('dark'/'light').
        2. If stdin is a TTY, TERM is non-empty/non-dumb, and not inside plain
           GNU screen (STY or TERM='screen*' without TMUX), issue an OSC 11
           query in non-canonical no-echo mode with a short deadline (40 ms in
           tmux, 120 ms otherwise) and classify luminance >= 0.5 as 'light'.
        3. Always restore prior termios flags and close /dev/tty if opened.
        4. Fall back to COLORFGBG background index (7, 15, or 244..255 -> 'light'),
           and finally default safely to 'dark'.

    Output:
      - Return (str): Either 'dark' or 'light'.
      - Side Effects: Temporarily toggles termios ECHO/ICANON flags on stdin or
        /dev/tty, writes an OSC 11 escape query to the TTY, reads the reply,
        and restores original terminal attributes before returning.

    Example Output:
      'dark'
      'light'
    """
    # Step 1: Honor explicit user override via NCRUSH_THEME environment variable.
    forced = os.environ.get("NCRUSH_THEME", "").strip().lower()
    if forced in THEMES:
        return forced

    # Step 2: Check TTY and multiplexer guards before issuing an OSC 11 probe.
    term = os.environ.get("TERM", "")
    in_screen = bool(os.environ.get("STY")) or term.startswith("screen")
    in_tmux = bool(os.environ.get("TMUX"))
    if sys.stdin.isatty() and term not in ("", "dumb") and not (in_screen and not in_tmux):
        in_fd = out_fd = None
        close_fd = False
        try:
            if sys.stderr.isatty():
                in_fd, out_fd = sys.stdin.fileno(), sys.stderr.fileno()
            else:
                in_fd = out_fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
                close_fd = True
        except OSError:
            in_fd = None
        # Step 3: Query terminal background via OSC 11 under bounded timeout and restore termios.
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
                deadline = time.monotonic() + (0.04 if in_tmux else 0.12)
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([in_fd], [], [], 0.015)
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

    # Step 4: Fall back to COLORFGBG heuristic and default safely to 'dark'.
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
          * name (Optional[str]): Requested theme name ('dark' or 'light'),
            or None to auto-detect via detect_theme().
      - External Sources:
          * Module constant THEMES and module global palette P.
          * Indirectly reads detect_theme() sources when name is not in THEMES.

    Objective:
      Select the active color palette dictionary and bind it to module global P.
      If name is present in THEMES it is used directly without probing the TTY;
      otherwise detect_theme() resolves the theme automatically.

    Output:
      - Return (str): The resolved theme name ('dark' or 'light').
      - Side Effects: Mutates module global P to THEMES[chosen]; may perform
        an OSC 11 TTY probe when auto-detecting.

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
          * Python stdlib unicodedata tables (combining, east_asian_width).
          * Module global flag WIDE_AMBIGUOUS.

    Objective:
      Compute the rendered terminal column width (0, 1, or 2 cells) of a
      single character so box alignment and truncation stay exact across
      combining marks, CJK wide/fullwidth glyphs, and optional CJK Ambiguous
      width terminals.
      Processing rules:
        1. Combining marks return 0 cells.
        2. East Asian Wide ('W') or Fullwidth ('F') characters return 2 cells.
        3. East Asian Ambiguous ('A') characters return 2 cells when
           WIDE_AMBIGUOUS is True, else 1 cell.
        4. All other characters return 1 cell.

    Output:
      - Return (int): Terminal display width (0, 1, or 2).
      - Side Effects: None (pure function of ch and WIDE_AMBIGUOUS).

    Example Output:
      1   # char_width('a')
      2   # char_width('日')
      0   # char_width('\u0301')
    """
    if unicodedata.combining(ch):
        return 0
    ea = unicodedata.east_asian_width(ch)
    return 2 if ea in ("W", "F") or (WIDE_AMBIGUOUS and ea == "A") else 1


def vis_len(text: str) -> int:
    """
    Input:
      - Parameters:
          * text (str): Arbitrary string that may contain ANSI CSI SGR escape
            sequences and multibyte Unicode characters.
      - External Sources:
          * Module regex constant ANSI_RE and char_width() (reads WIDE_AMBIGUOUS).

    Objective:
      Calculate the visible terminal cell width of text by stripping ANSI CSI
      escape sequences and summing char_width() across all remaining characters.

    Output:
      - Return (int): Non-negative visible column count.
      - Side Effects: None (pure function).

    Example Output:
      9   # vis_len('\033[1mncrush mc\033[0m')
    """
    return sum(char_width(ch) for ch in ANSI_RE.sub("", text))


def safe_display(value: object) -> str:
    """
    Input:
      - Parameters:
          * value (object): Any filename, path, or error object to render in
            the terminal UI.
      - External Sources: None.

    Objective:
      Sanitize untrusted strings (such as filenames or OS exception messages)
      before printing so embedded tabs, newlines, or raw terminal control/ESC
      bytes cannot break box geometry or inject ANSI escape sequences.
      Processing rules:
        1. Convert value via str(value).
        2. Escape tab as literal '\\t' and CR/LF as literal '\\n'.
        3. Keep printable characters verbatim; escape non-printable code points
           as '\\xNN' (<= 0xFF) or '\\uNNNN' (> 0xFF).

    Output:
      - Return (str): Single-line printable string free of raw control bytes.
      - Side Effects: None (pure function).

    Example Output:
      'report\\x1b[31m.txt'   # safe_display('report\x1b[31m.txt')
      'line1\\nline2'         # safe_display('line1\nline2')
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
          * text (str): Plain text (without ANSI escapes) to fit into a fixed
            terminal column width.
          * width (int): Target terminal cell width (<= 0 yields empty string).
          * ellipsis (str): Trailing indicator appended when text overflows
            width (default '..').
      - External Sources:
          * char_width() (reads WIDE_AMBIGUOUS).

    Objective:
      Truncate plain text strictly by terminal display cells (not Python code
      point count) and right-pad with spaces to occupy exactly width columns.
      Processing rules:
        1. Return '' immediately when width <= 0.
        2. Accumulate characters while used + char_width(ch) <= width.
        3. If truncated and width >= len(ellipsis), pop trailing characters
           until ellipsis fits cleanly, then append ellipsis.
        4. Pad remaining slack with ASCII spaces so final cell width == width.

    Output:
      - Return (str): Clipped and space-padded string spanning exactly width
        cells (or '' if width <= 0).
      - Side Effects: None (pure function).

    Example Output:
      'readme..  '   # visible_text('readme_long.md', 8) -> 'readme..'
      'hi   '        # visible_text('hi', 5)
    """
    if width <= 0:
        return ""
    out, used = [], 0
    limit = width
    clipped = False
    for ch in text:
        cw = char_width(ch)
        if used + cw > limit:
            clipped = True
            break
        out.append(ch)
        used += cw
    if clipped and width >= len(ellipsis):
        while used + len(ellipsis) > width and out:
            last = out.pop()
            used -= char_width(last)
        out.append(ellipsis)
        used += len(ellipsis)
    return "".join(out) + (" " * max(0, width - used))


def fit_ansi(text: str, width: int) -> str:
    """
    Input:
      - Parameters:
          * text (str): Styled string that may contain ANSI CSI SGR codes.
          * width (int): Target visible cell width for the rendered cell/pane.
      - External Sources:
          * Module constants ANSI_RE, RESET, and char_width()/vis_len().

    Objective:
      Fit an ANSI-styled string into exactly width visible terminal cells
      without corrupting or slicing inside escape sequences.
      Processing rules:
        1. If vis_len(text) <= width, return text right-padded with spaces.
        2. Otherwise reserve 2 cells for '..' when width >= 4 and walk literal
           segments between ANSI_RE matches, preserving SGR codes while stopping
           at the visible cell limit.
        3. Append '..' (when width >= 4), emit RESET to prevent style bleed
           into neighboring borders, and right-pad any remaining slack.

    Output:
      - Return (str): ANSI-safe string whose visible column width equals width.
      - Side Effects: None (pure function).

    Example Output:
      '\033[38;5;117mabc..\033[0m'   # fit_ansi('\033[38;5;117mabcdefg\033[0m', 5)
    """
    # Step 1: Fast path when visible length already fits within target width.
    current = vis_len(text)
    if current <= width:
        return text + (" " * (width - current))
    # Step 2: Walk literal segments between ANSI CSI matches up to the cell limit.
    limit = max(0, width - 2) if width >= 4 else width
    out: list[str] = []
    pos = 0
    used = 0
    clipped = False
    for match in ANSI_RE.finditer(text):
        segment = text[pos:match.start()]
        for ch in segment:
            cw = char_width(ch)
            if used + cw > limit:
                clipped = True
                break
            out.append(ch)
            used += cw
        if clipped:
            break
        out.append(match.group(0))
        pos = match.end()
    if not clipped:
        for ch in text[pos:]:
            cw = char_width(ch)
            if used + cw > limit:
                clipped = True
                break
            out.append(ch)
            used += cw
    # Step 3: Append ellipsis, close SGR styling with RESET, and right-pad slack.
    suffix = ".." if width >= 4 else ""
    used += len(suffix)
    out.append(suffix)
    out.append(RESET)
    out.append(" " * max(0, width - used))
    return "".join(out)


def color_text(text: str, color: str, bold: bool = False, dim: bool = False) -> str:
    """
    Input:
      - Parameters:
          * text (str): Content to wrap in ANSI SGR escape sequences.
          * color (str): ANSI foreground/background SGR prefix from palette P.
          * bold (bool): Prepend SGR bold when True (default False).
          * dim (bool): Prepend SGR dim when True (default False).
      - External Sources:
          * Module constants DIM, BOLD, RESET.

    Objective:
      Wrap text in optional DIM/BOLD modifiers plus the requested color prefix
      and terminate with RESET so styling never leaks across UI elements.

    Output:
      - Return (str): Styled ANSI string ending in RESET.
      - Side Effects: None (pure function).

    Example Output:
      '\033[1m\033[38;5;117mncrush mc\033[0m'
    """
    return f"{DIM if dim else ''}{BOLD if bold else ''}{color}{text}{RESET}"


def ncrush_sig(animated: bool = True) -> str:
    """
    Input:
      - Parameters:
          * animated (bool): If True, compute time-phased breathing brightness
            and glyph phase; if False, render a static muted outline hexagon
            suitable for --static snapshots (default True).
      - External Sources:
          * Module palette P ('DARK_GRAY', 'SIG_LO', 'SIG_HI') and RESET.
          * Monotonic clock time.monotonic().
          * Environment variables TERM_PROGRAM, TERM, COLORTERM.

    Objective:
      Render the signature bottom-right ncrush breathing hexagon marker
      (open '⬡' / filled '⬢') tinted to match the active theme border tone.
      Processing rules:
        1. When animated is False, return P['DARK_GRAY'] + '⬡' + RESET.
        2. Otherwise drive a logistic-shaped sine wave from time.monotonic()
           between SIG_LO and SIG_HI and pick '⬢' when s > 0 else '⬡'.
        3. Emit 24-bit RGB SGR on confirmed truecolor terminals (excluding
           macOS Apple_Terminal and dumb/unset TERM), or map to the 256-color
           grayscale ramp (232..255) as a portable fallback.

    Output:
      - Return (str): Single visible-cell ANSI-styled hexagon glyph string.
      - Side Effects: None (read-only clock and environment inspection).

    Example Output:
      '\033[38;5;238m⬡\033[0m'        # animated=False (dark theme)
      '\033[38;2;53;53;53m⬢\033[0m'   # animated=True on truecolor terminal
    """
    if not animated:
        return f"{P['DARK_GRAY']}⬡{RESET}"
    s = math.sin(-time.monotonic() * 3.0)
    value = int(P["SIG_LO"] + (P["SIG_HI"] - P["SIG_LO"]) / (1.0 + math.exp(-5.0 * s)))
    glyph = "⬢" if s > 0 else "⬡"
    truecolor = (
        os.environ.get("TERM_PROGRAM") != "Apple_Terminal"
        and os.environ.get("TERM", "") not in ("", "dumb")
        and (os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")
             or os.environ.get("TERM_PROGRAM", "") in ("iTerm.app", "WezTerm", "vscode", "ghostty", "Alacritty", "kitty", "Hyper"))
    )
    if truecolor:
        return f"\033[38;2;{value};{value};{value}m{glyph}{RESET}"
    idx = 232 + max(0, min(23, round((value - 8) / 10)))
    return f"\033[38;5;{idx}m{glyph}{RESET}"


def box_char(ch: str) -> str:
    """
    Input:
      - Parameters:
          * ch (str): Single Unicode box-drawing character (e.g. '╭', '─', '│').
      - External Sources:
          * Module global WIDE_AMBIGUOUS and translation table BOX.

    Objective:
      Return the Unicode box-drawing glyph as-is on standard terminals, or
      substitute its 1-cell ASCII fallback from BOX when WIDE_AMBIGUOUS is
      enabled so borders never misalign in CJK Ambiguous-width terminals.

    Output:
      - Return (str): Single-cell border character (Unicode or ASCII fallback).
      - Side Effects: None (pure function).

    Example Output:
      '╭'   # when WIDE_AMBIGUOUS is False
      '+'   # when WIDE_AMBIGUOUS is True
    """
    return BOX.get(ch, ch) if WIDE_AMBIGUOUS else ch


def box_run(ch: str, count: int) -> str:
    """
    Input:
      - Parameters:
          * ch (str): Box-drawing character to repeat.
          * count (int): Repetition count (clamped to >= 0).
      - External Sources:
          * box_char() (reads WIDE_AMBIGUOUS and BOX).

    Objective:
      Build a horizontal border segment of length max(0, count) using
      box_char(ch) so negative terminal-width math never raises or misaligns.

    Output:
      - Return (str): Repeated border string of length max(0, count).
      - Side Effects: None (pure function).

    Example Output:
      '─────'   # box_run('─', 5) with WIDE_AMBIGUOUS=False
      ''        # box_run('─', -2)
    """
    return box_char(ch) * max(0, count)


def fmt_size(path: Path, is_dir: bool, is_link: bool) -> str:
    """
    Input:
      - Parameters:
          * path (Path): Filesystem path whose size should be formatted.
          * is_dir (bool): True if the entry resolves to a directory.
          * is_link (bool): True if the entry itself is a symbolic link.
      - External Sources:
          * Filesystem metadata syscall path.lstat() (read-only, does not
            follow symlinks).

    Objective:
      Format a directory entry's size column as a compact human-readable token
      for the dual-pane table.
      Processing rules:
        1. Real directories (is_dir and not is_link) render as '<DIR>'.
        2. Files and symlinks call path.lstat().st_size; on OSError return '?'.
        3. Scale bytes in binary steps of 1024 across B/K/M/G/T, rendering
           exact integers for B and one decimal place for K through T.

    Output:
      - Return (str): Formatted size string ('<DIR>', '?', '42B', '1.5K', etc.).
      - Side Effects: Read-only lstat() syscall on path when not a plain dir.

    Example Output:
      '<DIR>'
      '3.4K'
      '512B'
    """
    if is_dir and not is_link:
        return "<DIR>"
    try:
        size = path.lstat().st_size
    except OSError:
        return "?"
    units = ("B", "K", "M", "G", "T")
    value = float(size)
    unit = units[0]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            break
        value /= 1024
    return f"{int(value)}{unit}" if unit == "B" else f"{value:.1f}{unit}"


def fmt_mtime(path: Path) -> str:
    """
    Input:
      - Parameters:
          * path (Path): Filesystem path whose modification time to format.
      - External Sources:
          * Filesystem metadata syscall path.lstat() (read-only).
          * Local timezone conversion via time.localtime() and time.strftime().

    Objective:
      Format a directory entry's lstat modification timestamp into the fixed
      11-column 'MM-DD HH:MM' format used in pane listings, returning a fixed
      placeholder ('----------') if lstat fails due to permissions or race.

    Output:
      - Return (str): 11-character timestamp 'MM-DD HH:MM' or '----------'.
      - Side Effects: Read-only lstat() syscall on path.

    Example Output:
      '12-18 18:59'
      '----------'
    """
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(path.lstat().st_mtime))
    except OSError:
        return "----------"


@dataclass
class Entry:
    """Single filesystem item displayed as one row inside a Pane.

    Stores display name, resolved Path, directory/symlink flags, and
    pre-formatted size and modification timestamp strings produced during
    Pane.refresh().
    """
    name: str
    path: Path
    is_dir: bool = False
    is_link: bool = False
    size: str = ""
    mtime: str = ""


@dataclass
class Pane:
    """State container for one side (left or right) of the dual-pane file manager.

    Tracks the active directory path, sorted Entry list, cursor index, vertical
    scroll offset, and any filesystem error captured by the last refresh().
    """
    path: Path
    entries: list[Entry] = field(default_factory=list)
    index: int = 0
    scroll: int = 0
    error: str = ""

    def refresh(self) -> None:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance whose directory listing is refreshed.
          - External Sources:
              * Filesystem syscalls via Path.expanduser(), Path.resolve(strict=True),
                Path.is_dir(), os.scandir(), DirEntry.is_symlink(),
                DirEntry.is_dir(follow_symlinks=True), fmt_size(), fmt_mtime().

        Objective:
          Resolve self.path strictly, scan its contents, prepend a '..' parent
          navigation entry when not at filesystem root, sort directories before
          files case-insensitively, clamp cursor and scroll bounds, and clear
          self.error. If an entry stat fails, emit a degraded '?' entry; if
          directory access fails with OSError/PermissionError, reset entries
          and surface the error string in self.error.

        Output:
          - Return (None): Updates self in place.
          - Side Effects: Mutates self.path, self.entries, self.index,
            self.scroll, and self.error; performs read-only directory scans.

        Example Output:
          None  # self.entries populated, self.error == '' on success
        """
        try:
            self.path = self.path.expanduser().resolve(strict=True)
            if not self.path.is_dir():
                raise NotADirectoryError(str(self.path))
            items = []
            parent = self.path.parent
            if parent != self.path:
                items.append(Entry("..", parent, is_dir=True, size="<UP>", mtime=""))
            with os.scandir(self.path) as scan:
                raw = list(scan)
            raw.sort(key=lambda ent: (not ent.is_dir(follow_symlinks=True), ent.name.casefold()))
            for ent in raw:
                p = self.path / ent.name
                try:
                    is_link = ent.is_symlink()
                    is_dir = ent.is_dir(follow_symlinks=True)
                    items.append(Entry(ent.name, p, is_dir, is_link,
                                       fmt_size(p, is_dir, is_link), fmt_mtime(p)))
                except OSError:
                    items.append(Entry(ent.name, p, False, False, "?", "----------"))
            self.entries = items
            self.index = min(self.index, max(0, len(items) - 1))
            self.scroll = min(self.scroll, max(0, self.index))
            self.error = ""
        except (OSError, PermissionError) as exc:
            self.entries = []
            self.index = self.scroll = 0
            self.error = str(exc)

    def selected(self) -> Optional[Entry]:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance to query.
          - External Sources: None.

        Objective:
          Return the currently highlighted Entry when self.index is within the
          bounds of self.entries, or None when the pane is empty or errored.

        Output:
          - Return (Optional[Entry]): Active Entry or None.
          - Side Effects: None (pure read).

        Example Output:
          Entry(name='README.md', path=Path('/repo/README.md'), is_dir=False, ...)
          None
        """
        if 0 <= self.index < len(self.entries):
            return self.entries[self.index]
        return None

    def move(self, delta: int, visible_rows: int) -> None:
        """
        Input:
          - Parameters:
              * self (Pane): Pane instance whose cursor is moving.
              * delta (int): Relative signed row offset (negative up, positive down).
              * visible_rows (int): Number of entry rows currently visible in viewport.
          - External Sources: None.

        Objective:
          Advance self.index by delta clamped to [0, len(self.entries) - 1]
          and adjust self.scroll minimally so the selected row stays visible
          inside the [self.scroll, self.scroll + visible_rows) window. No-ops
          safely when self.entries is empty.

        Output:
          - Return (None): Updates cursor and viewport offset in place.
          - Side Effects: Mutates self.index and self.scroll.

        Example Output:
          None  # self.index advances from 0 to 1, self.scroll stays 0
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
              * last (bool): True to jump to the last entry (End), False to
                jump to the first entry (Home).
              * visible_rows (int): Number of entry rows visible in viewport.
          - External Sources: None.

        Objective:
          Jump the cursor directly to the start or end of self.entries and
          align self.scroll so the target edge is visible. No-ops safely when
          self.entries is empty.

        Output:
          - Return (None): Updates cursor and viewport offset in place.
          - Side Effects: Mutates self.index and self.scroll.

        Example Output:
          None  # last=True sets self.index = len(self.entries) - 1
        """
        if not self.entries:
            return
        self.index = len(self.entries) - 1 if last else 0
        self.scroll = max(0, self.index - visible_rows + 1) if last else 0


class NcrushMC:
    """Interactive dual-pane terminal file manager controller and renderer.

    Owns two Pane instances, theme selection, raw-mode terminal lifecycle,
    frame rendering, surgical breathing-marker polling, keyboard dispatch,
    the bounded 4 MiB text viewer, and explicit user-triggered file actions
    (copy, move, mkdir, delete, and external editor handoff).
    """

    def __init__(self, left: Path, right: Path, theme: Optional[str] = None):
        """
        Input:
          - Parameters:
              * self (NcrushMC): New controller instance being initialized.
              * left (Path): Starting directory for the left pane.
              * right (Path): Starting directory for the right pane.
              * theme (Optional[str]): Optional forced theme ('dark'/'light');
                None triggers auto-detection via set_theme().
          - External Sources:
              * set_theme() (environment variables and optional OSC 11 TTY probe).
              * Pane.refresh() (filesystem scans of left and right paths).
              * sys.stdin.fileno() and shutil.get_terminal_size((100, 30)).

        Objective:
          Initialize the active color theme, populate both directory panes,
          and seed UI state (active pane 0, status message 'Ready', running
          flag, stdin descriptor, terminal dimensions, frame cache, and viewer).

        Output:
          - Return (None): Standard Python constructor.
          - Side Effects: Sets global palette P via set_theme(), scans left and
            right directories on disk, and populates instance attributes.

        Example Output:
          None  # self.theme == 'dark', self.active == 0, self.message == 'Ready'
        """
        self.theme = set_theme(theme)
        self.panes = [Pane(left), Pane(right)]
        for pane in self.panes:
            pane.refresh()
        self.active = 0
        self.message = "Ready"
        self.running = True
        self.stdin_fd = sys.stdin.fileno()
        self.original_termios = None
        self.term_size = shutil.get_terminal_size((100, 30))
        self.last_lines: list[str] = []
        self.viewer: Optional[dict] = None

    @property
    def pane(self) -> Pane:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources: None.

        Objective:
          Provide convenient read access to the currently focused Pane
          (index 0 for LEFT, index 1 for RIGHT).

        Output:
          - Return (Pane): Active Pane instance self.panes[self.active].
          - Side Effects: None (pure property).

        Example Output:
          Pane(path=Path('/home/user'), entries=[...], index=0, scroll=0, error='')
        """
        return self.panes[self.active]

    @property
    def other(self) -> Pane:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources: None.

        Objective:
          Provide convenient read access to the inactive (opposite) Pane used
          as the default destination for copy and move operations.

        Output:
          - Return (Pane): Inactive Pane instance self.panes[1 - self.active].
          - Side Effects: None (pure property).

        Example Output:
          Pane(path=Path('/tmp'), entries=[...], index=0, scroll=0, error='')
        """
        return self.panes[1 - self.active]

    def _entry_kind(self, entry: Entry) -> tuple[str, str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * entry (Entry): Directory entry to classify.
          - External Sources:
              * Module palette P ('MAGENTA', 'BLUE', 'GREEN', 'WHITE').
              * Filesystem stat() syscall on entry.path for non-dir, non-link
                entries to test executable permission bits (0o111).

        Objective:
          Determine the single-character type glyph and palette foreground
          color for an entry row: '@' magenta for symlinks, '/' blue for
          directories, '*' green for executable files, and '-' white otherwise.
          OSError on stat() fails open to a regular '-' file classification.

        Output:
          - Return (tuple[str, str]): (kind_glyph, ansi_color_code).
          - Side Effects: Read-only stat() call for regular file entries.

        Example Output:
          ('/', '\033[38;5;111m')
          ('*', '\033[38;5;150m')
          ('-', '\033[39m')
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
        return "-", P["WHITE"]

    def _pane_line(self, left: str, right: str) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * left (str): ANSI-styled interior content for the left pane row.
              * right (str): ANSI-styled interior content for the right pane row.
          - External Sources:
              * Terminal width via self._pane_widths().
              * Module palette P ('CYAN', 'DARK_GRAY'), RESET, and box_char().

        Objective:
          Fit independently rendered left and right pane interiors to their
          exact column widths via fit_ansi() and wrap them with left, middle,
          and right vertical box borders highlighting the active pane in cyan.

        Output:
          - Return (str): Full ANSI-styled dual-pane row string.
          - Side Effects: Queries terminal size via _pane_widths().

        Example Output:
          '  \033[38;5;117m│\033[0m...left...\033[38;5;238m│\033[0m...right...\033[38;5;238m│\033[0m'
        """
        lw, rw = self._pane_widths()
        left = fit_ansi(left, lw)
        right = fit_ansi(right, rw)
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        sep = P["DARK_GRAY"]
        return f"  {lc}{box_char('│')}{RESET}{left}{sep}{box_char('│')}{RESET}{right}{rc}{box_char('│')}{RESET}"

    def _pane_widths(self) -> tuple[int, int]:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Terminal dimensions via shutil.get_terminal_size((100, 30)).

        Objective:
          Split available terminal columns (minus 2-space left/right margin
          and 3 vertical border glyphs, clamped to a minimum total of 30) into
          left and right interior pane widths.

        Output:
          - Return (tuple[int, int]): (left_width, right_width) in terminal cells.
          - Side Effects: None (read-only terminal size probe).

        Example Output:
          (46, 47)   # on a 100-column terminal
        """
        cols = shutil.get_terminal_size((100, 30)).columns
        total = max(30, cols - 2 * 2 - 3)  # indent + outer borders + middle divider
        left = total // 2
        return left, total - left

    def _border_top(self) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * self._pane_widths(), palette P ('CYAN', 'DARK_GRAY'), RESET,
                box_char(), and box_run().

        Objective:
          Build the top rounded box border joining left and right panes with
          a top tee ('┬'), tinting the active pane's half-frame cyan and the
          inactive half dark gray.

        Output:
          - Return (str): Full ANSI-styled top border line.
          - Side Effects: Queries terminal size via _pane_widths().

        Example Output:
          '  \033[38;5;117m╭──────\033[0m\033[38;5;238m┬\033[0m\033[38;5;238m──────╮\033[0m'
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
              * self (NcrushMC): Controller instance.
          - External Sources:
              * self._pane_widths(), palette P ('CYAN', 'DARK_GRAY'), RESET,
                box_char(), and box_run().

        Objective:
          Build the horizontal divider line separating pane headers from entry
          rows using left tee ('├'), center cross ('┼'), and right tee ('┤').

        Output:
          - Return (str): Full ANSI-styled middle divider line.
          - Side Effects: Queries terminal size via _pane_widths().

        Example Output:
          '  \033[38;5;117m├──────\033[0m\033[38;5;238m┼\033[0m\033[38;5;238m──────┤\033[0m'
        """
        lw, rw = self._pane_widths()
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        mid = P["DARK_GRAY"]
        return (f"  {lc}{box_char('├')}{box_run('─', lw)}{RESET}"
                f"{mid}{box_char('┼')}{RESET}{rc}{box_run('─', rw)}{box_char('┤')}{RESET}")

    def _border_bottom(self, animated: bool = True) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * animated (bool): Passed through to ncrush_sig(animated) to
                select live pulsing vs. static outline hexagon (default True).
          - External Sources:
              * self._pane_widths(), palette P ('CYAN', 'DARK_GRAY'), RESET,
                box_char(), box_run(), and ncrush_sig().

        Objective:
          Build the bottom rounded border joining both panes with a bottom tee
          ('┴') and embedding the signature ncrush hexagon marker one cell
          before the bottom-right corner ('╯').

        Output:
          - Return (str): Full ANSI-styled bottom border line with marker.
          - Side Effects: Queries terminal size and monotonic clock (when animated).

        Example Output:
          '  \033[38;5;117m╰──────\033[0m\033[38;5;238m┴\033[0m\033[38;5;238m────\033[0m\033[38;5;238m⬡\033[0m\033[38;5;238m─╯\033[0m'
        """
        lw, rw = self._pane_widths()
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        mid = P["DARK_GRAY"]
        right_fill = max(0, rw - 2)
        return (f"  {lc}{box_char('╰')}{box_run('─', lw)}{RESET}"
                f"{mid}{box_char('┴')}{RESET}{rc}{box_run('─', right_fill)}{RESET}"
                f"{ncrush_sig(animated)}{rc}{box_char('─')}{box_char('╯')}{RESET}")

    def _title_line(self) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Module constants VERSION, RESET, ANSI_RE, palette P.
              * Terminal width via shutil.get_terminal_size((100, 30)).
              * Path.home() indirectly via self._short_path().

        Objective:
          Format the top application banner displaying 'ncrush mc', version,
          active pane indicator ('LEFT ACTIVE' / 'RIGHT ACTIVE'), and both
          shortened pane paths. If the ANSI-styled line exceeds terminal
          columns - 2, fall back to a plain truncated visible_text() line.

        Output:
          - Return (str): Rendered banner line fitting within terminal width.
          - Side Effects: Read-only terminal size and home-path lookups.

        Example Output:
          '  ncrush mc v0.2.0  │  LEFT ACTIVE  │  ~/src  ↔  ~/docs'
        """
        left, right = self.panes
        active_name = "LEFT" if self.active == 0 else "RIGHT"
        left_label = color_text("ncrush mc", P["CYAN"], bold=True)
        ver = color_text(f"v{VERSION}", P["GRAY"])
        focus = color_text(f"{active_name} ACTIVE", P["YELLOW"], bold=True)
        paths = f"{self._short_path(left.path)}  ↔  {self._short_path(right.path)}"
        raw = f"  {left_label} {ver}  {P['DARK_GRAY']}│{RESET}  {focus}  {P['DARK_GRAY']}│{RESET}  {P['GRAY']}{paths}{RESET}"
        cols = shutil.get_terminal_size((100, 30)).columns
        return raw if vis_len(raw) <= cols - 2 else visible_text(ANSI_RE.sub("", raw), cols - 2)

    @staticmethod
    def _short_path(path: Path) -> str:
        """
        Input:
          - Parameters:
              * path (Path): Directory path to shorten for display.
          - External Sources:
              * User home directory via Path.home() (reads $HOME / passwd).

        Objective:
          Abbreviate paths under the user's home directory with a leading '~'
          and sanitize control characters via safe_display(). Falls back to
          safe_display(path) on ValueError or OSError (e.g. unset home).

        Output:
          - Return (str): Sanitized display path string.
          - Side Effects: None (read-only home lookup).

        Example Output:
          '~projects/ncrush'
          '/etc/systemd'
        """
        try:
            return safe_display("~" + str(path.relative_to(Path.home())) if path == Path.home() or Path.home() in path.parents else str(path))
        except (ValueError, OSError):
            return safe_display(path)

    def _pane_title(self, pane: Pane, idx: int, width: int) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * pane (Pane): Pane whose title row is rendered.
              * idx (int): Pane slot index (0 for LEFT, 1 for RIGHT).
              * width (int): Available interior column width for this pane.
          - External Sources:
              * Module constants BOLD, DIM, RESET, palette P.
              * Path.home() indirectly via self._short_path().

        Objective:
          Compose the pane title header showing side indicator ('◀ LEFT' or
          'RIGHT ▶'), focus tag ('ACTIVE' or 'inactive'), and truncated
          sanitized directory path, rendered bold cyan/white when active or
          dim gray when inactive.

        Output:
          - Return (str): ANSI-styled pane header string.
          - Side Effects: None (read-only home lookup).

        Example Output:
          '\033[1m\033[38;5;117m ◀ LEFT   ACTIVE \033[0m\033[39m/repo\033[0m'
        """
        active = idx == self.active
        label = "◀ LEFT" if idx == 0 else "RIGHT ▶"
        tag = " ACTIVE " if active else " inactive "
        label_text = f" {label}  {tag}"
        path_text = safe_display(self._short_path(pane.path))
        room = max(1, width - vis_len(label_text) - 2)
        path_text = visible_text(path_text, room).rstrip()
        plain = label_text + path_text
        if active:
            return f"{BOLD}{P['CYAN']}{label_text}{RESET}{P['WHITE']}{path_text}{RESET}"
        return f"{DIM}{P['GRAY']}{plain}{RESET}"

    def _column_header(self, width: int, active: bool) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * width (int): Interior pane column width.
              * active (bool): True if this pane currently holds focus.
          - External Sources:
              * Module palette P ('GRAY', 'DARK_GRAY').

        Objective:
          Format the aligned 'NAME / SIZE / MODIFIED' column header row to
          match the exact column math of _entry_row(), styled bold gray on the
          active pane and dim dark gray on the inactive pane.

        Output:
          - Return (str): ANSI-styled column header spanning width cells.
          - Side Effects: None (pure function).

        Example Output:
          '\033[1m\033[38;5;245m    NAME                         SIZE    MODIFIED \033[0m'
        """
        name_width = max(5, width - 2 - 1 - 1 - 1 - 8 - 1 - 11 - 1)
        plain = "  " + "  " + "NAME".ljust(name_width) + " " + "SIZE".rjust(8) + " " + "MODIFIED".rjust(11) + " "
        plain = visible_text(plain, width)
        return color_text(plain, P["GRAY"] if active else P["DARK_GRAY"], bold=active, dim=not active)

    def _entry_row(self, pane: Pane, idx: int, pane_index: int, width: int) -> str:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * pane (Pane): Pane supplying entries and cursor/scroll state.
              * idx (int): Zero-based viewport row offset below pane.scroll.
              * pane_index (int): Pane slot index (0 for LEFT, 1 for RIGHT).
              * width (int): Available interior column width for this pane.
          - External Sources:
              * Module constants BOLD, DIM, RESET, palette P.
              * Indirectly calls _entry_kind(), fmt_size(), fmt_mtime() when
                entry metadata needs lookup.

        Objective:
          Render one entry row (or blank padding if beyond len(pane.entries))
          with selection marker ('❯ ' active selected, '› ' inactive selected,
          or '  '), type glyph, cell-truncated sanitized name, right-aligned
          size, and modification time. Preserves ncrush selection background
          across SGR foreground transitions on the active selected row.

        Output:
          - Return (str): ANSI-styled row string matching pane interior width.
          - Side Effects: Possible read-only stat()/lstat() calls via helpers.

        Example Output:
          '  / docs                         <DIR> 12-18 18:59 '
        """
        # Step 1: Resolve viewport entry and return blank row if out of bounds.
        entry_idx = pane.scroll + idx
        entry = pane.entries[entry_idx] if entry_idx < len(pane.entries) else None
        active = pane_index == self.active
        if entry is None:
            return " " * width
        # Step 2: Compute type glyph, sanitized name width, and fixed metadata columns.
        selected = entry_idx == pane.index
        kind, kind_color = self._entry_kind(entry)
        size = entry.size or fmt_size(entry.path, entry.is_dir, entry.is_link)
        modified = entry.mtime or fmt_mtime(entry.path)
        name_width = max(5, width - 2 - 1 - 1 - 1 - 8 - 1 - 11 - 1)
        prefix = "❯ " if selected and active else ("› " if selected else "  ")
        name = visible_text(safe_display(entry.name), name_width).rstrip()
        name_pad = " " * max(0, name_width - vis_len(name))
        size_field = size.rjust(8)
        date_field = modified.rjust(11)
        plain = f"{prefix}{kind} {name}{name_pad} {size_field} {date_field} "
        plain = visible_text(plain, width)

        # Step 3: Apply inactive dim styling, active selection bar, or active normal styling.
        if not active:
            return f"{DIM}{P['GRAY']}{plain}{RESET}"
        if selected:
            # SGR foreground updates preserve the ncrush selection background.
            name_fg = P["BLUE"] if entry.is_dir else kind_color
            if entry.is_link:
                name_fg = P["MAGENTA"]
            return (f"{P['BG_SEL']}{P['CYAN']}{BOLD}{prefix}{RESET}{P['BG_SEL']}"
                    f"{P['GRAY']}{kind} {RESET}{P['BG_SEL']}{name_fg}{name}{name_pad}"
                    f"{P['GRAY']} {size_field} {date_field} {RESET}")
        name_fg = P["BLUE"] if entry.is_dir else kind_color
        if entry.is_link:
            name_fg = P["MAGENTA"]
        prefix_fg = P["DARK_GRAY"]
        return (f"{prefix_fg}{prefix}{RESET}{name_fg}{kind} {name}{name_pad}"
                f"{P['GRAY']} {size_field} {date_field} {RESET}")

    def render(self) -> list[str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance holding pane and status state.
          - External Sources:
              * Terminal dimensions via shutil.get_terminal_size((100, 30)).
              * Module palette P ('GRAY', 'YELLOW') and helper renderers.

        Objective:
          Assemble the complete screen frame as a list of exactly rows lines:
          banner, keybinding hint strip, dual-pane rounded box with headers
          and visible entry rows, animated bottom border with signature marker,
          selected-entry detail strip, and status/error line. Caches the result
          in self.last_lines for marker_position() lookups.

        Output:
          - Return (list[str]): Exactly rows lines ready for draw().
          - Side Effects: Updates self.term_size and self.last_lines; reads
            terminal dimensions and monotonic clock (via _border_bottom).

        Example Output:
          ['  ncrush mc v0.2.0  │  LEFT ACTIVE  │  /repo  ↔  /repo', ..., '  Ready']
        """
        # Step 1: Query terminal dimensions and compute pane widths and visible row count.
        size = shutil.get_terminal_size((100, 30))
        cols, rows = size.columns, size.lines
        self.term_size = size
        lw, rw = self._pane_widths()
        visible_rows = max(3, rows - 9)

        # Step 2: Build top banner, shortcut bar, dual-pane box headers, and visible entry rows.
        lines = [self._title_line()]
        hints = "  [Tab] Switch pane   [↑↓] Move   [Enter] Open   [F3] View   [F4] Edit   [F5] Copy   [F6] Move/Rename   [F7] Mkdir   [F8] Delete   [F10] Quit"
        lines.append(color_text(visible_text(hints, max(10, cols - 2)), P["GRAY"]))
        lines.append(self._border_top())
        lines.append(self._pane_line(self._pane_title(self.panes[0], 0, lw),
                                     self._pane_title(self.panes[1], 1, rw)))
        lines.append(self._pane_line(self._column_header(lw, self.active == 0),
                                     self._column_header(rw, self.active == 1)))
        lines.append(self._border_mid())
        for row in range(visible_rows):
            left_row = self._entry_row(self.panes[0], row, 0, lw)
            right_row = self._entry_row(self.panes[1], row, 1, rw)
            lines.append(self._pane_line(left_row, right_row))
        lines.append(self._border_bottom(animated=True))

        # Step 3: Append selected-entry detail strip, status/error footer, and clamp to terminal height.
        selected = self.pane.selected()
        if selected:
            kind = "directory" if selected.is_dir else "file"
            if selected.is_link:
                kind = "symlink"
            detail = safe_display(f"{selected.name}  ·  {kind}  ·  {selected.size or '<UP>'}  ·  {selected.path}")
        else:
            detail = safe_display(self.pane.path)
        lines.append(color_text(visible_text("  " + detail, max(1, cols - 2)), P["GRAY"]))
        status = self.message
        for pane_index, pane in enumerate(self.panes):
            if pane.error:
                status = safe_display(f"{'LEFT' if pane_index == 0 else 'RIGHT'}: {pane.error}")
                break
        lines.append(color_text(visible_text("  " + safe_display(status), max(1, cols - 2)), P["YELLOW"]))
        lines = lines[:rows]
        while len(lines) < rows:
            lines.append("")
        self.last_lines = lines
        return lines

    def draw(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance to paint.
          - External Sources:
              * Standard output stream sys.stdout and self.render() sources.

        Objective:
          Render the current dual-pane frame and paint it flicker-free from
          cursor home (CSI H), clearing to end-of-line (CSI K) on every row
          and clearing below the frame (CSI J).

        Output:
          - Return (None): Flushes rendered screen directly to stdout.
          - Side Effects: Writes ANSI frame output to sys.stdout and updates
            self.term_size and self.last_lines via self.render().

        Example Output:
          None  # writes '\033[H<frame>\033[J' to sys.stdout
        """
        lines = self.render()
        body = "\033[K\r\n".join(lines) + "\033[K"
        sys.stdout.write("\033[H" + body + "\033[J")
        sys.stdout.flush()

    def marker_position(self) -> Optional[tuple[int, int]]:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance holding self.last_lines.
          - External Sources:
              * Module regex constant ANSI_RE and char_width().

        Objective:
          Locate the 1-based terminal (row, col) coordinates of the breathing
          ncrush hexagon glyph ('⬡' or '⬢') in self.last_lines by scanning
          upward from the bottom so _read_key_with_pulse() can repaint only
          that single cell while idle.

        Output:
          - Return (Optional[tuple[int, int]]): 1-based (row, col) position
            of the signature glyph, or None if not present in self.last_lines.
          - Side Effects: None (pure inspection of self.last_lines).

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

    def read_key(self) -> Optional[str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance with raw-mode self.stdin_fd.
          - External Sources:
              * POSIX select.select() and non-buffered os.read() on self.stdin_fd.
              * Monotonic clock time.monotonic().

        Objective:
          Poll self.stdin_fd for up to 60 ms and decode a single keypress or
          ANSI CSI/SS3 escape sequence into a canonical key token without
          blocking the breathing marker animation.
          Processing rules:
            1. Return None if no byte arrives before the 60 ms deadline or on EOF.
            2. If ESC (0x1b) arrives, wait up to 35 ms for CSI ('[') or SS3 ('O')
               continuation bytes, collect up to 8 bytes until an alpha or '~'
               terminator, and translate arrows, Home/End, PgUp/PgDn, and F1..F12.
            3. Map CR/LF -> 'ENTER', Tab -> 'TAB', DEL/BS -> 'BACKSPACE',
               Ctrl+C -> 'CTRL_C', Ctrl+L -> 'CTRL_L', and return literal chars.

        Output:
          - Return (Optional[str]): Canonical key token (e.g. 'UP', 'F5', 'q')
            or None on poll timeout / EOF.
          - Side Effects: Consumes 1 to 10 bytes from self.stdin_fd when ready.

        Example Output:
          'DOWN'
          'F5'
          None
        """
        # Step 1: Wait up to 60 ms for initial keypress byte on stdin_fd.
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
            # Step 2: Decode multi-byte ESC / CSI / SS3 sequences for arrows and function keys.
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
                        "H": "HOME", "F": "END", "5~": "PGUP", "6~": "PGDN",
                        "11~": "F1", "12~": "F2", "13~": "F3", "14~": "F4",
                        "15~": "F5", "17~": "F6", "18~": "F7", "19~": "F8",
                        "20~": "F9", "21~": "F10", "23~": "F11", "24~": "F12",
                    }
                    if prefix == "O":
                        mapping.update({"P": "F1", "Q": "F2", "R": "F3", "S": "F4"})
                    return mapping.get(code, "ESC")
                return "ESC"
            # Step 3: Map single-byte control keys and pass printable characters through.
            if ch in ("\r", "\n"):
                return "ENTER"
            if ch == "\t":
                return "TAB"
            if ch in ("\x7f", "\x08"):
                return "BACKSPACE"
            if ch == "\x03":
                return "CTRL_C"
            if ch == "\x0c":
                return "CTRL_L"
            return ch

    def _prompt(self, label: str, default: str = "") -> Optional[str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance managing terminal mode.
              * label (str): Prompt prefix rendered on the bottom terminal row.
              * default (str): Optional pre-filled default editable text
                (default '').
          - External Sources:
              * Terminal size via shutil.get_terminal_size((100, 30)).
              * Standard streams sys.stdout and input() (sys.stdin).
              * POSIX termios.tcsetattr() and tty.setraw() on self.stdin_fd.
              * Optional stdlib readline module for pre-filling default text.

        Objective:
          Temporarily leave raw mode and restore original canonical termios
          settings so the user gets native line editing on the bottom status
          row, then unconditionally clear any readline startup hook, re-enter
          raw mode, and re-hide the cursor before returning the trimmed input
          (falling back to default if submitted empty, or None if blank/cancelled).

        Output:
          - Return (Optional[str]): Trimmed non-empty user/default string, or
            None if empty, EOF, or Ctrl+C cancelled.
          - Side Effects: Writes prompt to sys.stdout, toggles termios canonical
            vs. raw mode, hides cursor, and reads one line from stdin.

        Example Output:
          '/tmp/backup.txt'
          None
        """
        rows = shutil.get_terminal_size((100, 30)).lines
        sys.stdout.write(f"\033[{rows};1H\033[2K{color_text(label, P['CYAN'], bold=True)}")
        sys.stdout.flush()
        if self.original_termios is not None:
            termios.tcsetattr(self.stdin_fd, termios.TCSADRAIN, self.original_termios)
        readline_mod = None
        try:
            try:
                import readline as readline_mod  # stdlib on normal Linux/macOS terminals
                if default:
                    readline_mod.set_startup_hook(lambda: readline_mod.insert_text(default))
            except ImportError:
                readline_mod = None
            value = input()
        except (EOFError, KeyboardInterrupt):
            value = ""
        finally:
            if readline_mod is not None:
                try:
                    readline_mod.set_startup_hook(None)
                except Exception:
                    # Fail-open: clearing readline's startup hook is best-effort cleanup
                    # so raw mode and cursor hiding are always restored below.
                    pass
            tty.setraw(self.stdin_fd)
            sys.stdout.write("\033[?25l")
            sys.stdout.flush()
        value = value.strip()
        if not value:
            value = default.strip()
        return value or None

    def _confirm(self, prompt: str) -> bool:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * prompt (str): Confirmation question shown before ' [y/N]: '.
          - External Sources:
              * Interactive stdin/stdout via self._prompt().

        Objective:
          Prompt the user for an explicit yes/no decision defaulting safely
          to No (fail-closed) unless the user types 'y' or 'yes'.

        Output:
          - Return (bool): True only for 'y' or 'yes' (case-insensitive);
            False otherwise.
          - Side Effects: Delegates to self._prompt() (terminal I/O and mode toggle).

        Example Output:
          True    # user entered 'y' or 'yes'
          False   # user pressed Enter, 'n', or Ctrl+C
        """
        answer = self._prompt(prompt + " [y/N]: ")
        return bool(answer and answer.lower() in ("y", "yes"))

    @staticmethod
    def _remove_path(path: Path) -> None:
        """
        Input:
          - Parameters:
              * path (Path): Target file, symlink, or directory tree to remove.
          - External Sources:
              * Filesystem metadata and deletion syscalls: Path.is_symlink(),
                Path.is_dir(), Path.unlink(), and shutil.rmtree().

        Objective:
          Delete a single file or symlink via unlink() (never following symlinked
          directories) or recursively delete a real directory tree via rmtree().

        Output:
          - Return (None): Completes silently on success; propagates OSError
            on failure for caller error reporting.
          - Side Effects: Permanently removes path from the filesystem.

        Example Output:
          None  # file unlinked or directory tree removed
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
              * src (Path): Source file, symlink, or directory to copy.
              * dst (Path): Non-existing destination path to create.
          - External Sources:
              * Filesystem syscalls: Path.is_symlink(), Path.is_dir(),
                os.readlink(), os.symlink(), shutil.copytree(), shutil.copy2().

        Objective:
          Copy src to dst while preserving symlinks (recreating the link target
          rather than dereferencing), copying directories recursively with
          symlinks=True, and copying regular files with metadata via copy2().

        Output:
          - Return (None): Completes silently on success; propagates OSError
            or shutil.Error on failure.
          - Side Effects: Creates new symlink, file, or directory tree at dst.

        Example Output:
          None  # src replicated at dst
        """
        if src.is_symlink():
            target = os.readlink(src)
            os.symlink(target, dst, target_is_directory=src.is_dir())
        elif src.is_dir():
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)

    def copy_selected(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Interactive user prompt/confirmation via _prompt() / _confirm().
              * Filesystem read/write via _remove_path(), _copy_path(), and
                self.other.refresh().

        Objective:
          Copy the active pane's selected entry (rejecting '..' or empty
          selection) to a user-editable destination defaulting to the opposite
          pane. Guards against identical source/destination, requires explicit
          overwrite confirmation when dst exists, refreshes the opposite pane,
          and records outcome or OSError/shutil.Error in self.message.

        Output:
          - Return (None): Updates self.message and opposite pane listing.
          - Side Effects: Prompts on terminal; may delete an existing dst after
            confirmation and write copied files/directories to disk.

        Example Output:
          None  # self.message == 'Copied notes.md → /dst/notes.md'
        """
        entry = self.pane.selected()
        if not entry or entry.name == "..":
            self.message = "Select a file or directory to copy"
            return
        suggested = str(self.other.path / entry.name)
        raw = self._prompt("Copy to: ", suggested)
        if not raw:
            self.message = "Copy cancelled"
            return
        dst = Path(raw).expanduser()
        if not dst.is_absolute():
            dst = self.other.path / dst
        dst = dst.absolute()
        try:
            if dst == entry.path.absolute():
                raise OSError("Source and destination are identical")
            if dst.exists() or dst.is_symlink():
                if not self._confirm(f"Overwrite {dst.name}?"):
                    self.message = "Copy cancelled"
                    return
                self._remove_path(dst)
            self._copy_path(entry.path, dst)
            self.other.refresh()
            self.message = f"Copied {entry.name} → {dst}"
        except (OSError, shutil.Error) as exc:
            self.message = f"Copy failed: {exc}"

    def move_selected(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Interactive user prompt/confirmation via _prompt() / _confirm().
              * Filesystem mutations via _remove_path(), shutil.move(), and
                refresh() on both panes.

        Objective:
          Move or rename the active pane's selected entry (excluding '..') to a
          user-editable destination defaulting to the opposite pane. Rejects
          identical source/destination, confirms before overwriting an existing
          target, refreshes both panes, and reports success or failure in
          self.message.

        Output:
          - Return (None): Updates self.message and refreshes both panes.
          - Side Effects: Prompts on terminal; moves/renames path on disk and
            may remove an existing target after explicit user confirmation.

        Example Output:
          None  # self.message == 'Moved notes.md → /dst/notes.md'
        """
        entry = self.pane.selected()
        if not entry or entry.name == "..":
            self.message = "Select a file or directory to move"
            return
        suggested = str(self.other.path / entry.name)
        raw = self._prompt("Move to: ", suggested)
        if not raw:
            self.message = "Move cancelled"
            return
        dst = Path(raw).expanduser()
        if not dst.is_absolute():
            dst = self.other.path / dst
        dst = dst.absolute()
        try:
            if dst == entry.path.absolute():
                raise OSError("Source and destination are identical")
            if dst.exists() or dst.is_symlink():
                if not self._confirm(f"Overwrite {dst.name}?"):
                    self.message = "Move cancelled"
                    return
                self._remove_path(dst)
            shutil.move(str(entry.path), str(dst))
            self.pane.refresh()
            self.other.refresh()
            self.message = f"Moved {entry.name} → {dst}"
        except (OSError, shutil.Error) as exc:
            self.message = f"Move failed: {exc}"

    def make_directory(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Interactive user prompt via self._prompt().
              * Filesystem creation via Path.mkdir(parents=False, exist_ok=False)
                and self.pane.refresh().

        Objective:
          Prompt for a new directory name relative to the active pane (or an
          expanded user path), create a single directory without overwriting
          existing paths, refresh the active pane, and report status in
          self.message.

        Output:
          - Return (None): Updates self.message and active pane listing.
          - Side Effects: Prompts on terminal and creates a new directory on disk.

        Example Output:
          None  # self.message == 'Created build'
        """
        raw = self._prompt("Create directory: ")
        if not raw:
            self.message = "Mkdir cancelled"
            return
        try:
            target = (self.pane.path / raw).expanduser()
            target.mkdir(parents=False, exist_ok=False)
            self.pane.refresh()
            self.message = f"Created {target.name}"
        except OSError as exc:
            self.message = f"Mkdir failed: {exc}"

    def delete_selected(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Interactive confirmation via self._confirm().
              * Filesystem deletion via self._remove_path() and self.pane.refresh().

        Objective:
          Delete the active pane's selected file, symlink, or directory tree
          (refusing '..' or empty selection) only after explicit y/N user
          confirmation, then refresh the active pane and update self.message.

        Output:
          - Return (None): Updates self.message and active pane listing.
          - Side Effects: Prompts on terminal; permanently removes selected path
            on disk when confirmed.

        Example Output:
          None  # self.message == 'Deleted temp.log'
        """
        entry = self.pane.selected()
        if not entry or entry.name == "..":
            self.message = "Select a file or directory to delete"
            return
        if not self._confirm(f"Delete {entry.name}? This cannot be undone"):
            self.message = "Delete cancelled"
            return
        try:
            self._remove_path(entry.path)
            self.pane.refresh()
            self.message = f"Deleted {entry.name}"
        except OSError as exc:
            self.message = f"Delete failed: {exc}"

    def open_selected(self, force_view: bool = False) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * force_view (bool): Reserved flag retained for API compatibility
                (default False; directories still navigate, files open in viewer).
          - External Sources:
              * Filesystem Path.resolve(strict=True), self.pane.refresh(), and
                self.view_file() for non-directory entries.

        Objective:
          Handle Enter on the selected entry: descend into directories (resetting
          cursor/scroll to 0 and updating self.message, or reporting OSError),
          or open regular files in the built-in bounded viewer via view_file().

        Output:
          - Return (None): Navigates active pane or runs the inline viewer.
          - Side Effects: Mutates self.pane state, refreshes directory listing,
            or invokes full-screen view_file() interaction.

        Example Output:
          None  # self.message == 'Directory: /mnt/shin6/git/ncrush/examples'
        """
        entry = self.pane.selected()
        if not entry:
            return
        if entry.is_dir:
            try:
                self.pane.path = entry.path.resolve(strict=True)
                self.pane.index = self.pane.scroll = 0
                self.pane.refresh()
                self.message = f"Directory: {self.pane.path}"
            except OSError as exc:
                self.message = f"Cannot open directory: {exc}"
            return
        self.view_file(entry.path)

    def view_file(self, path: Path) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * path (Path): Target file path to inspect in the inline viewer.
          - External Sources:
              * Filesystem path.stat() and binary read (capped at 4 MiB).
              * Optional interactive confirmation via self._confirm() when > 4 MiB.
              * Interactive viewer rendering and key reads via self._viewer_loop().

        Objective:
          Safely load up to 4 MiB of a file (asking confirmation first if larger),
          decode UTF-8 with replacement characters so binary files never crash,
          enter the scrollable inline viewer loop, and clear self.viewer on exit.
          Captures OSError/UnicodeError into self.message without exiting the app.

        Output:
          - Return (None): Returns to dual-pane mode once the viewer closes.
          - Side Effects: Read-only file open/read (<= 4 MiB), sets/clears
            self.viewer, writes viewer frames to stdout, and updates self.message
            on failure.

        Example Output:
          None  # returns cleanly after user presses 'q' or 'ESC'
        """
        try:
            if path.stat().st_size > 4 * 1024 * 1024:
                if not self._confirm("File is over 4 MiB. View first 4 MiB anyway?"):
                    return
            with path.open("rb") as handle:
                data = handle.read(4 * 1024 * 1024)
            text = data.decode("utf-8", errors="replace")
            self.viewer = {"path": path, "lines": text.splitlines() or [""], "offset": 0,
                           "truncated": len(data) == 4 * 1024 * 1024}
            self._viewer_loop()
            self.viewer = None
        except (OSError, UnicodeError) as exc:
            self.message = f"View failed: {exc}"

    def _viewer_loop(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance with active self.viewer dict
                ('path', 'lines', 'offset', 'truncated').
          - External Sources:
              * Terminal size via shutil.get_terminal_size((100, 30)).
              * Standard output sys.stdout and keyboard polling via self.read_key().
              * Module palette P ('CYAN', 'GRAY').

        Objective:
          Run the modal full-screen file viewer loop: sanitize non-printable
          characters to '·', expand tabs to 4 spaces, truncate lines by display
          cells, show line range and truncation indicator in the footer, and
          process UP/DOWN/PGUP/PGDN/HOME/END scrolling until q/Q/ESC/F10/CTRL_C.

        Output:
          - Return (None): Exits when the user closes the viewer.
          - Side Effects: Writes viewer frames to sys.stdout, consumes keys from
            stdin, and mutates self.viewer['offset'].

        Example Output:
          None  # exits loop on 'q', 'ESC', 'F10', or 'CTRL_C'
        """
        assert self.viewer is not None
        while True:
            # Step 1: Compute viewport height and build viewer header and visible sanitized lines.
            size = shutil.get_terminal_size((100, 30))
            rows, cols = size.lines, size.columns
            view_rows = max(1, rows - 3)
            lines = [color_text(f"  ncrush view  │  {self.viewer['path']}", P["CYAN"], bold=True)]
            source = self.viewer["lines"]
            for line in source[self.viewer["offset"]:self.viewer["offset"] + view_rows]:
                safe = "".join(ch if ch == "\t" or ch.isprintable() else "·" for ch in line)
                lines.append("  " + visible_text(safe.expandtabs(4), max(1, cols - 3)).rstrip())
            while len(lines) < rows - 1:
                lines.append("")
            # Step 2: Paint viewer frame and status footer to stdout.
            tail = f"  {self.viewer['offset'] + 1}-{min(len(source), self.viewer['offset'] + view_rows)} / {len(source)}   ↑↓ PgUp/PgDn   q/ESC close"
            if self.viewer["truncated"]:
                tail += "   [first 4 MiB only]"
            lines.append(color_text(visible_text(tail, max(1, cols - 1)), P["GRAY"]))
            body = "\033[K\r\n".join(lines[:rows]) + "\033[K"
            sys.stdout.write("\033[H" + body + "\033[J")
            sys.stdout.flush()
            # Step 3: Poll next keypress and update scroll offset or exit viewer.
            key = self.read_key()
            if key in ("q", "Q", "ESC", "F10", "CTRL_C"):
                return
            if key == "UP":
                self.viewer["offset"] = max(0, self.viewer["offset"] - 1)
            elif key == "DOWN":
                self.viewer["offset"] = min(max(0, len(source) - view_rows), self.viewer["offset"] + 1)
            elif key == "PGUP":
                self.viewer["offset"] = max(0, self.viewer["offset"] - view_rows)
            elif key == "PGDN":
                self.viewer["offset"] = min(max(0, len(source) - view_rows), self.viewer["offset"] + view_rows)
            elif key == "HOME":
                self.viewer["offset"] = 0
            elif key == "END":
                self.viewer["offset"] = max(0, len(source) - view_rows)

    def edit_selected(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Environment variables: VISUAL, EDITOR (default 'emacs -nw').
              * External editor subprocess via subprocess.run(..., shell=False).
              * Terminal mode transitions via _suspend_for_external() and
                _resume_after_external(), plus self.pane.refresh().

        Objective:
          Launch the user's configured terminal editor on the selected regular
          file after suspending the alternate screen and raw mode, then resume
          raw alt-screen mode, refresh the active pane to reflect edits, and
          report status or OSError in self.message.

        Output:
          - Return (None): Updates self.message and refreshes the active pane.
          - Side Effects: Leaves/re-enters alt-screen and raw mode, executes
            external editor subprocess, and scans the active directory.

        Example Output:
          None  # self.message == 'Returned from vim'
        """
        entry = self.pane.selected()
        if not entry or entry.is_dir:
            self.message = "Select a file to edit"
            return
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "emacs -nw"
        try:
            self._suspend_for_external()
            subprocess.run([*shlex.split(editor), str(entry.path)], check=False)
            self._resume_after_external()
            self.pane.refresh()
            self.message = f"Returned from {editor}"
        except OSError as exc:
            self._resume_after_external()
            self.message = f"Editor failed: {exc}"

    def _suspend_for_external(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance with saved original_termios.
          - External Sources:
              * Standard output sys.stdout and POSIX termios.tcsetattr() on
                self.stdin_fd.
              * Module constant RESET.

        Objective:
          Leave the alternate screen buffer, restore cursor visibility, reset
          SGR styling, and restore original canonical termios attributes so an
          external child process (such as an editor) inherits a clean terminal.

        Output:
          - Return (None): Prepares terminal for child process handoff.
          - Side Effects: Writes escape sequences to sys.stdout and restores
            termios flags on self.stdin_fd.

        Example Output:
          None  # terminal restored to normal buffer with visible cursor
        """
        sys.stdout.write(RESET + "\033[?25h\033[?1049l")
        sys.stdout.flush()
        if self.original_termios is not None:
            termios.tcsetattr(self.stdin_fd, termios.TCSADRAIN, self.original_termios)

    def _resume_after_external(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Standard output sys.stdout and POSIX tty.setraw() on
                self.stdin_fd.

        Objective:
          Re-enter the alternate screen buffer, hide the cursor, clear and home
          the screen, and re-enable raw stdin mode after an external editor
          exits so the dual-pane TUI can immediately repaint cleanly.

        Output:
          - Return (None): Restores interactive TUI terminal state.
          - Side Effects: Writes alt-screen/clear escapes to sys.stdout and
            places self.stdin_fd into raw mode.

        Example Output:
          None  # terminal returned to raw alt-screen mode
        """
        sys.stdout.write("\033[?1049h\033[?25l\033[2J\033[H")
        sys.stdout.flush()
        tty.setraw(self.stdin_fd)

    def show_help(self) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
          - External Sources:
              * Terminal size via shutil.get_terminal_size((100, 30)).
              * Module palette P ('DARK_GRAY'), RESET, box_char(), box_run().
              * Standard output sys.stdout and keypress wait via self.read_key().

        Objective:
          Display a centered, rounded-box modal keyboard reference listing all
          navigation, file-action, theme, and exit shortcuts, then wait for a
          single read_key() cycle before returning to the main render loop.

        Output:
          - Return (None): Returns after drawing the modal and reading one key.
          - Side Effects: Clears and writes the help overlay to sys.stdout and
            polls stdin via self.read_key().

        Example Output:
          None  # displays bordered keyboard reference modal until key press
        """
        # Step 1: Assemble static keyboard reference copy and compute centered modal geometry.
        help_lines = [
            " ncrush mc — keyboard reference ",
            "",
            " Tab          Switch active pane (both cursors are preserved)",
            " ↑ / ↓        Move selection", " PgUp / PgDn  Move one page",
            " Home / End   First / last entry", " Enter        Enter directory / view file",
            " Backspace    Go to parent directory", " F3           View selected file",
            " F4           Edit with $VISUAL, $EDITOR, or emacs -nw",
            " F5           Copy to the other pane (destination is editable)",
            " F6           Move / rename (destination is editable)",
            " F7           Create directory", " F8           Delete after confirmation",
            " Ctrl+L       Refresh both panes", " F10 / q       Quit",
            "",
            " Inactive pane: dimmed text and borders; active pane: cyan frame.",
            " Theme: automatic OSC 11, NCRUSH_THEME=light|dark, COLORFGBG fallback.",
            "",
            " Press any key to return. ",
        ]
        size = shutil.get_terminal_size((100, 30))
        rows, cols = size.lines, size.columns
        box_w = min(cols - 4, 82)
        box_h = min(rows - 4, len(help_lines) + 2)
        # Step 2: Render bordered overlay to stdout and pause for a keypress.
        top = "  " + P["DARK_GRAY"] + box_char("╭") + box_run("─", box_w - 2) + box_char("╮") + RESET
        bottom = "  " + P["DARK_GRAY"] + box_char("╰") + box_run("─", box_w - 2) + box_char("╯") + RESET
        lines = [top]
        for item in help_lines[:box_h - 2]:
            body = visible_text(item, max(1, box_w - 4))
            lines.append("  " + P["DARK_GRAY"] + box_char("│") + RESET + " " + body + " " + P["DARK_GRAY"] + box_char("│") + RESET)
        lines.append(bottom)
        pad_top = max(0, (rows - len(lines)) // 2)
        body = ("\r\n" * pad_top) + "\033[K\r\n".join(lines) + "\033[K"
        sys.stdout.write("\033[H\033[2J" + body)
        sys.stdout.flush()
        self.read_key()

    def handle_key(self, key: Optional[str]) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance whose state is updated.
              * key (Optional[str]): Canonical key token from read_key() or
                'RESIZE' from _read_key_with_pulse(), or None.
          - External Sources:
              * Terminal height via shutil.get_terminal_size((100, 30)).
              * Delegated filesystem/terminal actions (open_selected, view_file,
                edit_selected, copy_selected, move_selected, make_directory,
                delete_selected, show_help, Pane.refresh).

        Objective:
          Dispatch a single decoded input token to the corresponding exit,
          pane-focus, cursor-navigation, directory-traversal, file-operation,
          refresh, or help action, updating self.message for user feedback or
          reporting unmapped keys cleanly.

        Output:
          - Return (None): Mutates controller/pane state in place.
          - Side Effects: May update self.running, self.active, self.panes,
            self.message, or trigger interactive modal/file operations.

        Example Output:
          None  # key='TAB' toggles self.active and sets 'Active pane: RIGHT'
        """
        # Step 1: Ignore empty/resize no-ops and compute current visible row count.
        if key is None:
            return
        rows = shutil.get_terminal_size((100, 30)).lines
        visible_rows = max(3, rows - 9)
        if key == "RESIZE":
            return
        # Step 2: Handle quit, pane focus switching, and vertical cursor navigation.
        if key in ("CTRL_C", "F10", "q", "Q"):
            self.running = False
        elif key == "TAB":
            self.active = 1 - self.active
            self.message = f"Active pane: {'LEFT' if self.active == 0 else 'RIGHT'}"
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
        # Step 3: Handle directory entry/parent traversal and F1/F3..F8 file operations.
        elif key == "ENTER":
            self.open_selected()
        elif key == "BACKSPACE":
            if self.pane.path.parent != self.pane.path:
                self.pane.path = self.pane.path.parent
                self.pane.index = self.pane.scroll = 0
                self.pane.refresh()
                self.message = f"Directory: {self.pane.path}"
        elif key == "F1":
            self.show_help()
        elif key == "F3":
            entry = self.pane.selected()
            if entry and not entry.is_dir:
                self.view_file(entry.path)
        elif key == "F4":
            self.edit_selected()
        elif key == "F5":
            self.copy_selected()
        elif key == "F6":
            self.move_selected()
        elif key == "F7":
            self.make_directory()
        elif key == "F8":
            self.delete_selected()
        # Step 4: Handle refresh, pane swap, ESC status reset, and unmapped key notice.
        elif key == "CTRL_L" or key == "r" or key == "R":
            for pane in self.panes:
                pane.refresh()
            self.message = "Both panes refreshed"
        elif key == "F9":
            self.panes.reverse()
            self.active = 1 - self.active
            self.message = "Panes swapped"
        elif key == "ESC":
            self.message = "Ready"
        else:
            self.message = f"Unmapped key: {key!r}  (F1 for help)"

    def run(self) -> int:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance ready for interactive execution.
          - External Sources:
              * TTY checks on sys.stdin and sys.stdout; error output on sys.stderr.
              * POSIX termios.tcgetattr/tcsetattr, tty.setraw on self.stdin_fd.
              * POSIX signal.getsignal / signal.signal for SIGTERM cleanup.
              * Terminal frame output and pulsed key polling via draw() and
                _read_key_with_pulse().

        Objective:
          Manage the full interactive TUI lifecycle: refuse non-TTY streams
          with exit code 2, save original termios and SIGTERM handler, enter
          raw mode and alternate screen with hidden cursor, loop draw ->
          pulsed poll -> handle_key until self.running is False or interrupted,
          and unconditionally restore termios, cursor, normal screen, and
          SIGTERM handler in a finally block.

        Output:
          - Return (int): 0 on clean interactive exit; 2 if stdin or stdout is
            not a TTY.
          - Side Effects: Takes over alternate screen and raw mode for the
            session, installs a temporary SIGTERM handler, and restores all
            terminal state before returning.

        Example Output:
          0   # clean interactive quit via F10, q, or Ctrl+C
          2   # invoked non-interactively without a TTY
        """
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            print("ncrush mc needs an interactive terminal; use --static for a snapshot.", file=sys.stderr)
            return 2
        self.original_termios = termios.tcgetattr(self.stdin_fd)
        previous_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, lambda _signum, _frame: (_ for _ in ()).throw(KeyboardInterrupt()))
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
            signal.signal(signal.SIGTERM, previous_sigterm)
        return 0

    def _read_key_with_pulse(self, marker: Optional[tuple[int, int]]) -> Optional[str]:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance.
              * marker (Optional[tuple[int, int]]): 1-based (row, col) position
                of the breathing hexagon glyph from marker_position(), or None.
          - External Sources:
              * Keyboard polling via self.read_key() (60 ms slices).
              * Terminal resize check via shutil.get_terminal_size((100, 30)).
              * Standard output sys.stdout and ncrush_sig(animated=True).

        Objective:
          Block until either a keypress arrives or the terminal size changes
          (returning 'RESIZE'), while surgically repainting only the single
          bottom-right signature cell on each idle 60 ms tick so the frame
          stays flicker-free.

        Output:
          - Return (Optional[str]): Decoded key token or 'RESIZE'.
          - Side Effects: Moves cursor to marker and repaints 1 cell on
            sys.stdout during idle ticks.

        Example Output:
          'DOWN'
          'RESIZE'
        """
        # Stay in the current frame; only the single signature cell is repainted while idle.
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

    def static(self, count: int = 8) -> None:
        """
        Input:
          - Parameters:
              * self (NcrushMC): Controller instance with refreshed panes.
              * count (int): Minimum number of entry rows to print per pane
                (clamped to >= 3, default 8).
          - External Sources:
              * Module regex ANSI_RE and standard output via print().
              * Terminal width via self._pane_widths().

        Objective:
          Render a compact, ANSI-free dual-pane snapshot (with static bottom-
          right hexagon and per-pane entry-count footer) suitable for pipes,
          logs, automated tests, and quick CLI inspection.

        Output:
          - Return (None): Prints plain-text snapshot lines to stdout.
          - Side Effects: Writes stripped dual-pane snapshot to sys.stdout.

        Example Output:
          None  # prints plain-text title, rounded dual-pane box, and LEFT/RIGHT summaries
        """
        left, right = self.panes
        lw, rw = self._pane_widths()
        rows = max(3, count)
        clean = lambda s: ANSI_RE.sub("", s)
        print(clean(self._title_line()))
        print(clean(self._border_top()))
        print(clean(self._pane_line(self._pane_title(left, 0, lw), self._pane_title(right, 1, rw))))
        print(clean(self._pane_line(self._column_header(lw, self.active == 0), self._column_header(rw, self.active == 1))))
        print(clean(self._border_mid()))
        for row in range(rows):
            print(clean(self._pane_line(self._entry_row(left, row, 0, lw), self._entry_row(right, row, 1, rw))))
        print(clean(self._border_bottom(animated=False)))
        for i, pane in enumerate(self.panes):
            print(f"  {'LEFT' if i == 0 else 'RIGHT'}: {pane.path} ({len(pane.entries)} entries)")


def main(argv: Optional[list[str]] = None) -> int:
    """
    Input:
      - Parameters:
          * argv (Optional[list[str]]): Optional CLI argument vector; None
            parses sys.argv[1:] via argparse.
      - External Sources:
          * Command-line arguments (argv / sys.argv), sys.stdin.isatty(),
            sys.stdout.isatty(), and module global WIDE_AMBIGUOUS.
          * Target directories passed as LEFT and optional RIGHT positional
            arguments (defaulting to current working directory).

    Objective:
      Parse CLI flags (--static, --theme, --wide-ambiguous, LEFT, RIGHT),
      enable WIDE_AMBIGUOUS if requested, instantiate NcrushMC with expanded
      absolute paths, and emit either a plain-text static snapshot (when
      --static is set or stdin/stdout is non-interactive) or launch the full
      interactive TUI via app.run().

    Output:
      - Return (int): Exit status code (0 on clean static/interactive exit;
        2 if argparse fails or interactive mode lacks a TTY).
      - Side Effects: May set module global WIDE_AMBIGUOUS = True, writes
        static or interactive TUI output to stdout, and delegates file/editor
        actions during interactive sessions.

    Example Output:
      0   # nmc --static /repo /repo/examples
      2   # invalid CLI flag
    """
    parser = argparse.ArgumentParser(description="ncrush-styled dual-pane terminal file manager")
    parser.add_argument("left", nargs="?", default=".", help="left pane directory (default: current directory)")
    parser.add_argument("right", nargs="?", help="right pane directory (default: same as left)")
    parser.add_argument("--static", action="store_true", help="print a static, ANSI-free two-pane snapshot")
    parser.add_argument("--theme", choices=("dark", "light"), help="force terminal theme")
    parser.add_argument("--wide-ambiguous", action="store_true", help="treat East Asian ambiguous-width glyphs as 2 cells and use ASCII borders")
    args = parser.parse_args(argv)

    global WIDE_AMBIGUOUS
    if args.wide_ambiguous:
        WIDE_AMBIGUOUS = True
    left = Path(args.left).expanduser().absolute()
    right = Path(args.right).expanduser().absolute() if args.right else left
    app = NcrushMC(left, right, args.theme)
    if args.static or not (sys.stdin.isatty() and sys.stdout.isatty()):
        app.static()
        return 0
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
