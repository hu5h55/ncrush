#!/usr/bin/env python3
"""ncrush mc — a small, zero-dependency, dual-pane terminal file manager.

A Midnight Commander-inspired TUI styled with the ncrush design language.
Python 3.9+; POSIX terminals (Linux/macOS). No third-party dependencies.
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

VERSION = "0.1.0"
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
    match = OSC11_RE.search(response)
    if not match:
        return None
    rgb = [int(part, 16) / ((16 ** len(part)) - 1) for part in match.groups()]
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def detect_theme() -> str:
    forced = os.environ.get("NCRUSH_THEME", "").strip().lower()
    if forced in THEMES:
        return forced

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
    global P
    chosen = name if name in THEMES else detect_theme()
    P = THEMES[chosen]
    return chosen


def char_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    ea = unicodedata.east_asian_width(ch)
    return 2 if ea in ("W", "F") or (WIDE_AMBIGUOUS and ea == "A") else 1


def vis_len(text: str) -> int:
    return sum(char_width(ch) for ch in ANSI_RE.sub("", text))


def safe_display(value: object) -> str:
    """Keep filenames and error messages from injecting terminal control characters."""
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
    """Truncate plain text by terminal cells, not Python code points."""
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
    """Truncate and right-pad text while preserving embedded ANSI styling."""
    current = vis_len(text)
    if current <= width:
        return text + (" " * (width - current))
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
    suffix = ".." if width >= 4 else ""
    used += len(suffix)
    out.append(suffix)
    out.append(RESET)
    out.append(" " * max(0, width - used))
    return "".join(out)


def color_text(text: str, color: str, bold: bool = False, dim: bool = False) -> str:
    return f"{DIM if dim else ''}{BOLD if bold else ''}{color}{text}{RESET}"


def ncrush_sig(animated: bool = True) -> str:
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
    return BOX.get(ch, ch) if WIDE_AMBIGUOUS else ch


def box_run(ch: str, count: int) -> str:
    return box_char(ch) * max(0, count)


def fmt_size(path: Path, is_dir: bool, is_link: bool) -> str:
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
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(path.lstat().st_mtime))
    except OSError:
        return "----------"


@dataclass
class Entry:
    name: str
    path: Path
    is_dir: bool = False
    is_link: bool = False
    size: str = ""
    mtime: str = ""


@dataclass
class Pane:
    path: Path
    entries: list[Entry] = field(default_factory=list)
    index: int = 0
    scroll: int = 0
    error: str = ""

    def refresh(self) -> None:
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
        if 0 <= self.index < len(self.entries):
            return self.entries[self.index]
        return None

    def move(self, delta: int, visible_rows: int) -> None:
        if not self.entries:
            return
        self.index = max(0, min(len(self.entries) - 1, self.index + delta))
        if self.index < self.scroll:
            self.scroll = self.index
        elif self.index >= self.scroll + visible_rows:
            self.scroll = self.index - visible_rows + 1

    def select_edge(self, last: bool, visible_rows: int) -> None:
        if not self.entries:
            return
        self.index = len(self.entries) - 1 if last else 0
        self.scroll = max(0, self.index - visible_rows + 1) if last else 0


class NcrushMC:
    def __init__(self, left: Path, right: Path, theme: Optional[str] = None):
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
        return self.panes[self.active]

    @property
    def other(self) -> Pane:
        return self.panes[1 - self.active]

    def _entry_kind(self, entry: Entry) -> tuple[str, str]:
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
        """Combine independently rendered pane interiors with vertical borders."""
        lw, rw = self._pane_widths()
        left = fit_ansi(left, lw)
        right = fit_ansi(right, rw)
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        sep = P["DARK_GRAY"]
        return f"  {lc}{box_char('│')}{RESET}{left}{sep}{box_char('│')}{RESET}{right}{rc}{box_char('│')}{RESET}"

    def _pane_widths(self) -> tuple[int, int]:
        cols = shutil.get_terminal_size((100, 30)).columns
        total = max(30, cols - 2 * 2 - 3)  # indent + outer borders + middle divider
        left = total // 2
        return left, total - left

    def _border_top(self) -> str:
        lw, rw = self._pane_widths()
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        mid = P["DARK_GRAY"]
        return (f"  {lc}{box_char('╭')}{box_run('─', lw)}{RESET}"
                f"{mid}{box_char('┬')}{RESET}{rc}{box_run('─', rw)}{box_char('╮')}{RESET}")

    def _border_mid(self) -> str:
        lw, rw = self._pane_widths()
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        mid = P["DARK_GRAY"]
        return (f"  {lc}{box_char('├')}{box_run('─', lw)}{RESET}"
                f"{mid}{box_char('┼')}{RESET}{rc}{box_run('─', rw)}{box_char('┤')}{RESET}")

    def _border_bottom(self, animated: bool = True) -> str:
        lw, rw = self._pane_widths()
        lc = P["CYAN"] if self.active == 0 else P["DARK_GRAY"]
        rc = P["CYAN"] if self.active == 1 else P["DARK_GRAY"]
        mid = P["DARK_GRAY"]
        right_fill = max(0, rw - 2)
        return (f"  {lc}{box_char('╰')}{box_run('─', lw)}{RESET}"
                f"{mid}{box_char('┴')}{RESET}{rc}{box_run('─', right_fill)}{RESET}"
                f"{ncrush_sig(animated)}{rc}{box_char('─')}{box_char('╯')}{RESET}")

    def _title_line(self) -> str:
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
        try:
            return safe_display("~" + str(path.relative_to(Path.home())) if path == Path.home() or Path.home() in path.parents else str(path))
        except (ValueError, OSError):
            return safe_display(path)

    def _pane_title(self, pane: Pane, idx: int, width: int) -> str:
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
        name_width = max(5, width - 2 - 1 - 1 - 1 - 8 - 1 - 11 - 1)
        plain = "  " + "  " + "NAME".ljust(name_width) + " " + "SIZE".rjust(8) + " " + "MODIFIED".rjust(11) + " "
        plain = visible_text(plain, width)
        return color_text(plain, P["GRAY"] if active else P["DARK_GRAY"], bold=active, dim=not active)

    def _entry_row(self, pane: Pane, idx: int, pane_index: int, width: int) -> str:
        entry_idx = pane.scroll + idx
        entry = pane.entries[entry_idx] if entry_idx < len(pane.entries) else None
        active = pane_index == self.active
        if entry is None:
            return " " * width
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
        size = shutil.get_terminal_size((100, 30))
        cols, rows = size.columns, size.lines
        self.term_size = size
        lw, rw = self._pane_widths()
        visible_rows = max(3, rows - 9)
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
        lines = self.render()
        body = "\033[K\r\n".join(lines) + "\033[K"
        sys.stdout.write("\033[H" + body + "\033[J")
        sys.stdout.flush()

    def marker_position(self) -> Optional[tuple[int, int]]:
        for row in range(len(self.last_lines) - 1, -1, -1):
            plain = ANSI_RE.sub("", self.last_lines[row])
            pos = max(plain.rfind("⬡"), plain.rfind("⬢"))
            if pos >= 0:
                return row + 1, sum(char_width(ch) for ch in plain[:pos]) + 1
        return None

    def read_key(self) -> Optional[str]:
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
        """Temporarily restore canonical input so normal line editing works."""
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
                    pass
            tty.setraw(self.stdin_fd)
            sys.stdout.write("\033[?25l")
            sys.stdout.flush()
        value = value.strip()
        if not value:
            value = default.strip()
        return value or None

    def _confirm(self, prompt: str) -> bool:
        answer = self._prompt(prompt + " [y/N]: ")
        return bool(answer and answer.lower() in ("y", "yes"))

    @staticmethod
    def _remove_path(path: Path) -> None:
        if path.is_symlink() or not path.is_dir():
            path.unlink()
        else:
            shutil.rmtree(path)

    @staticmethod
    def _copy_path(src: Path, dst: Path) -> None:
        if src.is_symlink():
            target = os.readlink(src)
            os.symlink(target, dst, target_is_directory=src.is_dir())
        elif src.is_dir():
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)

    def copy_selected(self) -> None:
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
        assert self.viewer is not None
        while True:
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
            tail = f"  {self.viewer['offset'] + 1}-{min(len(source), self.viewer['offset'] + view_rows)} / {len(source)}   ↑↓ PgUp/PgDn   q/ESC close"
            if self.viewer["truncated"]:
                tail += "   [first 4 MiB only]"
            lines.append(color_text(visible_text(tail, max(1, cols - 1)), P["GRAY"]))
            body = "\033[K\r\n".join(lines[:rows]) + "\033[K"
            sys.stdout.write("\033[H" + body + "\033[J")
            sys.stdout.flush()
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
        sys.stdout.write(RESET + "\033[?25h\033[?1049l")
        sys.stdout.flush()
        if self.original_termios is not None:
            termios.tcsetattr(self.stdin_fd, termios.TCSADRAIN, self.original_termios)

    def _resume_after_external(self) -> None:
        sys.stdout.write("\033[?1049h\033[?25l\033[2J\033[H")
        sys.stdout.flush()
        tty.setraw(self.stdin_fd)

    def show_help(self) -> None:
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
        if key is None:
            return
        rows = shutil.get_terminal_size((100, 30)).lines
        visible_rows = max(3, rows - 9)
        if key == "RESIZE":
            return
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
        """Render a compact, ANSI-free snapshot for pipes and quick inspection."""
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
