#!/usr/bin/env python3
"""vanta-panel: launcher, quick settings and every settings page in one small GTK app.

Usage: vanta-panel [launcher|quick|wifi|bluetooth|audio|display|power|artcraft|ucalgary]
Talks straight to the system services: NetworkManager (nmcli), BlueZ (bluetoothctl),
PipeWire (wpctl/pactl), brightnessctl, power-profiles-daemon, systemd.
"""
import os, sys, json, glob, shlex, threading, subprocess
import gi; gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, Gio, GLib

CFG = os.path.expanduser('~/.config/vanta'); os.makedirs(CFG, exist_ok=True)
CACHE = os.path.expanduser('~/.cache/vanta'); os.makedirs(CACHE, exist_ok=True)
q = shlex.quote


def run(cmd):
    try: return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=20).stdout
    except Exception: return ''


def bg(cmd): subprocess.Popen(cmd, shell=True, start_new_session=True)


def later(cmd, done=None):
    """Run a slow command off the UI thread, then call done(output)."""
    def work():
        o = run(cmd)
        if done: GLib.idle_add(lambda: done(o) and False)   # False = run once
    threading.Thread(target=work, daemon=True).start()


# ---------- tiny widget helpers ----------
def lbl(t, cls='lbl'):
    l = Gtk.Label(label=t, xalign=0); l.set_line_wrap(True); l.get_style_context().add_class(cls); return l


def btn(t, cb, *cls):
    b = Gtk.Button(label=t); b.connect('clicked', lambda *_: cb())
    for c in cls: b.get_style_context().add_class(c)
    return b


def box(*kids, v=True, sp=8, fill=False):
    b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if v else Gtk.Orientation.HORIZONTAL, spacing=sp)
    for k in kids: b.pack_start(k, fill, fill, 0)
    return b


def row(name, value='', *buttons):
    r = box(lbl(name, 'item'), v=False, sp=10); r.pack_start(lbl(value, 'val'), True, True, 0)
    for b in buttons: r.pack_end(b, False, False, 0)
    return r


def slider(name, value, setter):
    s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
    s.set_value(value); s.set_draw_value(False); s.connect('value-changed', lambda w: setter(int(w.get_value())))
    return box(lbl(f'{name} //'), s, sp=4)


def scroll(child):
    s = Gtk.ScrolledWindow(); s.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC); s.add(child); return s


# ---------- system reads / writes ----------
def brightness(): return int((run('brightnessctl -m').split(',') + ['', '', '', '50%'])[3].strip('%\n') or 50)
def set_brightness(v): bg(f'brightnessctl -q set {max(v, 5)}%')
def volume():
    v = run('wpctl get-volume @DEFAULT_AUDIO_SINK@').split(); return int(float(v[1]) * 100) if len(v) > 1 else 50
def set_volume(v): bg(f'wpctl set-volume @DEFAULT_AUDIO_SINK@ {v}%')
NIGHT = os.path.join(CACHE, 'night')
def night_on(): return os.path.exists(NIGHT)
def toggle_night():
    out = (run('xrandr --listactivemonitors').split() or ['eDP-1'])[-1]
    if night_on(): os.remove(NIGHT); bg(f'xrandr --output {out} --gamma 1:1:1')
    else: open(NIGHT, 'w').close(); bg(f'xrandr --output {out} --gamma 1:0.86:0.72')
def profile(): return run('powerprofilesctl get').strip() or 'balanced'
def battery(): return (glob.glob('/sys/class/power_supply/BAT*/capacity') and open(glob.glob('/sys/class/power_supply/BAT*/capacity')[0]).read().strip()) or '--'


# ---------- pages ----------
def launcher(p):
    entry = Gtk.SearchEntry(placeholder_text='apps · pages · commands'); lst = Gtk.ListBox()
    apps = sorted((a for a in Gio.AppInfo.get_all() if a.should_show()), key=lambda a: a.get_name().lower())
    pages = [(n.upper(), lambda n=n: p.page(n)) for n in ('artcraft', 'wifi', 'bluetooth', 'audio', 'display', 'power', 'ucalgary')]
    builtin = [('TERMINAL', lambda: bg('vanta-term'))] + pages

    def fill(*_):
        for c in lst.get_children(): lst.remove(c)
        t = entry.get_text().lower()
        items = [(n, f) for n, f in builtin if t in n.lower()] + [(a.get_name(), lambda a=a: a.launch([], None)) for a in apps if t in a.get_name().lower()]
        for n, f in items[:60]:
            r = Gtk.ListBoxRow(); r.add(lbl(n, 'item')); r.go = f; lst.add(r)
        lst.show_all(); lst.select_row(lst.get_row_at_index(0))

    def go(r):
        if r and r.go() != 'stay': Gtk.main_quit()
    entry.connect('search-changed', fill); entry.connect('activate', lambda *_: go(lst.get_selected_row()))
    lst.connect('row-activated', lambda _, r: go(r)); fill(); GLib.idle_add(entry.grab_focus)
    w = box(lbl('LAUNCH //'), entry, sp=10); w.pack_start(scroll(lst), True, True, 0); return w


def quick(p):
    wifi, bt = 'enabled' in run('nmcli radio wifi'), 'Powered: yes' in run('bluetoothctl show')
    g = Gtk.Grid(column_spacing=6, row_spacing=6, column_homogeneous=True)
    tiles = [('WIFI', wifi, lambda: run(f"nmcli radio wifi {'off' if wifi else 'on'}")),
             ('BLUETOOTH', bt, lambda: run(f"bluetoothctl power {'off' if bt else 'on'}")),
             ('NIGHT LIGHT', night_on(), toggle_night),
             ('POWER · ' + profile().upper(), False, lambda: run('powerprofilesctl set ' + {'balanced': 'performance', 'performance': 'power-saver'}.get(profile(), 'balanced')))]
    for i, (n, on, f) in enumerate(tiles):
        g.attach(btn(n, lambda f=f: (f(), p.refresh()), *(['on'] if on else [])), i % 2, i // 2, 1, 1)
    return box(lbl('SYS_CONTROL //'), g, slider('BRIGHTNESS', brightness(), set_brightness), slider('VOLUME', volume(), set_volume),
               lbl(f"BAT {battery()}%   ·   PROFILE {profile()}", 'val'),
               box(btn('SETTINGS', lambda: p.page('wifi')), btn('SUSPEND', lambda: bg('systemctl suspend')),
                   btn('REBOOT', lambda: bg('systemctl reboot')), btn('POWER OFF', lambda: bg('systemctl poweroff'), 'amber'), v=False, sp=6), sp=12)


def wifi(p):
    pw = Gtk.Entry(visibility=False, placeholder_text='password (only if the network needs one)')
    lst, seen = box(sp=4), set()
    for line in run('nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY dev wifi list').splitlines():
        use, ssid, sig, sec = (line.replace('\\:', '\x00').split(':') + [''] * 4)[:4]
        ssid = ssid.replace('\x00', ':')
        if not ssid or ssid in seen: continue
        seen.add(ssid)
        act = btn('DISCONNECT', lambda: later('nmcli dev disconnect wifi', lambda o: p.refresh())) if use == '*' else \
            btn('CONNECT', lambda s=ssid: later(f"nmcli dev wifi connect {q(s)}" + (f" password {q(pw.get_text())}" if pw.get_text() else ''), lambda o: (p.say(o), p.refresh())), 'on')
        lst.pack_start(row(('● ' if use == '*' else '  ') + ssid, f'{sig}%  {sec or "open"}', act), False, False, 0)
    w = box(box(lbl('WIFI //'), btn('RESCAN', lambda: later('nmcli dev wifi rescan; sleep 3', lambda o: p.refresh())), v=False), pw, sp=10)
    w.pack_start(scroll(lst), True, True, 0); return w


def bluetooth(p):
    def macs(cmd): return {l.split()[1]: ' '.join(l.split()[2:]) for l in run(cmd).splitlines() if l.startswith('Device')}
    conn, paired, every = macs('bluetoothctl devices Connected'), macs('bluetoothctl devices Paired'), macs('bluetoothctl devices')
    lst = box(sp=4)
    for mac, name in every.items():
        if mac in conn: b = btn('DISCONNECT', lambda m=mac: later(f'bluetoothctl disconnect {m}', lambda o: p.refresh()))
        elif mac in paired: b = btn('CONNECT', lambda m=mac: later(f'bluetoothctl connect {m}', lambda o: p.refresh()), 'on')
        else: b = btn('PAIR', lambda m=mac: later(f'bluetoothctl pair {m} && bluetoothctl trust {m} && bluetoothctl connect {m}', lambda o: p.refresh()), 'on')
        lst.pack_start(row(name, 'connected' if mac in conn else 'paired' if mac in paired else 'nearby', b), False, False, 0)
    w = box(box(lbl('BLUETOOTH //'), btn('SCAN 10s', lambda: (p.say('scanning…'), later('bluetoothctl --timeout 10 scan on', lambda o: p.refresh()))), v=False), sp=10)
    w.pack_start(scroll(lst), True, True, 0); return w


def audio(p):
    sinks = [l.split('\t') for l in run('pactl list short sinks').splitlines()]
    default = run('pactl get-default-sink').strip()
    lst = box(sp=4)
    for s in sinks:
        lst.pack_start(row(s[1].replace('alsa_output.', '')[:46], 'default' if s[1] == default else '',
                           btn('USE', lambda n=s[1]: (run(f'pactl set-default-sink {q(n)}'), p.refresh()))), False, False, 0)
    return box(lbl('AUDIO //'), slider('VOLUME', volume(), set_volume), lst,
               lbl('Intel Core Ultra Series 2 fixes (SoundWire speakers, SOF firmware, no idle pops):'),
               box(btn('APPLY FIXES', lambda: bg('vanta-term -e vanta-audio-fix sof'), 'on'), btn('LEGACY MODE', lambda: bg('vanta-term -e vanta-audio-fix legacy')),
                   btn('STATUS', lambda: bg('vanta-term -e vanta-audio-fix status')), btn('TEST SPEAKERS', lambda: bg('speaker-test -c2 -t wav -l1')), v=False, sp=6), sp=10)


def display(p):
    mode = next((l.split()[0] for l in run('xrandr').splitlines() if '*' in l), '2560x1600')
    return box(lbl('DISPLAY //'), row('Built-in panel', f'{mode} · 200% scale'), slider('BRIGHTNESS', brightness(), set_brightness),
               row('Night light', 'on' if night_on() else 'off', btn('TOGGLE', lambda: (toggle_night(), p.refresh()))), sp=10)


def power(p):
    cur = profile()
    return box(lbl('POWER //'), row('Battery', battery() + '%'),
               box(*[btn(n.upper(), lambda n=n: (run(f'powerprofilesctl set {n}'), p.refresh()), *(['on'] if n == cur else [])) for n in ('power-saver', 'balanced', 'performance')], v=False, sp=6), sp=10)


ART = os.path.join(CFG, 'artcraft.json')


def artcraft(p):
    """ArtCraft launcher: each app runs in its own memory-capped scope so one big canvas can't stall 16 GB."""
    apps = json.load(open(ART)) if os.path.exists(ART) else []
    def save(): json.dump(apps, open(ART, 'w'), indent=1); p.refresh()
    lst = box(sp=4)
    for a in apps:
        lst.pack_start(row(a['name'], f"cap {a.get('mem', '8G')}",
                           btn('REMOVE', lambda a=a: (apps.remove(a), save())),
                           btn('LAUNCH', lambda a=a: bg(f"systemd-run --user --scope -p MemoryMax={a.get('mem', '8G')} {a['exec']}"), 'amber')), False, False, 0)
    name, cmd, mem = Gtk.Entry(placeholder_text='name'), Gtk.Entry(placeholder_text='command'), Gtk.Entry(text='8G', width_chars=5)
    add = btn('ADD', lambda: name.get_text() and cmd.get_text() and (apps.append({'name': name.get_text(), 'exec': cmd.get_text(), 'mem': mem.get_text()}), save()), 'amber')
    return box(lbl('ARTCRAFT //', 'amber'), lst, box(name, cmd, mem, add, v=False, sp=6), sp=10)


def ucalgary(p):
    log = dict(l.split() for l in open(os.path.join(CACHE, 'fixes.log')) if len(l.split()) == 2) if os.path.exists(os.path.join(CACHE, 'fixes.log')) else {}
    off_file = os.path.join(CFG, 'fixes.disabled')
    off = set(open(off_file).read().split()) if os.path.exists(off_file) else set()
    def toggle(n): (off.discard if n in off else off.add)(n); open(off_file, 'w').write('\n'.join(off)); p.refresh()
    names = sorted({os.path.basename(f)[:-3] for f in glob.glob('/usr/share/vanta/fixes.d/*.sh') + glob.glob(CFG + '/fixes.d/*.sh')})
    lst = box(sp=4)
    for n in names:
        lst.pack_start(row(n, 'off' if n in off else log.get(n, 'not run'), btn('ENABLE' if n in off else 'DISABLE', lambda n=n: toggle(n))), False, False, 0)
    ucid = Gtk.Entry(text=open(CFG + '/ucid').read().strip() if os.path.exists(CFG + '/ucid') else '', placeholder_text='UCID / username for eduroam')
    return box(lbl('UCALGARY // corrections layer'), lst,
               box(ucid, btn('SAVE', lambda: (open(CFG + '/ucid', 'w').write(ucid.get_text()), p.say('saved'))), v=False, sp=6),
               btn('RUN FIXES NOW', lambda: later('/usr/lib/vanta/fixes.sh', lambda o: p.refresh()), 'on'),
               lbl(f'Add your own corrections as executable scripts in {CFG}/fixes.d/'), sp=10)


PAGES = dict(launcher=launcher, quick=quick, wifi=wifi, bluetooth=bluetooth, audio=audio, display=display, power=power, artcraft=artcraft, ucalgary=ucalgary)


class Panel(Gtk.Window):
    def __init__(self, page):
        super().__init__(title='vanta-panel'); self.set_type_hint(Gdk.WindowTypeHint.DIALOG); self.set_decorated(False)
        self.set_default_size(720, 540); self.set_position(Gtk.WindowPosition.CENTER)
        self.stack, self.msg = Gtk.Stack(), lbl('', 'val')
        nav = box(*[btn(n.upper(), lambda n=n: self.page(n), 'nav') for n in PAGES], sp=2)
        main = box(self.stack, self.msg, sp=8); main.set_child_packing(self.stack, True, True, 0, Gtk.PackType.START)
        outer = box(nav, v=False, sp=18); outer.pack_start(main, True, True, 0); outer.get_style_context().add_class('frame')
        self.add(outer)
        self.connect('key-press-event', lambda w, e: e.keyval == Gdk.KEY_Escape and Gtk.main_quit())
        if page in ('launcher', 'quick'): self.connect('focus-out-event', lambda *_: Gtk.main_quit())
        self.connect('destroy', Gtk.main_quit); self.page(page); self.show_all()

    def page(self, name):
        self.cur = name; old = self.stack.get_child_by_name(name)
        if old: old.destroy()
        w = PAGES[name](self); self.stack.add_named(w, name); w.show_all(); self.stack.set_visible_child_name(name)
        return 'stay'

    def refresh(self): self.page(self.cur)
    def say(self, t): self.msg.set_text(t.strip()[:120])


css = Gtk.CssProvider(); css.load_from_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'style.css'))
Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
Panel(sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in PAGES else 'launcher')
Gtk.main()
