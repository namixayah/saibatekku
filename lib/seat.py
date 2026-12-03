"""Secure input for vanta-shell: keyboard and touchpad come from logind, never straight from /dev/input.

Why: putting a user in the `input` group lets every program they run open the keyboard and log
keystrokes. Instead Vanta becomes the *controller* of its login session and asks logind for each
device (TakeDevice). logind only hands those fds to the controller of the session that is active
on the seat, and revokes them the moment it stops being active (lock, user switch). Nothing else
you run can read the keyboard. libinput turns the raw devices into events; xkbcommon applies the
keyboard layout (XKB_DEFAULT_LAYOUT etc., default "us").
"""
import os, time, ctypes as ct
import dbus

vp, u32, i32 = ct.c_void_p, ct.c_uint32, ct.c_int
LI, UDEV, XKB = ct.CDLL('libinput.so.10'), ct.CDLL('libudev.so.1'), ct.CDLL('libxkbcommon.so.0')
OPEN = ct.CFUNCTYPE(i32, ct.c_char_p, i32, vp)
CLOSE = ct.CFUNCTYPE(None, i32, vp)


class Interface(ct.Structure):
    _fields_ = [('open_restricted', OPEN), ('close_restricted', CLOSE)]


def fn(lib, name, res, *args):
    f = getattr(lib, name); f.restype, f.argtypes = res, list(args); return f


udev_new = fn(UDEV, 'udev_new', vp)
li_create = fn(LI, 'libinput_udev_create_context', vp, ct.POINTER(Interface), vp, vp)
li_seat = fn(LI, 'libinput_udev_assign_seat', i32, vp, ct.c_char_p)
li_fd, li_dispatch = fn(LI, 'libinput_get_fd', i32, vp), fn(LI, 'libinput_dispatch', i32, vp)
li_suspend, li_resume = fn(LI, 'libinput_suspend', None, vp), fn(LI, 'libinput_resume', i32, vp)
ev_next, ev_type, ev_free = fn(LI, 'libinput_get_event', vp, vp), fn(LI, 'libinput_event_get_type', i32, vp), fn(LI, 'libinput_event_destroy', None, vp)
ev_device = fn(LI, 'libinput_event_get_device', vp, vp)
ev_kb, ev_ptr = fn(LI, 'libinput_event_get_keyboard_event', vp, vp), fn(LI, 'libinput_event_get_pointer_event', vp, vp)
kb_key, kb_state = fn(LI, 'libinput_event_keyboard_get_key', u32, vp), fn(LI, 'libinput_event_keyboard_get_key_state', i32, vp)
p_dx, p_dy = fn(LI, 'libinput_event_pointer_get_dx', ct.c_double, vp), fn(LI, 'libinput_event_pointer_get_dy', ct.c_double, vp)
p_button, p_bstate = fn(LI, 'libinput_event_pointer_get_button', u32, vp), fn(LI, 'libinput_event_pointer_get_button_state', i32, vp)
cfg_tap = fn(LI, 'libinput_device_config_tap_set_enabled', i32, vp, i32)
cfg_natural = fn(LI, 'libinput_device_config_scroll_set_natural_scroll_enabled', i32, vp, i32)
cfg_dwt = fn(LI, 'libinput_device_config_dwt_set_enabled', i32, vp, i32)
xkb_ctx = fn(XKB, 'xkb_context_new', vp, i32)
xkb_keymap = fn(XKB, 'xkb_keymap_new_from_names', vp, vp, vp, i32)
xkb_state_new, xkb_state_free = fn(XKB, 'xkb_state_new', vp, vp), fn(XKB, 'xkb_state_unref', None, vp)
xkb_update = fn(XKB, 'xkb_state_update_key', i32, vp, u32, i32)
xkb_sym = fn(XKB, 'xkb_state_key_get_one_sym', u32, vp, u32)
xkb_utf8 = fn(XKB, 'xkb_state_key_get_utf8', i32, vp, u32, ct.c_char_p, ct.c_size_t)
xkb_name = fn(XKB, 'xkb_keysym_get_name', i32, u32, ct.c_char_p, ct.c_size_t)
xkb_mod = fn(XKB, 'xkb_state_mod_name_is_active', i32, vp, ct.c_char_p, i32)
xkb_repeats = fn(XKB, 'xkb_keymap_key_repeats', i32, vp, u32)

DEVICE_ADDED, KEY, MOTION, BUTTON = 1, 300, 400, 402
BTN_LEFT, MODS_EFFECTIVE = 0x110, 1 << 3


class Seat:
    def __init__(self):
        bus = dbus.SystemBus()
        obj = bus.get_object('org.freedesktop.login1', '/org/freedesktop/login1/session/auto')
        self.session = dbus.Interface(obj, 'org.freedesktop.login1.Session')
        self.props = dbus.Interface(obj, 'org.freedesktop.DBus.Properties')
        self.fds, self.held, self.active = {}, None, True
        self.iface = Interface(OPEN(self._open), CLOSE(self._close))      # keep references alive
        self.session.TakeControl(False)
        self.li = li_create(ct.byref(self.iface), None, udev_new())
        li_seat(self.li, os.environ.get('XDG_SEAT', 'seat0').encode())
        self.keymap = xkb_keymap(xkb_ctx(0), None, 0)
        self.xs = xkb_state_new(self.keymap)

    # libinput asks to open a device -> logind opens it for us (only while our session is active)
    def _open(self, path, flags, _):
        try:
            rdev = os.stat(path).st_rdev
            fd = self.session.TakeDevice(dbus.UInt32(os.major(rdev)), dbus.UInt32(os.minor(rdev)))[0].take()
            os.set_blocking(fd, False); self.fds[fd] = rdev; return fd
        except Exception:
            return -13                                                       # -EACCES

    def _close(self, fd, _):
        rdev = self.fds.pop(fd, None)
        os.close(fd)
        if rdev is not None:
            try: self.session.ReleaseDevice(dbus.UInt32(os.major(rdev)), dbus.UInt32(os.minor(rdev)))
            except Exception: pass

    def fileno(self): return li_fd(self.li)

    def _key(self, code):
        buf = ct.create_string_buffer(64)
        xkb_name(xkb_sym(self.xs, code), buf, 64); name = buf.value.decode()
        xkb_utf8(self.xs, code, buf, 64); text = buf.value.decode(errors='ignore')
        mods = {m for m in ('Shift', 'Control', 'Mod1', 'Mod4') if xkb_mod(self.xs, m.encode(), MODS_EFFECTIVE) > 0}
        return ('key', name, text, mods)

    def events(self):
        """Drain pending input: ('key', name, text, mods) / ('motion', dx, dy) / ('button', down)."""
        out = []; li_dispatch(self.li)
        while True:
            ev = ev_next(self.li)
            if not ev: break
            t = ev_type(ev)
            if t == DEVICE_ADDED:
                d = ev_device(ev); cfg_tap(d, 1); cfg_natural(d, 1); cfg_dwt(d, 1)
            elif t == KEY:
                k = ev_kb(ev); code, down = kb_key(k) + 8, kb_state(k) == 1
                if down:
                    out.append(self._key(code))
                    self.held = (code, time.monotonic() + .4) if xkb_repeats(self.keymap, code) else None
                elif self.held and self.held[0] == code:
                    self.held = None
                xkb_update(self.xs, code, 1 if down else 0)
            elif t == MOTION:
                p = ev_ptr(ev); out.append(('motion', p_dx(p), p_dy(p)))
            elif t == BUTTON:
                p = ev_ptr(ev)
                if p_button(p) == BTN_LEFT: out.append(('button', p_bstate(p) == 1))
            ev_free(ev)
        if self.held and time.monotonic() >= self.held[1]:                    # key repeat: 400 ms, then 35 ms
            out.append(self._key(self.held[0])); self.held = (self.held[0], time.monotonic() + .035)
        return out

    def _fresh_state(self):
        xkb_state_free(self.xs); self.xs, self.held = xkb_state_new(self.keymap), None

    def check(self):
        """Call about once a second: reopen devices when our session becomes active again."""
        try: active = bool(self.props.Get('org.freedesktop.login1.Session', 'Active'))
        except Exception: return
        if active and not self.active: li_suspend(self.li); li_resume(self.li); self._fresh_state()
        self.active = active

    def release(self):
        """Hand input to another program (the temporary X server for an outside app)."""
        li_suspend(self.li); self._fresh_state()
        try: self.session.ReleaseControl()
        except Exception: pass

    def take(self):
        self.session.TakeControl(False); li_resume(self.li); self._fresh_state()
