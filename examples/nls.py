#!/usr/bin/env python3
"""nls — simple ncrush-styled ls. Zero dependencies.

  nls [-a] [-s] [PATH]
    -a  show hidden files     -s  static output (auto when piped)

Keys: ↑/↓ j/k move · PgUp/PgDn jump · Enter open · b/Esc/←/Backspace back
      . toggle hidden · r refresh · q quit
"""
import math, os, re, select, shutil, signal, socket, stat, sys, termios, time, tty, unicodedata
from datetime import datetime

VERSION = '1.0.0'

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
    if os.environ.get('TERM_PROGRAM') == 'Apple_Terminal' or os.environ.get('TERM', '') in ('', 'dumb'):
        return False
    ct = os.environ.get('COLORTERM', '').lower()
    if ct in ('truecolor', '24bit'):
        return True
    return os.environ.get('TERM_PROGRAM', '') in (
        'iTerm.app', 'WezTerm', 'vscode', 'ghostty', 'Alacritty', 'kitty', 'Hyper',
    )


def _parse_osc11_lum(resp):
    m = re.search(r'rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)', resp)
    if not m:
        return None
    r, g, b = (int(ch, 16) / max(1, (16 ** len(ch)) - 1) for ch in m.groups())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def detect_terminal_theme(timeout=0.12):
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


def apply_ncrush_theme(mode=None):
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
    if unicodedata.combining(ch):
        return 0
    ea = unicodedata.east_asian_width(ch)
    return 2 if (ea in ('W', 'F') or (WIDE_AMBIGUOUS and ea == 'A')) else 1


def vis_len(s):
    return sum(char_width(c) for c in ANSI_RE.sub('', s))


def row_prefix(selected):
    return f'{CYAN}{BOLD}❯{RESET} ' if selected else '  '


def truncate_ansi(text, max_w):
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
    if col is None:
        col = DARK_GRAY
    vbar = '|' if WIDE_AMBIGUOUS else '│'
    padded = pad_cell(text, max(0, total_inner_w - 2), 'left', bg=bg)
    return f'{indent}{col}{vbar}{RESET}{bg} {padded} {RESET if bg else ""}{col}{vbar}{RESET}'


def render_grid_row(cells, widths, aligns=None, col=None, indent='  ', selected=False):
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
    for r_idx in range(len(visible_lines) - 1, -1, -1):
        plain = ANSI_RE.sub('', visible_lines[r_idx])
        for ch in ('⬡', '⬢'):
            pos = plain.rfind(ch)
            if pos != -1:
                return (r_idx + 1, sum(char_width(c) for c in plain[:pos]) + 1)
    return None


def _parse_key_from_fd(fd):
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
    for unit in ('B', 'K', 'M', 'G', 'T'):
        if n < 1024 or unit == 'T':
            return f'{n}{unit}' if unit == 'B' else f'{n:.1f}{unit}'
        n /= 1024


def owner(st):
    try:
        import pwd, grp
        return f'{pwd.getpwuid(st.st_uid).pw_name}:{grp.getgrgid(st.st_gid).gr_name}'
    except Exception:
        return f'{st.st_uid}:{st.st_gid}'


class Entry:
    __slots__ = ('name', 'path', 'st', 'is_dir', 'is_link', 'target', 'err')

    def __init__(self, path):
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
        if self.is_dir: return 'directory'
        if self.is_link: return 'symlink'
        if self.st and stat.S_ISREG(self.st.st_mode): return 'file'
        return 'special'


def list_dir(path, hidden):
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
    if e.is_dir: return f'{BLUE}{BOLD}▸ {e.name}/{RESET}'
    if e.is_link: return f'{MAGENTA}  {e.name}{GRAY} → {e.target}{RESET}'
    if e.st and e.st.st_mode & 0o111: return f'{GREEN}  {e.name}*{RESET}'
    return f'{WHITE}  {e.name}{RESET}'


def row_cells(e):
    if e.st is None:
        return [name_cell(e), f'{GRAY}-{RESET}', f'{GRAY}-{RESET}', f'{RED}{e.err}{RESET}']
    size = '-' if e.is_dir else human(e.st.st_size)
    mtime = datetime.fromtimestamp(e.st.st_mtime).strftime('%Y-%m-%d %H:%M')
    return [name_cell(e), f'{GRAY}{size}{RESET}', f'{GRAY}{mtime}{RESET}', f'{GRAY}{stat.filemode(e.st.st_mode)}{RESET}']


# ── nls: layout & rendering ─────────────────────────────────────────────────
def compute_layout(cols):
    inner_w = max(60, min(cols - 5, 130))
    fixed = [8, 16, 10]
    n = len(fixed) + 1
    name_w = inner_w - sum(fixed) - (2 * n + (n - 1))
    return inner_w, [name_w] + fixed


class State:
    def __init__(self, root, hidden):
        self.root, self.hidden = root, hidden
        self.stack = [root]          # L0 = stack[0]; deeper = L1
        self.cur = 0
        self.top = 0
        self.detail = None           # Entry when at L2
        self.reload()

    @property
    def cwd(self): return self.stack[-1]
    @property
    def has_up(self): return len(self.stack) > 1

    def reload(self):
        self.entries, self.err = list_dir(self.cwd, self.hidden)
        self.cur = max(0, min(self.cur, self.nrows() - 1))

    def nrows(self): return len(self.entries) + (1 if self.has_up else 0)

    def entry_at(self, i):
        if self.has_up:
            return None if i == 0 else self.entries[i - 1]
        return self.entries[i]


def short(p):
    home = os.path.expanduser('~')
    return '~' + p[len(home):] if p == home or p.startswith(home + os.sep) else p


def build_lines(s, cols, rows, static=False):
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
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)

    def restore(*_):
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except Exception:
            pass
        sys.stdout.write('\033[?25h\033[?1049l')
        sys.stdout.flush()

    def on_signal(*_):
        restore()
        sys.exit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    sys.stdout.write('\033[?1049h\033[?25l')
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
