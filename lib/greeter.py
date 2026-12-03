#!/usr/bin/env python3
"""vanta-greeter: login screen for greetd. Uses the same artwork as the bootloader and splash,
so power-on -> boot menu -> splash -> login -> desktop reads as one continuous picture."""
import os, sys, json, pwd, time, socket, struct
os.environ['GDK_SCALE'] = '2'
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import gi; gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib
import art

sock = socket.socket(socket.AF_UNIX); sock.connect(os.environ['GREETD_SOCK'])


def ipc(**req):
    """greetd protocol: native-endian u32 length + JSON, both ways."""
    b = json.dumps(req).encode(); sock.sendall(struct.pack('=I', len(b)) + b)
    n, data = struct.unpack('=I', sock.recv(4))[0], b''
    while len(data) < n: data += sock.recv(n - len(data))
    return json.loads(data)


def login(*_):
    r = ipc(type='create_session', username=user.get_text())
    while r.get('type') == 'auth_message':
        secret = r.get('auth_message_type') in ('secret', 'visible')
        r = ipc(type='post_auth_message_response', response=pw.get_text() if secret else None)
    if r.get('type') == 'success':
        ipc(type='start_session', cmd=['/usr/lib/vanta/session'], env=['XDG_SESSION_TYPE=x11', 'XDG_CURRENT_DESKTOP=Vanta'])
        Gtk.main_quit(); return
    ipc(type='cancel_session')
    msg.set_text((r.get('description') or 'access denied').upper()); pw.set_text(''); pw.grab_focus()


def draw(w, cr):
    art.boot_scene(cr, w.get_allocated_width(), w.get_allocated_height(), time.strftime('%Y.%m.%d // %H:%M:%S // AUTH_REQUIRED'))
    return False


css = Gtk.CssProvider(); css.load_from_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'style.css'))
Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
people = [p.pw_name for p in pwd.getpwall() if 1000 <= p.pw_uid < 60000]
user = Gtk.Entry(text=people[0] if people else '', placeholder_text='user')
pw = Gtk.Entry(visibility=False, placeholder_text='password'); msg = Gtk.Label(label='')
msg.get_style_context().add_class('amber'); pw.connect('activate', login); user.connect('activate', lambda *_: pw.grab_focus())
power = Gtk.Box(spacing=6)
for name, cmd in (('SUSPEND', 'suspend'), ('REBOOT', 'reboot'), ('POWER OFF', 'poweroff')):
    b = Gtk.Button(label=name); b.connect('clicked', lambda _, c=cmd: os.system(f'systemctl {c}')); power.pack_start(b, True, True, 0)
form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
for wdg in (user, pw, msg, power): form.pack_start(wdg, False, False, 0)
form.set_size_request(340, -1); form.set_halign(Gtk.Align.CENTER); form.set_valign(Gtk.Align.START); form.set_margin_top(470)

area = Gtk.DrawingArea(); area.connect('draw', draw)
over = Gtk.Overlay(); over.add(area); over.add_overlay(form)
win = Gtk.Window(); win.set_decorated(False); win.add(over)
scr = Gdk.Screen.get_default(); win.set_default_size(scr.get_width(), scr.get_height()); win.move(0, 0)
win.connect('destroy', Gtk.main_quit); win.show_all(); pw.grab_focus()
GLib.timeout_add(1000, lambda: area.queue_draw() or True)
Gtk.main()
