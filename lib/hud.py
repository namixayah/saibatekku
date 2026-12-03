#!/usr/bin/env python3
"""vanta-hud: the desktop layer. Draws the HUD behind all windows, with live system data.

Click the emblem for the launcher, the top-right frame for quick settings.
"""
import os, sys, glob, time, subprocess, collections
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import gi; gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib
import art
from art import C, A, DIM, text, stroke

S = art.slots(1280, 800)
hist = {k: collections.deque([0.0] * 60, 60) for k in ('cpu', 'mem', 'gpu')}
st = dict(cpu=0.0, mem=0.0, memt=16.0, gpu=0.0, bat='--', wifi='--', bt='0', vol='--', log=[], tree=[], ws='1')
prev = [0, 0]


def read(p, default=''):
    try: return open(p).read().strip()
    except OSError: return default


def out(cmd):
    try: return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=3).stdout
    except Exception: return ''


def fast():
    f = list(map(int, read('/proc/stat').split('\n')[0].split()[1:]))
    tot, idle = sum(f), f[3] + f[4]
    st['cpu'] = 100 * (1 - (idle - prev[1]) / max(1, tot - prev[0])); prev[:] = [tot, idle]
    m = {l.split(':')[0]: int(l.split()[1]) for l in read('/proc/meminfo').splitlines()}
    st['memt'], st['mem'] = m['MemTotal'] / 1048576, (m['MemTotal'] - m['MemAvailable']) / 1048576
    st['bat'] = read((glob.glob('/sys/class/power_supply/BAT*/capacity') + ['/x'])[0], '--')
    g = glob.glob('/sys/class/drm/card*/device/tile0/gt0/freq0/act_freq')   # xe driver: Arc on Core Ultra Series 2
    if g: st['gpu'] = 100 * int(read(g[0], '0')) / max(1, int(read(g[0].replace('act_freq', 'max_freq'), '1')))
    st['ws'] = str(int(read(os.path.join(os.environ.get('XDG_RUNTIME_DIR', '/tmp'), 'vanta-ws'), '0')) + 1)
    for k, v in (('cpu', st['cpu']), ('mem', 100 * st['mem'] / st['memt']), ('gpu', st['gpu'])): hist[k].append(v)
    area.queue_draw(); return True


def slow():
    st['wifi'] = next((l[4:] for l in out('nmcli -t -f ACTIVE,SSID dev wifi').splitlines() if l.startswith('yes:')), 'OFFLINE')
    st['bt'] = str(len(out('bluetoothctl devices Connected').splitlines()))
    v = out('wpctl get-volume @DEFAULT_AUDIO_SINK@').split()
    st['vol'] = (f'{float(v[1]) * 100:.0f}%' if len(v) > 1 else '--') + (' MUTE' if '[MUTED]' in v else '')
    st['log'] = out('journalctl -b -n 15 -o cat --no-pager').splitlines()[-15:]
    home = os.path.expanduser('~'); tree = []
    for n in sorted(os.listdir(home)):
        if n.startswith('.'): continue
        p = os.path.join(home, n); tree.append(('▾ ' if os.path.isdir(p) else '  ') + n)
        if os.path.isdir(p):
            try: tree += ['    ' + c for c in sorted(os.listdir(p)) if not c.startswith('.')][:4]
            except OSError: pass
    st['tree'] = tree[:27]; return True


def graph(cr, x, y, w, h, data, col):
    cr.move_to(x, y + h)
    for i, v in enumerate(data): cr.line_to(x + i * w / 59, y + h - h * min(v, 100) / 100)
    stroke(cr, col, .9)


def draw(widget, cr):
    k = widget.get_allocated_width() / 1280
    cr.set_source_rgb(*art.BG); cr.paint(); cr.scale(k, k)
    art.ruler(cr, time.strftime('%Y.%m.%d // %H:%M:%S') + f" // CORE_{st['cpu']:.1f}% // MEM_{st['mem']:.1f}/{st['memt']:.0f}GB // BAT_{st['bat']}%")
    art.platform(cr, 110, 92, 46); art.orbit(cr, 1180, 84)
    cr.move_to(22, 282); cr.line_to(22, 762); stroke(cr, C, .5)          # file tree + tick rail
    for i, line in enumerate(st['tree']):
        cr.move_to(16 if i % 4 else 12, 282 + i * 17.7); cr.line_to(22, 282 + i * 17.7); stroke(cr, C, .5)
        text(cr, 44, 294 + i * 17.7, line, 10.5, A if line.startswith('▾') else DIM)
    art.connectors(cr, S)
    for i, (x, y, w, h) in enumerate(S): art.brackets(cr, x - 4, y - 4, w + 8, h + 8, A if i == 1 else C)
    x, y, w, h = S[0]                                                     # centre frame, shown while empty
    for j, s in enumerate(('SUPER+ENTER  terminal', 'SUPER+SPACE  launch', 'SUPER+A      quick settings', 'SUPER+TAB    rotate frames')):
        text(cr, x + w / 2, y + h / 2 - 30 + j * 20, s, 11, DIM, .5, .7)
    x, y, w, h = S[1]                                                     # status card
    text(cr, x + 16, y + 28, 'SYS_STATUS //', 9, A)
    for j, (n, v) in enumerate((('WIFI', st['wifi']), ('BLUETOOTH', st['bt'] + ' linked'), ('VOLUME', st['vol']),
                                ('BATTERY', st['bat'] + '%'), ('MEMORY', f"{st['mem']:.1f} / {st['memt']:.0f} GB"), ('ARC GPU', f"{st['gpu']:.0f}%"))):
        text(cr, x + 16, y + 60 + j * 28, n, 10, DIM); text(cr, x + w - 16, y + 60 + j * 28, v, 11, C, 1)
    x, y, w, h = S[2]                                                     # log stream + graphs
    for j, line in enumerate(st['log']):
        text(cr, x + 10, y + 18 + j * 15, line[:40], 8.5, DIM, 0, .85)
    for j, (key, col) in enumerate((('cpu', A), ('mem', C), ('gpu', C))):
        gy = y + 24 + j * (h - 30) / 3
        text(cr, x + w - 180, gy - 6, key.upper(), 8, DIM); graph(cr, x + w - 180, gy, 170, (h - 30) / 3 - 14, hist[key], col)
    art.bottom(cr, [f"[WS_{st['ws']}]", '[VANTA_SHELL]', f"[NET: {st['wifi']}]", f"[BT: {st['bt']}]", f"[VOL: {st['vol']}]"])


def click(widget, e):
    k = widget.get_allocated_width() / 1280; x, y = e.x / k, e.y / k
    x1, y1, w1, h1 = S[1]
    if x < 260 and y < 240: subprocess.Popen(['vanta-panel', 'launcher'])
    elif x1 <= x <= x1 + w1 and y1 <= y <= y1 + h1: subprocess.Popen(['vanta-panel', 'quick'])


win = Gtk.Window(); win.set_type_hint(Gdk.WindowTypeHint.DESKTOP); win.set_decorated(False)
scr = Gdk.Screen.get_default(); win.set_default_size(scr.get_width(), scr.get_height()); win.move(0, 0)
area = Gtk.DrawingArea(); area.connect('draw', draw)
area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK); area.connect('button-press-event', click)
win.add(area); win.connect('destroy', Gtk.main_quit); win.show_all()
slow(); fast(); GLib.timeout_add(1000, fast); GLib.timeout_add(10000, slow)
Gtk.main()
