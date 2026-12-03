"""Secure screen + input for vanta-shell: the display, keyboard and touchpad all come from logind.

Why: putting a user in the `input` group lets every program they run open the keyboard and log
keystrokes. Instead Vanta becomes the *controller* of its login session and asks logind for each
device (TakeDevice). logind only hands those fds to the controller of the session that is active
on the seat, and revokes them the moment it stops being active (lock, user switch). Nothing else
you run can read the keyboard. libinput turns the raw devices into events; xkbcommon applies the
keyboard layout (XKB_DEFAULT_LAYOUT etc., default "us").

The screen is taken the same way: logind opens the GPU (/dev/dri/card*) and makes us DRM master only
while our session is active. We draw into two plain CPU framebuffers ("dumb buffers") and flip
between them. No SDL, no EGL, no X11, no Wayland: nothing between the kernel and Vanta.
"""
import os, glob, mmap, time, ctypes as ct
import dbus

vp, u32, i32 = ct.c_void_p, ct.c_uint32, ct.c_int
LI, UDEV, XKB, DRM = (ct.CDLL(n) for n in ('libinput.so.10', 'libudev.so.1', 'libxkbcommon.so.0', 'libdrm.so.2'))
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
kb_count = fn(LI, 'libinput_event_keyboard_get_seat_key_count', u32, vp)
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


class Mode(ct.Structure):
    _fields_ = [('clock', u32)] + [(n, ct.c_uint16) for n in 'hd hss hse ht hsk vd vss vse vt vsc'.split()] + \
               [('vrefresh', u32), ('flags', u32), ('type', u32), ('name', ct.c_char * 32)]


class Res(ct.Structure):
    _fields_ = [(n, t) for k in ('fbs', 'crtcs', 'connectors', 'encoders') for n, t in (('n_' + k, i32), (k, ct.POINTER(u32)))]


class Conn(ct.Structure):
    _fields_ = [('id', u32), ('encoder_id', u32), ('type', u32), ('type_id', u32), ('connection', i32), ('mm_w', u32), ('mm_h', u32),
                ('subpixel', i32), ('n_modes', i32), ('modes', ct.POINTER(Mode)), ('n_props', i32), ('props', vp), ('values', vp),
                ('n_encoders', i32), ('encoders', ct.POINTER(u32))]


class Enc(ct.Structure):
    _fields_ = [('id', u32), ('type', u32), ('crtc_id', u32), ('possible_crtcs', u32), ('possible_clones', u32)]


get_res, get_conn = fn(DRM, 'drmModeGetResources', ct.POINTER(Res), i32), fn(DRM, 'drmModeGetConnector', ct.POINTER(Conn), i32, u32)
get_enc = fn(DRM, 'drmModeGetEncoder', ct.POINTER(Enc), i32, u32)
free_res, free_conn, free_enc = (fn(DRM, n, None, vp) for n in ('drmModeFreeResources', 'drmModeFreeConnector', 'drmModeFreeEncoder'))
P32, P64 = ct.POINTER(u32), ct.POINTER(ct.c_uint64)
create_dumb = fn(DRM, 'drmModeCreateDumbBuffer', i32, i32, u32, u32, u32, u32, P32, P32, P64)
map_dumb, destroy_dumb = fn(DRM, 'drmModeMapDumbBuffer', i32, i32, u32, P64), fn(DRM, 'drmModeDestroyDumbBuffer', i32, i32, u32)
add_fb = fn(DRM, 'drmModeAddFB', i32, i32, u32, u32, ct.c_uint8, ct.c_uint8, u32, u32, P32)
rm_fb = fn(DRM, 'drmModeRmFB', i32, i32, u32)
set_crtc = fn(DRM, 'drmModeSetCrtc', i32, i32, u32, u32, u32, u32, P32, i32, ct.POINTER(Mode))

DEVICE_ADDED, KEY, MOTION, BUTTON = 1, 300, 400, 402
BTN_LEFT, MODS_EFFECTIVE = 0x110, 1 << 3


class Seat:
    def __init__(self):
        bus = dbus.SystemBus()
        obj = bus.get_object('org.freedesktop.login1', '/org/freedesktop/login1/session/auto')
        self.session = dbus.Interface(obj, 'org.freedesktop.login1.Session')
        self.props = dbus.Interface(obj, 'org.freedesktop.DBus.Properties')
        self.fds, self.held, self.active, self.down = {}, None, True, set()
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

    def switch_vt(self, n):
        """Ctrl+Alt+Fn. While Vanta controls the session the kernel ignores those keys, so logind switches for us."""
        try: dbus.Interface(dbus.SystemBus().get_object('org.freedesktop.login1', '/org/freedesktop/login1/seat/auto'), 'org.freedesktop.login1.Seat').SwitchTo(dbus.UInt32(n))
        except Exception: pass

    def _key(self, code):
        buf = ct.create_string_buffer(64)
        xkb_name(xkb_sym(self.xs, code), buf, 64); name = buf.value.decode()
        xkb_utf8(self.xs, code, buf, 64); text = buf.value.decode(errors='ignore')
        mods = {m for m in ('Shift', 'Control', 'Mod1', 'Mod4') if xkb_mod(self.xs, m.encode(), MODS_EFFECTIVE) > 0}
        return ('key', name, text, mods)

    def _press(self, code, down, count, out):
        """One physical key change. The same key can arrive from two devices (laptop keyboard + a firmware or
        virtual keyboard): only the first press and the last release on the whole seat count, like any compositor."""
        if down:
            if count != 1 or code in self.down: return                        # duplicate press
            self.down.add(code); out.append(self._key(code))
            self.held = (code, time.monotonic() + .4) if xkb_repeats(self.keymap, code) else None
        else:
            if count != 0 or code not in self.down: return                    # duplicate / stray release
            self.down.discard(code)
            if self.held and self.held[0] == code: self.held = None
        xkb_update(self.xs, code, 1 if down else 0)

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
                k = ev_kb(ev); self._press(kb_key(k) + 8, kb_state(k) == 1, kb_count(k), out)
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
        xkb_state_free(self.xs); self.xs, self.held, self.down = xkb_state_new(self.keymap), None, set()

    def check(self):
        """Call about once a second: reopen devices when our session becomes active again."""
        try: active = bool(self.props.Get('org.freedesktop.login1.Session', 'Active'))
        except Exception: return
        back = active and not self.active
        if back: li_suspend(self.li); li_resume(self.li); self._fresh_state()
        self.active = active
        return back                                                           # True: redraw (and re-show) the screen

    def release(self):
        """Hand input to another program (the temporary X server for an outside app)."""
        li_suspend(self.li); self._fresh_state()
        try: self.session.ReleaseControl()
        except Exception: pass

    def take(self):
        self.session.TakeControl(False); li_resume(self.li); self._fresh_state()


class Display:
    """The panel, opened through logind. buf[i] are two mapped framebuffers (XRGB8888, `pitch` bytes per row)."""

    def __init__(self, seat):
        self.seat = seat
        for path in sorted(glob.glob('/dev/dri/card*')):
            fd = seat._open(path.encode(), os.O_RDWR, None)
            if fd < 0: continue
            try:
                if self._setup(fd): return
            except Exception: pass
            seat._close(fd, None)
        raise RuntimeError('no connected display: is the GPU driver (xe/i915) loaded?')

    def _setup(self, fd):
        res = get_res(fd)
        if not res: return False
        r = res.contents
        for c in (get_conn(fd, r.connectors[i]) for i in range(r.n_connectors)):
            if not c: continue
            cc = c.contents
            if cc.connection == 1 and cc.n_modes:                            # 1 = connected
                modes = [cc.modes[i] for i in range(cc.n_modes)]
                self.mode = Mode.from_buffer_copy(next((m for m in modes if m.type & 8), modes[0]))   # 8 = preferred
                self.conn, crtc = u32(cc.id), 0
                if cc.encoder_id:
                    e = get_enc(fd, cc.encoder_id); crtc = e.contents.crtc_id; free_enc(e)
                for j in range(cc.n_encoders):
                    if crtc: break
                    e = get_enc(fd, cc.encoders[j]); pc = e.contents.possible_crtcs; free_enc(e)
                    crtc = next((r.crtcs[k] for k in range(r.n_crtcs) if pc & (1 << k)), 0)
                free_conn(c)
                if crtc: break
            else: free_conn(c)
        else:
            free_res(res); return False
        free_res(res)
        self.fd, self.crtc, self.W, self.H = fd, crtc, self.mode.hd, self.mode.vd
        self.bufs, self.buf, self.cur = [], [], 0
        for _ in range(2):
            h, pitch, size, off, fb = u32(), u32(), ct.c_uint64(), ct.c_uint64(), u32()
            if create_dumb(fd, self.W, self.H, 32, 0, h, pitch, size) or map_dumb(fd, h.value, off) or \
               add_fb(fd, self.W, self.H, 24, 32, pitch.value, h.value, fb):
                raise RuntimeError('could not allocate a framebuffer')
            self.pitch = pitch.value
            self.bufs.append((h.value, fb.value)); self.buf.append(mmap.mmap(fd, size.value, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=off.value))
        return True

    def back(self): return self.buf[1 - self.cur]

    def flip(self):
        """Show the back buffer. Fails harmlessly while our session isn't active (logind took DRM master)."""
        self.cur = 1 - self.cur
        set_crtc(self.fd, self.crtc, self.bufs[self.cur][1], 0, 0, ct.byref(self.conn), 1, ct.byref(self.mode))

    def close(self):
        for m in self.buf: m.close()
        for h, fb in self.bufs: rm_fb(self.fd, fb); destroy_dumb(self.fd, h)
        self.seat._close(self.fd, None)
