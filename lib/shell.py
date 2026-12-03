#!/usr/bin/env python3
"""vanta-shell: the Vanta HUD. Draws the interface (frames, terminals, settings, launcher and, with
--greeter, the login screen) with cairo into memory shared with the `vanta` compositor (Rust, comp/).
The compositor owns the GPU, screen, keyboard and touchpad (through logind: no `video`/`input` group,
no keylogging), composites app windows (Firefox, Krita...) into our frames on the GPU, and sends us
the input meant for the HUD. Protocol: one JSON object per line, see comp/src/main.rs.

Super+Enter terminal · Super+Space launcher · Super+Tab next view · Super+1..9 pick view
Super+F focus mode · Super+R reset layout · Super+Q close view · Super+Shift+E log out
Drag a frame's top edge to move it, its bottom-right corner to resize it (saved per user).
"""
import os, re, sys, pty, glob, json, mmap, time, fcntl, shlex, socket, struct, select, termios, threading, subprocess, collections, faulthandler
faulthandler.dump_traceback_later(40, exit=True)  # never hang on a dead screen: log where it stuck, exit, greetd falls back
import cairo, pyte
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import art
from art import C, A, DIM, BG, text, stroke

GREETER = '--greeter' in sys.argv
HERE = os.path.dirname(os.path.realpath(__file__))
def home_dir(xdg, sub):
    """~/.config/vanta etc. The greeter account has no writable home, so it gets a private temp dir."""
    for d in (os.environ.get(xdg, os.path.expanduser('~/' + sub)) + '/vanta',
              os.environ.get('XDG_RUNTIME_DIR', '/nonexistent') + '/vanta-' + sub.strip('.')):
        try: os.makedirs(d, exist_ok=True); return d
        except OSError: pass
    import tempfile; return tempfile.mkdtemp(prefix='vanta-')


CFG, CACHE = home_dir('XDG_CONFIG_HOME', '.config'), home_dir('XDG_CACHE_HOME', '.cache')
LAYOUT = CFG + '/layout.json'
DEFAULT = [list(r) for r in art.slots(1280, 800)]
S = json.load(open(LAYOUT)) if os.path.exists(LAYOUT) else [list(r) for r in DEFAULT]
FOCUS = [250, 150, 990, 600]                     # focus mode: the active frame takes the HUD
FG, q = (.79, .86, .89), shlex.quote
WAKE_R, WAKE_W = os.pipe()                       # background threads poke this to request a redraw


def sh(cmd):
    try: return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=25).stdout
    except Exception: return ''


def bg(cmd): subprocess.Popen(cmd, shell=True, start_new_session=True)


def read(p, default=''):
    try: return open(p).read().strip()
    except OSError: return default


# ---------- live system data (slow reads run off the main thread) ----------
QUERIES = dict(wifi='nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY dev wifi list', ssid='nmcli -t -f ACTIVE,SSID dev wifi',
               radio='nmcli radio wifi', bt='bluetoothctl devices', bt_conn='bluetoothctl devices Connected',
               bt_paired='bluetoothctl devices Paired', bt_show='bluetoothctl show', vol='wpctl get-volume @DEFAULT_AUDIO_SINK@',
               sinks='pactl list short sinks', sink='pactl get-default-sink', bright='brightnessctl -m',
               profile='powerprofilesctl get', log='journalctl -b -n 15 -o cat --no-pager')
cache = collections.defaultdict(str)
st = dict(cpu=0.0, mem=0.0, memt=16.0, gpu=0.0, bat='--')
hist = {k: collections.deque([0.0] * 60, 60) for k in ('cpu', 'mem', 'gpu')}
prev = [0, 0]


def refresh(*keys, then=None):
    """Optionally run an action, then re-read the given keys (all if none) and redraw."""
    def work():
        if then: ui['msg'] = (sh(then + ' 2>&1').strip().splitlines() or [''])[-1][:90]
        for k in keys or QUERIES: cache[k] = sh(QUERIES[k])
        os.write(WAKE_W, b'.')
    threading.Thread(target=work, daemon=True).start()


def act(cmd, *keys): refresh(*keys, then=cmd)


def sample():
    f = list(map(int, read('/proc/stat').split('\n')[0].split()[1:]))
    tot, idle = sum(f), f[3] + f[4]
    st['cpu'] = 100 * (1 - (idle - prev[1]) / max(1, tot - prev[0])); prev[:] = [tot, idle]
    m = {l.split(':')[0]: int(l.split()[1]) for l in read('/proc/meminfo').splitlines()}
    st['memt'], st['mem'] = m['MemTotal'] / 1048576, (m['MemTotal'] - m['MemAvailable']) / 1048576
    st['bat'] = read((glob.glob('/sys/class/power_supply/BAT*/capacity') + ['/x'])[0], '--')
    g = glob.glob('/sys/class/drm/card*/device/tile0/gt0/freq0/act_freq')   # xe driver: Arc on Core Ultra Series 2
    if g: st['gpu'] = 100 * int(read(g[0], '0')) / max(1, int(read(g[0].replace('act_freq', 'max_freq'), '1')))
    for k, v in (('cpu', st['cpu']), ('mem', 100 * st['mem'] / st['memt']), ('gpu', st['gpu'])): hist[k].append(v)


def ssid(): return next((l[4:] for l in cache['ssid'].splitlines() if l.startswith('yes:')), 'OFFLINE')
def macs(k): return {l.split()[1]: ' '.join(l.split()[2:]) for l in cache[k].splitlines() if l.startswith('Device')}
def volume(): v = cache['vol'].split(); return int(float(v[1]) * 100) if len(v) > 1 else 0
def bright(): p = cache['bright'].split(','); return int(p[3].strip('%')) if len(p) > 3 else 50
def profile(): return cache['profile'].strip() or 'balanced'


# ---------- terminal: a pty + pyte (VT100/xterm emulation), drawn with cairo ----------
CW, LH = 6.3, 15                                   # JetBrains Mono 10.5 cell, in design px
COLORS = dict(default=FG, black=(.24, .35, .39), red=(1, .42, .42), green=(.43, .91, .66), brown=A, yellow=A,
              blue=C, magenta=(.72, .55, 1), cyan=(.5, .89, .96), white=(.9, .95, .97))


def color(c):
    if c in COLORS: return COLORS[c]
    try: return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except (ValueError, TypeError): return FG


class Term:
    def __init__(self, argv=None):
        self.cols = self.rows = 0
        self.screen = pyte.Screen(80, 24); self.stream = pyte.ByteStream(self.screen)
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.environ.update(TERM='xterm', COLORTERM='truecolor'); os.chdir(os.path.expanduser('~'))
            argv = argv or [os.environ.get('SHELL', '/bin/bash')]; os.execvp(argv[0], argv)
        self.fit(frames()[0])

    def fit(self, rect):
        """Match the terminal grid to its frame (after a drag, a resize or focus mode)."""
        c, r = max(20, int((rect[2] - 24) / CW)), max(5, int((rect[3] - 46) / LH))
        if (c, r) != (self.cols, self.rows):
            self.cols, self.rows = c, r; self.screen.resize(r, c)
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', r, c, 0, 0))

    def pump(self):
        try: self.stream.feed(os.read(self.fd, 65536)); return True
        except OSError: return False               # shell exited

    def send(self, b):
        try: os.write(self.fd, b)
        except OSError: pass

    def draw(self, cr, x, y):
        for r, line in self.screen.buffer.items():
            run, fg, start = '', None, 0
            for c in range(self.cols + 1):
                ch = line[c] if c < self.cols else None
                if ch is None or ch.fg != fg:
                    if run.strip(): text(cr, x + start * CW, y + (r + 1) * LH, run, 10.5, color(fg))
                    if ch is None: break
                    run, fg, start = '', ch.fg, c
                run += ch.data
        cx, cy = self.screen.cursor.x, self.screen.cursor.y
        cr.rectangle(x + cx * CW, y + cy * LH + 3, CW, LH); cr.set_source_rgba(*A, .8); cr.fill()


KEYS = {'Return': b'\r', 'KP_Enter': b'\r', 'BackSpace': b'\x7f', 'Tab': b'\t', 'Escape': b'\x1b', 'Up': b'\x1b[A', 'Down': b'\x1b[B',
        'Right': b'\x1b[C', 'Left': b'\x1b[D', 'Home': b'\x1b[H', 'End': b'\x1b[F', 'Delete': b'\x1b[3~', 'Prior': b'\x1b[5~', 'Next': b'\x1b[6~'}
MEDIA = {'XF86AudioRaiseVolume': 'wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 5%+', 'XF86AudioLowerVolume': 'wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%-',
         'XF86AudioMute': 'wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle', 'XF86AudioMicMute': 'wpctl set-mute @DEFAULT_AUDIO_SOURCE@ toggle',
         'XF86MonBrightnessUp': 'brightnessctl -q set 5%+', 'XF86MonBrightnessDown': 'brightnessctl -q set 5%-'}

# ---------- UI state + immediate-mode widgets ----------
ui = dict(appfocus=False, focusmode=False, launcher=False, sel=0, focus='password' if GREETER else None, msg='', night=os.path.exists(CACHE + '/night'))
fields = collections.defaultdict(str)
views, hits, drag = [], [], None                                # views: Term, App (a window) or page names
active = 0


def button(cr, x, y, w, h, label, cb, on=False, col=C):
    cr.rectangle(x, y, w, h)
    if on: cr.set_source_rgba(*col, .14); cr.fill_preserve()
    stroke(cr, col, .9 if on else .35)
    text(cr, x + w / 2, y + h / 2 + 3.5, label, 9.5, col if on else FG, .5)
    hits.append((x, y, w, h, lambda fx: cb()))


def slider(cr, x, y, w, label, val, cb):
    text(cr, x, y, f'{label} // {val}%', 8.5, DIM)
    cr.rectangle(x, y + 7, w, 4); cr.set_source_rgb(.055, .118, .145); cr.fill()
    cr.rectangle(x, y + 7, w * val / 100, 4); cr.set_source_rgb(*C); cr.fill()
    hits.append((x, y - 4, w, 18, lambda fx: cb(max(0, min(100, int(fx * 100))))))


def field(cr, x, y, w, name, secret=False, hint=''):
    v, f = fields[name], ui['focus'] == name
    cr.rectangle(x, y, w, 24); stroke(cr, C, 1 if f else .4)
    shown = ('•' * len(v) if secret else v)[-int((w - 20) / CW):]
    text(cr, x + 8, y + 16, shown or hint, 10.5, FG if v else DIM)
    if f: cr.rectangle(x + 9 + len(shown) * CW, y + 6, 2, 13); cr.set_source_rgb(*A); cr.fill()
    hits.append((x, y, w, 24, lambda fx: ui.update(focus=name)))


def row(cr, x, y, w, name, val='', btn=None):
    text(cr, x, y + 15, name[:34], 10.5, FG); text(cr, x + w - 100, y + 15, val[:24], 10, C, 1)
    if btn: button(cr, x + w - 90, y, 90, 22, btn[0], btn[1], btn[2] if len(btn) > 2 else False)


def title(cr, x, y, s, col=A): text(cr, x, y + 14, s, 9.5, col)


# ---------- settings pages (drawn inside the centre frame) ----------
def p_wifi(cr, x, y, w, h):
    title(cr, x, y, 'WIFI //'); button(cr, x + w - 90, y, 90, 22, 'RESCAN', lambda: act('nmcli dev wifi rescan; sleep 3', 'wifi', 'ssid'))
    field(cr, x, y + 32, w, 'wifipw', True, 'password (only if the network needs one)')
    seen, yy = set(), y + 72
    for line in cache['wifi'].splitlines():
        use, name, sig, sec = (line.replace('\\:', '\0').split(':') + [''] * 4)[:4]; name = name.replace('\0', ':')
        if not name or name in seen or yy > y + h - 26: continue
        seen.add(name)
        pw = lambda: f" password {q(fields['wifipw'])}" if fields['wifipw'] else ''
        b = ('DISCONNECT', lambda: act('nmcli dev disconnect wifi', 'wifi', 'ssid')) if use == '*' else \
            ('CONNECT', lambda n=name: act(f'nmcli dev wifi connect {q(n)}' + pw(), 'wifi', 'ssid'), True)
        row(cr, x, yy, w, ('● ' if use == '*' else '  ') + name, f'{sig}% {sec or "open"}', b); yy += 30


def p_bluetooth(cr, x, y, w, h):
    title(cr, x, y, 'BLUETOOTH //')
    button(cr, x + w - 90, y, 90, 22, 'SCAN 10s', lambda: act('bluetoothctl --timeout 10 scan on >/dev/null', 'bt', 'bt_conn', 'bt_paired'))
    conn, paired, yy = macs('bt_conn'), macs('bt_paired'), y + 40
    for mac, name in macs('bt').items():
        if yy > y + h - 26: break
        b = ('DISCONNECT', lambda m=mac: act(f'bluetoothctl disconnect {m}', 'bt_conn')) if mac in conn else \
            ('CONNECT', lambda m=mac: act(f'bluetoothctl connect {m}', 'bt_conn'), True) if mac in paired else \
            ('PAIR', lambda m=mac: act(f'bluetoothctl pair {m} && bluetoothctl trust {m} && bluetoothctl connect {m}', 'bt_conn', 'bt_paired'), True)
        row(cr, x, yy, w, name, 'connected' if mac in conn else 'paired' if mac in paired else 'nearby', b); yy += 30


def p_audio(cr, x, y, w, h):
    title(cr, x, y, 'AUDIO //'); slider(cr, x, y + 36, w, 'VOLUME', volume(), lambda v: act(f'wpctl set-volume @DEFAULT_AUDIO_SINK@ {v}%', 'vol'))
    yy = y + 66
    for s in [l.split('\t') for l in cache['sinks'].splitlines()][:6]:
        row(cr, x, yy, w, s[1].replace('alsa_output.', '')[:34], 'default' if s[1] == cache['sink'].strip() else '',
            ('USE', lambda n=s[1]: act(f'pactl set-default-sink {q(n)}', 'sink'))); yy += 30
    title(cr, x, yy + 10, 'INTEL CORE ULTRA SERIES 2 FIXES //', C)
    for i, (n, cmd) in enumerate((('APPLY FIXES', 'vanta-audio-fix sof'), ('LEGACY MODE', 'vanta-audio-fix legacy'),
                                  ('STATUS', 'vanta-audio-fix status'), ('TEST', 'vanta-audio-fix test'))):
        button(cr, x + i * (w / 4), yy + 34, w / 4 - 6, 24, n, lambda c=cmd: open_term(['sh', '-c', c + '; printf "\\n[enter] close"; read _']), i == 0)


def p_display(cr, x, y, w, h):
    title(cr, x, y, 'DISPLAY //'); row(cr, x, y + 32, w, 'Built-in panel', '2560x1600 · 200%')
    slider(cr, x, y + 76, w, 'BRIGHTNESS', bright(), lambda v: act(f'brightnessctl -q set {max(v, 5)}%', 'bright'))
    row(cr, x, y + 100, w, 'Night light', 'on' if ui['night'] else 'off', ('TOGGLE', toggle_night, ui['night']))


def p_power(cr, x, y, w, h):
    title(cr, x, y, 'POWER //'); row(cr, x, y + 32, w, 'Battery', st['bat'] + '%')
    for i, n in enumerate(('power-saver', 'balanced', 'performance')):
        button(cr, x + i * (w / 3), y + 66, w / 3 - 6, 26, n.upper(), lambda n=n: act(f'powerprofilesctl set {n}', 'profile'), n == profile())
    for i, (n, c) in enumerate((('SUSPEND', 'suspend'), ('REBOOT', 'reboot'), ('POWER OFF', 'poweroff'))):
        button(cr, x + i * (w / 3), y + 106, w / 3 - 6, 26, n, lambda c=c: bg(f'systemctl {c}'), False, A if c == 'poweroff' else C)


ART = CFG + '/artcraft.json'


def p_artcraft(cr, x, y, w, h):
    """ArtCraft launcher. Apps open as windows in Vanta's frames: NATIVE (Wayland) by default, or X11 for apps
    that only speak X (they get their own X server inside a window). Every app runs in its own memory-capped
    scope so one big canvas can't stall 16 GB."""
    apps = json.load(open(ART)) if os.path.exists(ART) else []
    def save(): json.dump(apps, open(ART, 'w'), indent=1)
    title(cr, x, y, 'ARTCRAFT //'); yy = y + 32
    for a in apps[:10]:
        text(cr, x, yy + 15, a['name'][:26], 10.5, FG); text(cr, x + 190, yy + 15, f"cap {a.get('mem', '8G')}", 9, DIM)
        button(cr, x + w - 250, yy, 70, 22, 'X11' if a.get('x11') else 'NATIVE', lambda a=a: (a.update(x11=not a.get('x11')), save()))
        button(cr, x + w - 174, yy, 80, 22, 'REMOVE', lambda a=a: (apps.remove(a), save()))
        button(cr, x + w - 88, yy, 88, 22, 'LAUNCH', lambda a=a: outside(a['exec'], a.get('mem', '8G'), a.get('x11')), True, A); yy += 30
    field(cr, x, y + h - 30, w * .3, 'art_name', hint='name'); field(cr, x + w * .31, y + h - 30, w * .42, 'art_exec', hint='command')
    field(cr, x + w * .74, y + h - 30, w * .1, 'art_mem', hint='8G')
    button(cr, x + w * .86, y + h - 30, w * .14, 24, 'ADD', lambda: fields['art_name'] and fields['art_exec'] and (
        apps.append(dict(name=fields['art_name'], exec=fields['art_exec'], mem=fields['art_mem'] or '8G')), save()), True, A)


def p_ucalgary(cr, x, y, w, h):
    log = dict(l.split() for l in read(CACHE + '/fixes.log').splitlines() if len(l.split()) == 2)
    off = set(read(CFG + '/fixes.disabled').split())
    def toggle(n): (off.discard if n in off else off.add)(n); open(CFG + '/fixes.disabled', 'w').write('\n'.join(off))
    title(cr, x, y, 'UCALGARY // corrections layer'); yy = y + 32
    for n in sorted({os.path.basename(f)[:-3] for f in glob.glob('/usr/share/vanta/fixes.d/*.sh') + glob.glob(CFG + '/fixes.d/*.sh')})[:10]:
        row(cr, x, yy, w, n, 'off' if n in off else log.get(n, 'not run'), ('ENABLE' if n in off else 'DISABLE', lambda n=n: toggle(n))); yy += 30
    if not fields['ucid']: fields['ucid'] = read(CFG + '/ucid')
    field(cr, x, yy + 10, w - 96, 'ucid', hint='UCID for eduroam')
    button(cr, x + w - 90, yy + 10, 90, 24, 'SAVE', lambda: open(CFG + '/ucid', 'w').write(fields['ucid']))
    button(cr, x, yy + 46, w, 26, 'RUN FIXES NOW', lambda: act(HERE + '/fixes.sh'), True)
    text(cr, x, yy + 92, f'Add corrections as executable scripts in {CFG}/fixes.d/', 9, DIM)


PAGES = dict(wifi=p_wifi, bluetooth=p_bluetooth, audio=p_audio, display=p_display, power=p_power, artcraft=p_artcraft, ucalgary=p_ucalgary)


def toggle_night():
    ui['night'] = not ui['night']
    if ui['night']: open(CACHE + '/night', 'w').close()
    elif os.path.exists(CACHE + '/night'): os.remove(CACHE + '/night')


class App:
    """An app window. The compositor draws it inside our centre frame; we draw the frame around it."""
    def __init__(self, id, title, app): self.id, self.name = id, (title or app or 'app').upper()[:40]


def app_view(id): return next((v for v in views if isinstance(v, App) and v.id == id), None)


def view_name(i, v): return f'TERMINAL {i + 1}' if isinstance(v, Term) else v.name if isinstance(v, App) else v.upper()


def open_term(argv=None):
    global active
    views.append(Term(argv)); active = len(views) - 1


def open_page(name):
    global active
    if name not in views: views.append(name)
    active = views.index(name); refresh()


def close_view():
    global active
    if not views: return
    if isinstance(views[active], App): return send(t='close', id=views[active].id)   # removed when it is gone
    v = views.pop(active)
    if isinstance(v, Term):
        try: os.kill(v.pid, 15)
        except OSError: pass
    active = max(0, min(active, len(views) - 1))


def desktop_apps():
    apps = []
    for f in glob.glob('/usr/share/applications/*.desktop') + glob.glob(os.path.expanduser('~/.local/share/applications/*.desktop')):
        d = {}
        for l in open(f, errors='ignore'):
            if l.startswith('[') and d: break
            if '=' in l: k, v = l.rstrip('\n').split('=', 1); d.setdefault(k, v)
        if d.get('Name') and d.get('Exec') and d.get('NoDisplay') != 'true':
            apps.append((d['Name'], re.sub(r'%[a-zA-Z]', '', d['Exec']).strip(), d.get('Terminal') == 'true'))
    return sorted(apps)


APPS = [] if GREETER else desktop_apps()


def matches():
    t = fields['query'].lower()
    items = [('TERMINAL', lambda: open_term())] + [(n.upper(), lambda n=n: open_page(n)) for n in PAGES]
    items += [(n, (lambda e=e: open_term(['sh', '-c', e])) if term else (lambda e=e: outside(e))) for n, e, term in APPS]
    return [i for i in items if t in i[0].lower()][:18]


# ---------- apps: they open as windows inside Vanta's frames ----------
XNAMES = []


def outside(cmd, mem='8G', x11=False):
    run = f'systemd-run --user --scope -q -p MemoryMax={mem} {cmd}'
    x, y, w, h = frames()[0]                                         # X11 apps: an X screen the size of the frame
    log = 'systemd-cat -t vanta-app ' if os.path.exists('/run/systemd/journal/stdout') else ''   # app output -> journal
    bg(f'VANTA_XGEOM={w - 2}x{h - 26} {HERE}/xapp {q(run)}' if x11 else log + run)
    ui['msg'] = 'STARTING ' + cmd.split()[0].split('/')[-1].upper()
    if x11: XNAMES.append(cmd.split()[0].split('/')[-1])               # names its Xwayland window


# ---------- login (greetd) ----------
def greetd(**req):
    if 'sock' not in ui: ui['sock'] = socket.socket(socket.AF_UNIX); ui['sock'].connect(os.environ['GREETD_SOCK'])
    s = ui['sock']
    b = json.dumps(req).encode(); s.sendall(struct.pack('=I', len(b)) + b)
    n, data = struct.unpack('=I', s.recv(4))[0], b''
    while len(data) < n: data += s.recv(n - len(data))
    return json.loads(data)


def login():
    r = greetd(type='create_session', username=fields['user'])
    while r.get('type') == 'auth_message':
        r = greetd(type='post_auth_message_response', response=fields['password'] if r.get('auth_message_type') in ('secret', 'visible') else None)
    if r.get('type') == 'success':
        greetd(type='start_session', cmd=[HERE + '/session'], env=['XDG_SESSION_TYPE=tty', 'XDG_CURRENT_DESKTOP=Vanta']); sys.exit(0)
    greetd(type='cancel_session'); ui['msg'] = (r.get('description') or 'access denied').upper(); fields['password'] = ''


# ---------- adjustable frames + focus mode ----------
def frames(): return [FOCUS] if ui['focusmode'] else S


def relayout():
    for v in views:
        if isinstance(v, Term): v.fit(frames()[0])


def start_drag(pos):
    """Drag a frame's top edge to move it, its bottom-right corner to resize it."""
    global drag
    mx, my = pos[0] / K, pos[1] / K
    if GREETER or ui['focusmode']: return False
    for i, (x, y, w, h) in enumerate(S):
        if x + w - 18 <= mx <= x + w + 8 and y + h - 18 <= my <= y + h + 8: drag = (i, 'size', mx, my, list(S[i])); return True
        if x <= mx <= x + w - 40 and y - 8 <= my <= y + 14: drag = (i, 'move', mx, my, list(S[i])); return True
    return False


def move_drag(pos):
    i, mode, sx, sy, (x, y, w, h) = drag
    dx, dy = round((pos[0] / K - sx) / 8) * 8, round((pos[1] / K - sy) / 8) * 8      # 8 px grid
    S[i] = [x, y, max(240, w + dx), max(140, h + dy)] if mode == 'size' else [min(max(0, x + dx), 1280 - w), min(max(80, y + dy), 760 - h), w, h]


def end_drag():
    global drag
    drag = None; json.dump(S, open(LAYOUT, 'w')); relayout()


def reset_layout():
    S[:] = [list(r) for r in DEFAULT]
    if os.path.exists(LAYOUT): os.remove(LAYOUT)
    relayout()


# ---------- drawing ----------
def graph(cr, x, y, w, h, data, col):
    cr.move_to(x, y + h)
    for i, v in enumerate(data): cr.line_to(x + i * w / 59, y + h - h * min(v, 100) / 100)
    stroke(cr, col, .9)


def draw_greeter(cr):
    art.boot_scene(cr, 1280, 800, time.strftime('%Y.%m.%d // %H:%M:%S // AUTH_REQUIRED')); cr.identity_matrix(); cr.scale(K, K)
    field(cr, 470, 470, 340, 'user', hint='user'); field(cr, 470, 504, 340, 'password', True, 'password')
    text(cr, 640, 550, ui['msg'], 10, A, .5)
    for i, (n, c) in enumerate((('SUSPEND', 'suspend'), ('REBOOT', 'reboot'), ('POWER OFF', 'poweroff'))):
        button(cr, 470 + i * 116, 570, 108, 26, n, lambda c=c: bg(f'systemctl {c}'))


def draw_desktop(cr):
    art.ruler(cr, time.strftime('%Y.%m.%d // %H:%M:%S') + f" // CORE_{st['cpu']:.1f}% // MEM_{st['mem']:.1f}/{st['memt']:.0f}GB // BAT_{st['bat']}%")
    art.platform(cr, 110, 92, 46); art.orbit(cr, 1180, 84)
    hits.append((0, 0, 260, 240, lambda fx: ui.update(launcher=not ui['launcher'], focus='query')))
    cr.move_to(22, 282); cr.line_to(22, 762); stroke(cr, C, .5)                         # views rail (left)
    text(cr, 44, 274, 'VIEWS //', 9, A)
    for i, v in enumerate(views[:24]):
        name = f'{i + 1}  ' + view_name(i, v)
        cr.move_to(14, 290 + i * 20); cr.line_to(22, 290 + i * 20); stroke(cr, C, .6)
        text(cr, 44, 294 + i * 20, name, 10.5, A if i == active else DIM)
        hits.append((40, 280 + i * 20, 180, 18, lambda fx, i=i: (globals().update(active=i), ui.update(appfocus=True))))
    F = frames()
    if not ui['focusmode']: art.connectors(cr, S)
    for i, (x, y, w, h) in enumerate(F): art.brackets(cr, x - 4, y - 4, w + 8, h + 8, A if i == 1 else C)

    x, y, w, h = F[0]                                                                    # centre frame
    cr.rectangle(x, y, w, h); stroke(cr, C, .45)
    if ui['launcher']:
        title(cr, x + 14, y + 8, 'LAUNCH //'); field(cr, x + 14, y + 30, w - 28, 'query', hint='apps · pages · commands')
        for i, (n, f) in enumerate(matches()):
            yy = y + 66 + i * 26
            if i == ui['sel']: cr.rectangle(x + 10, yy, w - 20, 24); cr.set_source_rgba(*A, .14); cr.fill()
            text(cr, x + 18, yy + 16, n[:60], 10.5, A if i == ui['sel'] else FG)
            hits.append((x + 10, yy, w - 20, 24, lambda fx, f=f: (f(), ui.update(launcher=False))))
    elif views:
        v = views[active]
        text(cr, x + 12, y + 16, f'◇ {view_name(active, v)}   ×', 9.5, FG)
        hits.append((x + w - 30, y, 30, 22, lambda fx: close_view()))
        cr.move_to(x, y + 24); cr.line_to(x + w, y + 24); stroke(cr, C, .25)
        if isinstance(v, Term): v.draw(cr, x + 12, y + 30)
        elif isinstance(v, str): PAGES[v](cr, x + 14, y + 36, w - 28, h - 50)
    else:
        for j, s in enumerate(('SUPER+ENTER  terminal', 'SUPER+SPACE  launch', 'SUPER+TAB    next view', 'click the emblem to launch')):
            text(cr, x + w / 2, y + h / 2 - 30 + j * 20, s, 11, DIM, .5, .7)

    if ui['focusmode']:
        art.bottom(cr, ['[FOCUS_MODE]', 'SUPER+F to return', f'[VIEW_{active + 1}/{len(views)}]']); return
    x, y, w, h = S[1]                                                                    # quick settings
    title(cr, x + 14, y + 4, 'SYS_CONTROL //')
    for j, (n, v) in enumerate((('WIFI', ssid()), ('BLUETOOTH', f"{len(macs('bt_conn'))} linked"), ('VOLUME', f'{volume()}%'),
                                ('MEMORY', f"{st['mem']:.1f} / {st['memt']:.0f} GB"), ('ARC GPU', f"{st['gpu']:.0f}%"))):
        text(cr, x + 14, y + 42 + j * 18, n, 9.5, DIM); text(cr, x + w - 14, y + 42 + j * 18, v, 10, C, 1)
    wifi_on, bt_on, bw = 'enabled' in cache['radio'], 'Powered: yes' in cache['bt_show'], (w - 40) / 4
    for i, (n, on, f) in enumerate((('WIFI', wifi_on, lambda: act(f"nmcli radio wifi {'off' if wifi_on else 'on'}", 'radio', 'ssid')),
                                    ('BT', bt_on, lambda: act(f"bluetoothctl power {'off' if bt_on else 'on'}", 'bt_show')),
                                    ('NIGHT', ui['night'], toggle_night),
                                    (profile()[:8].upper(), False, lambda: act('powerprofilesctl set ' + {'balanced': 'performance', 'performance': 'power-saver'}.get(profile(), 'balanced'), 'profile')))):
        button(cr, x + 14 + i * (bw + 4), y + 136, bw, 26, n, f, on)
    slider(cr, x + 14, y + 184, w - 28, 'BRIGHTNESS', bright(), lambda v: act(f'brightnessctl -q set {max(v, 5)}%', 'bright'))
    slider(cr, x + 14, y + 212, w - 28, 'VOLUME', volume(), lambda v: act(f'wpctl set-volume @DEFAULT_AUDIO_SINK@ {v}%', 'vol'))
    for i, (n, label) in enumerate((('wifi', 'WIFI'), ('bluetooth', 'BT'), ('audio', 'AUDIO'), ('artcraft', 'ART'))):
        button(cr, x + 14 + i * (bw + 4), y + 238, bw, 24, label, lambda n=n: open_page(n))

    x, y, w, h = S[2]                                                                    # logs + graphs
    for j, line in enumerate(cache['log'].splitlines()[-15:]): text(cr, x + 10, y + 18 + j * 15, line[:40], 8.5, DIM, 0, .85)
    for j, (k, col) in enumerate((('cpu', A), ('mem', C), ('gpu', C))):
        gy = y + 24 + j * (h - 30) / 3
        text(cr, x + w - 180, gy - 6, k.upper(), 8, DIM); graph(cr, x + w - 180, gy, 170, (h - 30) / 3 - 14, hist[k], col)
    art.bottom(cr, [f'[VIEW_{active + 1}/{len(views)}]', '[VANTA // GPU]', f'[NET: {ssid()}]', f'[VOL: {volume()}%]', ui['msg'][:30] or '[OK]'])


def draw():
    hits.clear(); cr = cairo.Context(surf); cr.set_source_rgb(*BG); cr.paint(); cr.scale(K, K)
    draw_greeter(cr) if GREETER else draw_desktop(cr)
    if ui['night']:   # night light: warm the whole frame (we draw every pixel, so no gamma API needed)
        cr.identity_matrix(); cr.set_operator(cairo.OPERATOR_MULTIPLY); cr.set_source_rgb(1, .86, .72); cr.paint()
    surf.flush()


def present():
    """Hand the frame to the compositor (it uploads it to the GPU). One frame in flight: wait for its ack."""
    if link['busy']: link['again'] = True; return
    FB[:len(buf)] = buf; send(t='frame'); link['busy'] = True
    faulthandler.cancel_dump_traceback_later()


def send(**msg):
    LINK.sendall(json.dumps(msg).encode() + b'\n')


def placement():
    """Which app window goes where: the active view's window fills the centre frame below its title bar."""
    v = views[active] if views else None
    if not isinstance(v, App) or ui['launcher'] or GREETER: return {'t': 'place', 'wins': [], 'focus': None}
    x, y, w, h = frames()[0]
    rect = [round(c * K) for c in (x + 1, y + 25, w - 2, h - 26)]
    return {'t': 'place', 'wins': [{'id': v.id, 'rect': rect}], 'focus': v.id if ui['appfocus'] else None}


def open_display():
    global LINK, FB, surf, buf, W, H, K
    W, H, pitch = (int(os.environ[k]) for k in ('VANTA_W', 'VANTA_H', 'VANTA_PITCH')); K = W / 1280
    LINK = socket.socket(fileno=int(os.environ['VANTA_LINK'])); LINK.setblocking(True)
    FB = mmap.mmap(int(os.environ['VANTA_FB']), pitch * H)
    buf = bytearray(pitch * H); surf = cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_RGB24, W, H, pitch)


link = dict(busy=False, again=False, inbox=b'', placed=None, held=None)


def on_message(m):
    """Everything the compositor tells us."""
    global active
    t = m['t']
    if t == 'ack':
        link['busy'] = False
        if link['again']: link['again'] = False; present()
        return False
    if t == 'key':
        key(m['name'], m['text'], set(m['mods']))
        link['held'] = (m['code'], time.monotonic() + .4, m) if m['repeat'] else None   # key repeat for the HUD
    elif t == 'keyup':
        if link['held'] and link['held'][0] == m['code']: link['held'] = None
    elif t == 'motion':
        ptr[:] = [m['x'], m['y']]
        if not drag: return False
        move_drag(ptr)
    elif t == 'button':
        ptr[:] = [m['x'], m['y']]
        if m['down'] and not start_drag(ptr): click(ptr)
        elif not m['down'] and drag: end_drag()
    elif t == 'win':                                     # a new app window: show it in the centre frame
        title = XNAMES.pop(0) if m['app'] == 'org.freedesktop.Xwayland' and XNAMES else m['title']
        views.append(App(m['id'], title, m['app'])); active = len(views) - 1
        ui.update(appfocus=True, launcher=False, msg='')
    elif t == 'gone':
        v = app_view(m['id'])
        if v: i = views.index(v); views.remove(v); active = max(0, min(active - (i < active), len(views) - 1))
    elif t == 'focus':                                   # the user clicked into an app window, or onto the HUD
        v = app_view(m['id']) if m['id'] else None
        if v: active = views.index(v)
        ui['appfocus'] = bool(v)
    return True


def read_link():
    data = LINK.recv(1 << 16)
    if not data: sys.exit(0)                             # compositor gone
    link['inbox'] += data; changed = False
    while b'\n' in link['inbox']:
        line, link['inbox'] = link['inbox'].split(b'\n', 1)
        changed |= on_message(json.loads(line))
    return changed


# ---------- input (sent by the compositor; nobody reads /dev/input directly) ----------
def type_into(f, name, text):
    if name == 'BackSpace': fields[f] = fields[f][:-1]
    elif text and text.isprintable(): fields[f] += text


def key(name, text, mods):
    global active
    if name in MEDIA: bg(MEDIA[name]); refresh('vol', 'bright'); return
    enter = name in ('Return', 'KP_Enter')
    if GREETER:
        if enter or name == 'Tab':
            if ui['focus'] == 'user': ui['focus'] = 'password'
            elif enter: login()
        else: type_into(ui['focus'] or 'password', name, text)
        return
    if 'Mod4' in mods:
        low = name.lower()
        if enter: open_term()
        elif name == 'space': ui.update(launcher=not ui['launcher'], focus='query', sel=0); fields['query'] = ''
        elif low == 'q': close_view()
        elif low == 'f': ui['focusmode'] = not ui['focusmode']; relayout()
        elif low == 'r': reset_layout()
        elif name in ('Tab', 'ISO_Left_Tab') and views: active = (active + 1) % len(views)
        elif low == 'e' and 'Shift' in mods: sys.exit(0)
        elif len(name) == 1 and name in '123456789' and int(name) <= len(views): active = int(name) - 1
        ui['appfocus'] = True                                # keys follow the view you switch to
        return
    if ui['launcher']:
        m = matches()
        if name == 'Escape': ui.update(launcher=False, focus=None)
        elif name == 'Down': ui['sel'] = min(ui['sel'] + 1, len(m) - 1)
        elif name == 'Up': ui['sel'] = max(ui['sel'] - 1, 0)
        elif enter and m: ui.update(launcher=False, focus=None); m[min(ui['sel'], len(m) - 1)][1]()
        else: type_into('query', name, text); ui['sel'] = 0
    elif ui['focus']:
        if enter or name == 'Escape': ui['focus'] = None
        else: type_into(ui['focus'], name, text)
    elif views and isinstance(views[active], Term):
        views[active].send(KEYS.get(name) or text.encode())      # xkb already turns Ctrl+C into \x03


def click(pos):
    mx, my = pos[0] / K, pos[1] / K
    if not GREETER: ui['focus'] = 'query' if ui['launcher'] else None
    for x, y, w, h, cb in reversed(hits):
        if x <= mx <= x + w and y <= my <= y + h: cb((mx - x) / max(w, 1)); return


# ---------- main loop ----------
open_display()
ptr = [W / 2, H / 2]
if GREETER:
    fields['user'] = next((u[0] for u in (p.split(':') for p in read('/etc/passwd').splitlines()) if len(u) > 6 and 1000 <= int(u[2]) < 60000
                           and not u[6].endswith(('nologin', 'false'))), '')   # first real person, not a service account
else:
    bg(HERE + '/fixes.sh'); open_term()
refresh(); sample()
ticks, dirty, tick_at = 0, True, time.monotonic() + 1
while True:
    terms = {v.fd: v for v in views if isinstance(v, Term)}
    wait = .02 if link['held'] else max(0, tick_at - time.monotonic())   # sleep until input, output or the next second
    for fd in select.select(list(terms) + [LINK.fileno(), WAKE_R], [], [], wait)[0]:
        if fd == WAKE_R: os.read(WAKE_R, 512); dirty = True
        elif fd == LINK.fileno(): dirty |= read_link()
        elif fd in terms:
            if not terms[fd].pump(): active = views.index(terms[fd]); close_view()
            dirty = True
    h = link['held']
    if h and time.monotonic() >= h[1]:                  # held key: repeat every 35 ms
        key(h[2]['name'], h[2]['text'], set(h[2]['mods'])); link['held'] = (h[0], time.monotonic() + .035, h[2]); dirty = True
    if time.monotonic() >= tick_at:                    # once a second: clock, graphs
        tick_at = time.monotonic() + 1; sample(); ticks += 1; dirty = True
        if ticks % 10 == 0 and not GREETER: refresh()
    if dirty:
        draw(); present(); dirty = False
        p = placement()
        if p != link['placed']: send(**p); link['placed'] = p
