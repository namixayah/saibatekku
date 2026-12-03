#!/usr/bin/env python3
"""vanta-wm: tiny X11 window manager, used only inside the private Xwayland that xapp starts for an
X11-only app (VANTA_SINGLE=1: every window fills that X screen). xapp decides when X ends; this keeps
$XDG_RUNTIME_DIR/vanta-wins-N up to date with how many app windows are open.

Super+Enter terminal · Super+Space launcher · Super+A quick settings · Super+Q close
Super+F fullscreen · Super+Tab rotate frames · Super+1/2/3 workspaces · Super+Shift+E log out
"""
import os, sys, subprocess
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from Xlib import X, XK, Xatom, display, protocol
import art

d = display.Display(); d.set_error_handler(lambda *a: None)
root = d.screen().root; W, H = d.screen().width_in_pixels, d.screen().height_in_pixels
SINGLE = os.environ.get('VANTA_SINGLE') == '1'
SLOTS, BW, FOCUS, IDLE = ([(0, 0, W, H)] if SINGLE else art.slots(W, H)), (0 if SINGLE else 2), 0x4FD6F0, 0x16343D
atom = d.intern_atom
PROTOS, DELETE, WTYPE = atom('WM_PROTOCOLS'), atom('WM_DELETE_WINDOW'), atom('_NET_WM_WINDOW_TYPE')
DESKTOP = atom('_NET_WM_WINDOW_TYPE_DESKTOP')
FLOAT = {atom('_NET_WM_WINDOW_TYPE_' + t) for t in ('DIALOG', 'UTILITY', 'SPLASH', 'DOCK', 'MENU', 'POPUP_MENU', 'TOOLTIP', 'NOTIFICATION')}
WSFILE = os.path.join(os.environ.get('XDG_RUNTIME_DIR', '/tmp'), 'vanta-ws')
WINS = os.path.join(os.environ.get('XDG_RUNTIME_DIR', '/tmp'), 'vanta-wins-' + os.environ.get('DISPLAY', ':0').lstrip(':').split('.')[0])
ws, cur, full, focused, ignore = [[], [], []], 0, None, None, {}


def sh(cmd): subprocess.Popen(cmd, shell=True, start_new_session=True)


def kind(w):
    p = w.get_full_property(WTYPE, Xatom.ATOM); t = set(p.value) if p else set()
    return 'desktop' if DESKTOP in t else 'float' if t & FLOAT or w.get_wm_transient_for() else 'tile'


def place(w, x, y, ww, hh, bw, **kw):
    """Set a window's geometry AND tell it (ICCCM 4.1.5). If the size didn't change X sends nothing, and GTK apps
    such as Firefox wait for that reply before they paint: that was the black screen."""
    w.configure(x=x, y=y, width=ww, height=hh, border_width=bw, **kw)
    w.send_event(protocol.event.ConfigureNotify(window=w, event=w, x=x, y=y, width=ww, height=hh, border_width=bw,
                                                above_sibling=X.NONE, override=False), X.StructureNotifyMask)


def layout():
    for i, w in enumerate(ws[cur]):
        if w == full:
            place(w, 0, 0, W, H, 0, stack_mode=X.Above); continue
        x, y, ww, hh = SLOTS[i] if i < len(SLOTS) else SLOTS[0]   # extra windows stack in the centre
        place(w, x, y, ww - 2 * BW, hh - 2 * BW, BW)
    open(WINS, 'w').write(str(sum(map(len, ws))))
    d.flush()


def focus(w, raise_=False):
    global focused
    if focused and focused != w: focused.change_attributes(border_pixel=IDLE)
    focused = w; w.change_attributes(border_pixel=FOCUS)
    w.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
    if raise_: w.configure(stack_mode=X.Above)


def forget(w):
    global full, focused
    for lst in ws:
        if w in lst: lst.remove(w)
    full = None if full == w else full
    if focused == w:
        focused = None
        if ws[cur]: focus(ws[cur][0])
    layout()


def close(w):
    if DELETE in (w.get_wm_protocols() or []):
        w.send_event(protocol.event.ClientMessage(window=w, client_type=PROTOS, data=(32, [DELETE, X.CurrentTime, 0, 0, 0])))
    else:
        w.kill_client()


def toggle_full():
    global full
    full = None if full == focused else focused; layout()


def rotate():
    if ws[cur]: ws[cur].append(ws[cur].pop(0)); layout(); focus(ws[cur][0], True)


def switch(n):
    global cur, full
    if n == cur: return
    for w in ws[cur]: ignore[w.id] = ignore.get(w.id, 0) + 1; w.unmap()
    cur, full = n, None
    for w in ws[cur]: w.map()
    layout(); open(WSFILE, 'w').write(str(n))
    if ws[cur]: focus(ws[cur][0])


S, SH = X.Mod4Mask, X.Mod4Mask | X.ShiftMask
KEYS = {
    (S, 'Return'): lambda: sh('vanta-term'), (S, 'space'): lambda: sh('vanta-panel launcher'),
    (S, 'a'): lambda: sh('vanta-panel quick'), (S, 'q'): lambda: focused and close(focused),
    (S, 'f'): toggle_full, (S, 'Tab'): rotate, (SH, 'e'): lambda: sys.exit(0),
    (S, '1'): lambda: switch(0), (S, '2'): lambda: switch(1), (S, '3'): lambda: switch(2),
    (0, 'XF86AudioRaiseVolume'): lambda: sh('wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 5%+'),
    (0, 'XF86AudioLowerVolume'): lambda: sh('wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%-'),
    (0, 'XF86AudioMute'): lambda: sh('wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle'),
    (0, 'XF86AudioMicMute'): lambda: sh('wpctl set-mute @DEFAULT_AUDIO_SOURCE@ toggle'),
    (0, 'XF86MonBrightnessUp'): lambda: sh('brightnessctl -q set 5%+'),
    (0, 'XF86MonBrightnessDown'): lambda: sh('brightnessctl -q set 5%-'),
}
XK.load_keysym_group('xf86'); BIND = {}
for (mod, name), fn in KEYS.items():
    code = d.keysym_to_keycode(XK.string_to_keysym(name))
    if not code: continue
    BIND[(code, mod)] = fn
    for extra in (0, X.Mod2Mask, X.LockMask, X.Mod2Mask | X.LockMask):   # ignore NumLock / CapsLock
        root.grab_key(code, mod | extra, True, X.GrabModeAsync, X.GrabModeAsync)

root.change_attributes(event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
check = root.create_window(-1, -1, 1, 1, 0, X.CopyFromParent)          # EWMH: tell apps a window manager is running
for win in (root, check): win.change_property(atom('_NET_SUPPORTING_WM_CHECK'), Xatom.WINDOW, 32, [check.id])
check.change_property(atom('_NET_WM_NAME'), atom('UTF8_STRING'), 8, b'vanta-wm')
open(WINS, 'w').write('0')
open(WSFILE, 'w').write('0')
CW = (('x', X.CWX), ('y', X.CWY), ('width', X.CWWidth), ('height', X.CWHeight), ('border_width', X.CWBorderWidth))

while True:
    e = d.next_event()
    try:
        if e.type == X.MapRequest:
            w, k = e.window, kind(e.window)
            if k == 'desktop':
                w.configure(x=0, y=0, width=W, height=H, stack_mode=X.Below); w.map(); continue
            w.change_attributes(event_mask=X.EnterWindowMask, border_pixel=IDLE)
            if k == 'tile': ws[cur].insert(0, w); layout()
            w.map(); focus(w, True)
        elif e.type == X.ConfigureRequest:
            if e.window in ws[cur]: layout(); continue          # tiles keep their frame
            kw = {n: getattr(e, n) for n, bit in CW if e.value_mask & bit}
            if e.value_mask & X.CWStackMode: kw['stack_mode'] = e.stack_mode
            e.window.configure(**kw)
        elif e.type == X.EnterNotify:
            focus(e.window)
        elif e.type == X.UnmapNotify and ignore.get(e.window.id):
            ignore[e.window.id] -= 1
        elif e.type in (X.UnmapNotify, X.DestroyNotify):
            forget(e.window)
        elif e.type == X.KeyPress:
            fn = BIND.get((e.detail, e.state & (X.Mod4Mask | X.ShiftMask | X.ControlMask | X.Mod1Mask)))
            if fn: fn()
    except SystemExit:
        raise
    except Exception as err:
        print('vanta-wm:', err, file=sys.stderr)
