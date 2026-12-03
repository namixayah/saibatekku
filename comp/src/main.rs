//! vanta: the Vanta compositor.
//!
//! Owns the GPU, the screen, the keyboard/touchpad and every app window (Wayland, so Firefox, GTK, Qt,
//! SDL and Electron apps open *inside* Vanta's frames). The interface itself is drawn by the Python HUD
//! (shell.py), which renders into shared memory; we upload it as a GPU texture and composite the app
//! windows and the pointer on top. The two talk over a socket, one JSON object per line:
//!
//!   HUD -> us : {"t":"frame"}  {"t":"place","wins":[{"id":1,"rect":[x,y,w,h]}],"focus":1}  {"t":"close","id":1}
//!   us -> HUD : {"t":"ack"}  {"t":"key",...}  {"t":"keyup","code":38}  {"t":"motion","x":..,"y":..}
//!               {"t":"button","down":true,"x":..,"y":..}  {"t":"win","id":1,"title":..,"app":..}
//!               {"t":"gone","id":1}  {"t":"focus","id":1|null}
//! Rects and pointer positions are in physical pixels.

mod nested;
mod udev;

use std::{
    collections::HashSet,
    io::{Read, Write},
    os::{fd::AsRawFd, unix::{net::UnixStream, process::CommandExt}},
    process::{Child, Command},
    sync::Arc,
    time::Instant,
};

use serde_json::{json, Value};
use smithay::{
    backend::{
        allocator::Fourcc,
        input::{
            AbsolutePositionEvent, Axis, AxisSource, ButtonState, Event, InputBackend, InputEvent,
            KeyState, KeyboardKeyEvent, PointerAxisEvent, PointerButtonEvent, PointerMotionEvent,
        },
        renderer::{
            element::{
                memory::{MemoryRenderBuffer, MemoryRenderBufferRenderElement},
                render_elements,
                surface::{render_elements_from_surface_tree, WaylandSurfaceRenderElement},
                Kind,
            },
            gles::GlesRenderer,
            utils::on_commit_buffer_handler,
        },
    },
    delegate_compositor, delegate_data_device, delegate_output, delegate_seat, delegate_shm,
    delegate_xdg_decoration, delegate_xdg_shell,
    desktop::{
        space::{space_render_elements, SpaceRenderElements},
        PopupKind, PopupManager, Space, Window, WindowSurfaceType,
    },
    input::{
        keyboard::{xkb, FilterResult},
        pointer::{AxisFrame, ButtonEvent, CursorImageStatus, MotionEvent},
        Seat, SeatHandler, SeatState,
    },
    output::{Output, Scale},
    reexports::{
        calloop::{generic::Generic, EventLoop, Interest, LoopHandle, LoopSignal, Mode, PostAction},
        wayland_protocols::xdg::{decoration::zv1::server::zxdg_toplevel_decoration_v1, shell::server::xdg_toplevel},
        wayland_server::{
            backend::{ClientData, ClientId, DisconnectReason},
            protocol::{wl_buffer, wl_seat, wl_surface::WlSurface},
            Client, Display, DisplayHandle, Resource,
        },
    },
    utils::{IsAlive, Logical, Point, Rectangle, Serial, Transform, SERIAL_COUNTER},
    wayland::{
        buffer::BufferHandler,
        compositor::{get_parent, is_sync_subsurface, with_states, CompositorClientState, CompositorHandler, CompositorState},
        output::{OutputHandler, OutputManagerState},
        selection::{
            data_device::{set_data_device_focus, ClientDndGrabHandler, DataDeviceHandler, DataDeviceState, ServerDndGrabHandler},
            SelectionHandler,
        },
        shell::xdg::{
            decoration::{XdgDecorationHandler, XdgDecorationState},
            PopupSurface, PositionerState, ToplevelSurface, XdgShellHandler, XdgShellState, XdgToplevelSurfaceData,
        },
        shm::{ShmHandler, ShmState},
        socket::ListeningSocketSource,
    },
};

render_elements! {
    pub Elem<=GlesRenderer>;
    Space=SpaceRenderElements<GlesRenderer, WaylandSurfaceRenderElement<GlesRenderer>>,
    Surface=WaylandSurfaceRenderElement<GlesRenderer>,
    Memory=MemoryRenderBufferRenderElement<GlesRenderer>,
}

/// The HUD process and the frame it shares with us.
pub struct Hud {
    stream: UnixStream,
    inbox: Vec<u8>,
    fb: memmap2::MmapMut,
    buffer: MemoryRenderBuffer,
    child: Child,
}

pub struct Vanta {
    pub dh: DisplayHandle,
    pub handle: LoopHandle<'static, Vanta>,
    pub signal: LoopSignal,
    pub start: Instant,
    pub socket: String,
    compositor_state: CompositorState,
    xdg_shell_state: XdgShellState,
    _xdg_decoration_state: XdgDecorationState,
    shm_state: ShmState,
    _output_manager: OutputManagerState,
    seat_state: SeatState<Vanta>,
    data_device_state: DataDeviceState,
    pub popups: PopupManager,
    pub seat: Seat<Vanta>,
    pub space: Space<Window>,
    pub output: Option<Output>,
    pub size: (i32, i32), // physical pixels
    pub scale: i32,
    pub hud: Option<Hud>,
    pub dirty: bool,
    pub vt: Option<i32>,
    pub exit_code: i32,
    wins: Vec<(u32, Window)>,
    next_id: u32,
    pointer: Point<f64, Logical>,
    cursor: CursorImageStatus,
    arrow: MemoryRenderBuffer,
    hud_keys: HashSet<u32>,
    hud_grab: bool,
}

impl Vanta {
    pub fn new(display: Display<Vanta>, event_loop: &mut EventLoop<'static, Vanta>) -> Self {
        let dh = display.handle();
        let mut seat_state = SeatState::new();
        let mut seat = seat_state.new_wl_seat(&dh, "seat0");
        seat.add_keyboard(Default::default(), 400, 28).expect("keyboard"); // repeat: 400 ms, then ~35/s
        seat.add_pointer();

        let source = ListeningSocketSource::new_auto().expect("wayland socket");
        let socket = source.socket_name().to_string_lossy().into_owned();
        let handle = event_loop.handle();
        handle
            .insert_source(source, |stream, _, s: &mut Vanta| {
                let _ = s.dh.insert_client(stream, Arc::new(ClientState::default()));
            })
            .unwrap();
        handle
            .insert_source(Generic::new(display, Interest::READ, Mode::Level), |_, display, s: &mut Vanta| {
                unsafe { display.get_mut().dispatch_clients(s).unwrap() };
                Ok(PostAction::Continue)
            })
            .unwrap();

        Vanta {
            compositor_state: CompositorState::new::<Self>(&dh),
            xdg_shell_state: XdgShellState::new::<Self>(&dh),
            _xdg_decoration_state: XdgDecorationState::new::<Self>(&dh),
            shm_state: ShmState::new::<Self>(&dh, vec![]),
            _output_manager: OutputManagerState::new_with_xdg_output::<Self>(&dh),
            data_device_state: DataDeviceState::new::<Self>(&dh),
            seat_state,
            seat,
            dh,
            signal: event_loop.get_signal(),
            handle,
            start: Instant::now(),
            socket,
            popups: PopupManager::default(),
            space: Space::default(),
            output: None,
            size: (0, 0),
            scale: 1,
            hud: None,
            dirty: true,
            vt: None,
            exit_code: 0,
            wins: Vec::new(),
            next_id: 1,
            pointer: (0.0, 0.0).into(),
            cursor: CursorImageStatus::default_named(),
            arrow: arrow(1),
            hud_keys: HashSet::new(),
            hud_grab: false,
        }
    }

    /// Called by a backend once the screen is known: 2560x1600 runs at 2x, like the rest of Vanta.
    pub fn set_output(&mut self, output: Output, size: (i32, i32)) {
        self.scale = if size.0 >= 2400 { 2 } else { 1 };
        output.change_current_state(None, None, Some(Scale::Integer(self.scale)), Some((0, 0).into()));
        self.space.map_output(&output, (0, 0));
        self.output = Some(output);
        self.size = size;
        self.arrow = arrow(self.scale);
        self.pointer = (size.0 as f64 / 2.0 / self.scale as f64, size.1 as f64 / 2.0 / self.scale as f64).into();
    }

    fn logical(&self) -> (f64, f64) {
        (self.size.0 as f64 / self.scale as f64, self.size.1 as f64 / self.scale as f64)
    }

    // ---------------------------------------------------------------- the HUD link
    pub fn start_hud(&mut self) {
        let (w, h) = self.size;
        let pitch = w * 4;
        let fb_file = unsafe {
            let fd = libc::memfd_create(c"vanta-hud".as_ptr(), 0); // no CLOEXEC: the HUD inherits it
            assert!(fd >= 0, "memfd_create failed");
            <std::fs::File as std::os::fd::FromRawFd>::from_raw_fd(fd)
        };
        fb_file.set_len((pitch * h) as u64).unwrap();
        let fb = unsafe { memmap2::MmapMut::map_mut(&fb_file).unwrap() };
        let (ours, theirs) = UnixStream::pair().unwrap();
        let (fb_fd, link_fd) = (fb_file.as_raw_fd(), theirs.as_raw_fd());

        let hud = std::env::var("VANTA_HUD").unwrap_or_else(|_| "/usr/lib/vanta/shell.py".into());
        let mut cmd = Command::new(hud);
        cmd.args(std::env::args().skip(1).filter(|a| a != "--nested"))
            .env("VANTA_LINK", link_fd.to_string())
            .env("VANTA_FB", fb_fd.to_string())
            .env("VANTA_W", w.to_string())
            .env("VANTA_H", h.to_string())
            .env("VANTA_PITCH", pitch.to_string())
            .env_remove("DISPLAY");
        // The HUD and every app it starts talk Wayland to us first, X11 only as a fallback.
        for (k, v) in [("WAYLAND_DISPLAY", self.socket.as_str()), ("XDG_SESSION_TYPE", "wayland"), ("XDG_CURRENT_DESKTOP", "Vanta"),
                       ("MOZ_ENABLE_WAYLAND", "1"), ("QT_QPA_PLATFORM", "wayland;xcb"), ("SDL_VIDEODRIVER", "wayland"),
                       ("ELECTRON_OZONE_PLATFORM_HINT", "auto"), ("_JAVA_AWT_WM_NONREPARENTING", "1")] {
            cmd.env(k, v);
        }
        unsafe {
            cmd.pre_exec(move || {
                for fd in [fb_fd, link_fd] {
                    libc::fcntl(fd, libc::F_SETFD, 0); // keep both open across exec
                }
                Ok(())
            });
        }
        let child = cmd.spawn().expect("could not start the HUD");
        drop(theirs);
        drop(fb_file);

        ours.set_nonblocking(true).unwrap();
        let reader = ours.try_clone().unwrap();
        self.handle
            .insert_source(Generic::new(reader, Interest::READ, Mode::Level), |_, _, s: &mut Vanta| {
                Ok(if s.read_hud() { PostAction::Continue } else { PostAction::Remove })
            })
            .unwrap();
        let buffer = MemoryRenderBuffer::new(Fourcc::Xrgb8888, (w, h), self.scale, Transform::Normal, None);
        self.hud = Some(Hud { stream: ours, inbox: Vec::new(), fb, buffer, child });
    }

    fn send(&mut self, v: Value) {
        if let Some(hud) = self.hud.as_mut() {
            let mut line = v.to_string().into_bytes();
            line.push(b'\n');
            let mut sent = 0;
            while sent < line.len() {
                match hud.stream.write(&line[sent..]) {
                    Ok(n) => sent += n,
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => std::thread::yield_now(),
                    Err(_) => return,
                }
            }
        }
    }

    /// Read whatever the HUD sent. Returns false when the HUD has exited (then we exit too).
    fn read_hud(&mut self) -> bool {
        let mut buf = [0u8; 65536];
        loop {
            let Some(hud) = self.hud.as_mut() else { return false };
            match hud.stream.read(&mut buf) {
                Ok(0) => {
                    let status = hud.child.wait().ok().and_then(|s| s.code()).unwrap_or(1);
                    self.exit_code = status;
                    self.signal.stop();
                    return false;
                }
                Ok(n) => hud.inbox.extend_from_slice(&buf[..n]),
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                Err(_) => return false,
            }
        }
        let inbox = std::mem::take(&mut self.hud.as_mut().unwrap().inbox);
        let mut rest = &inbox[..];
        while let Some(nl) = rest.iter().position(|&b| b == b'\n') {
            if let Ok(msg) = serde_json::from_slice::<Value>(&rest[..nl]) {
                self.hud_message(msg);
            }
            rest = &rest[nl + 1..];
        }
        self.hud.as_mut().unwrap().inbox = rest.to_vec();
        true
    }

    fn hud_message(&mut self, msg: Value) {
        match msg["t"].as_str().unwrap_or("") {
            "frame" => {
                let hud = self.hud.as_mut().unwrap();
                let (w, h) = self.size;
                let fb = &hud.fb;
                let mut ctx = hud.buffer.render();
                let _ = ctx.draw(|mem| {
                    mem.copy_from_slice(&fb[..mem.len()]);
                    Ok::<_, ()>(vec![Rectangle::from_size((w, h).into())])
                });
                drop(ctx);
                self.dirty = true;
                self.send(json!({"t": "ack"}));
            }
            "place" => {
                let s = self.scale as f64;
                let mut shown = Vec::new();
                for p in msg["wins"].as_array().cloned().unwrap_or_default() {
                    let (Some(id), Some(r)) = (p["id"].as_u64(), p["rect"].as_array()) else { continue };
                    let r: Vec<f64> = r.iter().filter_map(|v| v.as_f64()).collect();
                    if r.len() == 4 {
                        shown.push((id as u32, r));
                    }
                }
                for (id, w) in self.wins.clone() {
                    match shown.iter().find(|(i, _)| *i == id) {
                        Some((_, r)) => {
                            let loc = Point::from(((r[0] / s).round() as i32, (r[1] / s).round() as i32));
                            let size = ((r[2] / s).round() as i32, (r[3] / s).round() as i32);
                            if let Some(t) = w.toplevel() {
                                t.with_pending_state(|st| {
                                    st.size = Some(size.into());
                                    for edge in [xdg_toplevel::State::TiledLeft, xdg_toplevel::State::TiledRight,
                                                 xdg_toplevel::State::TiledTop, xdg_toplevel::State::TiledBottom] {
                                        st.states.set(edge);
                                    }
                                });
                                if t.is_initial_configure_sent() {
                                    t.send_pending_configure();
                                }
                            }
                            self.space.map_element(w.clone(), loc, false);
                        }
                        None => self.space.unmap_elem(&w),
                    }
                }
                let focus = msg["focus"].as_u64().and_then(|id| self.win(id as u32));
                self.focus(focus, false);
                self.dirty = true;
            }
            "close" => {
                if let Some(w) = msg["id"].as_u64().and_then(|id| self.win(id as u32)) {
                    if let Some(t) = w.toplevel() {
                        t.send_close();
                    }
                }
            }
            _ => {}
        }
    }

    fn win(&self, id: u32) -> Option<Window> {
        self.wins.iter().find(|(i, _)| *i == id).map(|(_, w)| w.clone())
    }

    fn id_of(&self, w: &Window) -> Option<u32> {
        self.wins.iter().find(|(_, x)| x == w).map(|(i, _)| *i)
    }

    /// Give the keyboard to an app window (or back to the HUD with None).
    fn focus(&mut self, w: Option<Window>, tell_hud: bool) {
        let serial = SERIAL_COUNTER.next_serial();
        for (_, x) in &self.wins {
            if x.set_activated(Some(x) == w.as_ref()) {
                if let Some(t) = x.toplevel() {
                    if t.is_initial_configure_sent() {
                        t.send_pending_configure();
                    }
                }
            }
        }
        let surface = w.as_ref().and_then(|w| w.toplevel()).map(|t| t.wl_surface().clone());
        let keyboard = self.seat.get_keyboard().unwrap();
        if keyboard.current_focus() != surface {
            keyboard.set_focus(self, surface, serial);
        }
        if tell_hud {
            let id = w.as_ref().and_then(|w| self.id_of(w));
            self.send(json!({"t": "focus", "id": id}));
        }
    }

    // ---------------------------------------------------------------- input
    fn surface_under(&self, pos: Point<f64, Logical>) -> Option<(Window, WlSurface, Point<f64, Logical>)> {
        let (w, loc) = self.space.element_under(pos)?;
        let (s, p) = w.surface_under(pos - loc.to_f64(), WindowSurfaceType::ALL)?;
        Some((w.clone(), s, (p + loc).to_f64()))
    }

    fn pointer_to(&mut self, pos: Point<f64, Logical>, time: u32) {
        let (lw, lh) = self.logical();
        self.pointer = (pos.x.clamp(0.0, lw - 1.0), pos.y.clamp(0.0, lh - 1.0)).into();
        let under = if self.hud_grab { None } else { self.surface_under(self.pointer) };
        if under.is_none() {
            self.cursor = CursorImageStatus::default_named();
            let s = self.scale as f64;
            let (x, y) = (self.pointer.x * s, self.pointer.y * s);
            self.send(json!({"t": "motion", "x": x, "y": y}));
        }
        let pointer = self.seat.get_pointer().unwrap();
        let motion = MotionEvent { location: self.pointer, serial: SERIAL_COUNTER.next_serial(), time };
        pointer.motion(self, under.map(|(_, s, p)| (s, p)), &motion);
        pointer.frame(self);
        self.dirty = true;
    }

    pub fn input<B: InputBackend>(&mut self, event: InputEvent<B>) {
        match event {
            InputEvent::Keyboard { event } => self.key(event.key_code().raw(), event.state(), event.time_msec()),
            InputEvent::PointerMotion { event } => {
                let pos = self.pointer + event.delta();
                self.pointer_to(pos, event.time_msec());
            }
            InputEvent::PointerMotionAbsolute { event } => {
                let (lw, lh) = self.logical();
                let pos = event.position_transformed((lw as i32, lh as i32).into());
                self.pointer_to(pos, event.time_msec());
            }
            InputEvent::PointerButton { event } => {
                let down = event.state() == ButtonState::Pressed;
                let pointer = self.seat.get_pointer().unwrap();
                let over_app = if self.hud_grab { None } else { self.surface_under(self.pointer).map(|(w, ..)| w) };
                match over_app {
                    Some(w) => {
                        if down && !pointer.is_grabbed() {
                            self.space.raise_element(&w, true);
                            self.focus(Some(w), true);
                        }
                    }
                    None if event.button_code() == 0x110 => {
                        // left button on the HUD itself
                        if down {
                            self.focus(None, true);
                        }
                        self.hud_grab = down;
                        let s = self.scale as f64;
                        let (x, y) = (self.pointer.x * s, self.pointer.y * s);
                        self.send(json!({"t": "button", "down": down, "x": x, "y": y}));
                    }
                    None => {}
                }
                let button = ButtonEvent { button: event.button_code(), state: event.state(), serial: SERIAL_COUNTER.next_serial(), time: event.time_msec() };
                pointer.button(self, &button);
                pointer.frame(self);
            }
            InputEvent::PointerAxis { event } => {
                let mut frame = AxisFrame::new(event.time_msec()).source(event.source());
                for axis in [Axis::Horizontal, Axis::Vertical] {
                    let amount = event.amount(axis).unwrap_or_else(|| event.amount_v120(axis).unwrap_or(0.0) * 15.0 / 120.0);
                    if amount != 0.0 {
                        frame = frame.value(axis, amount);
                        if let Some(v) = event.amount_v120(axis) {
                            frame = frame.v120(axis, v as i32);
                        }
                    } else if event.source() == AxisSource::Finger && event.amount(axis) == Some(0.0) {
                        frame = frame.stop(axis);
                    }
                }
                let pointer = self.seat.get_pointer().unwrap();
                pointer.axis(self, frame);
                pointer.frame(self);
            }
            _ => {}
        }
    }

    /// Keys go to the focused app, except Super+anything (always the HUD), Ctrl+Alt+Fn (switch console)
    /// and everything while no app has focus (the HUD: terminals, launcher, settings, login).
    fn key(&mut self, code: u32, state: KeyState, time: u32) {
        let keyboard = self.seat.get_keyboard().unwrap();
        let app_focused = keyboard.current_focus().is_some();
        let serial = SERIAL_COUNTER.next_serial();
        let mut to_hud: Option<Value> = None;
        let mut vt = None;
        let held = self.hud_keys.contains(&code);
        let routed = keyboard.input::<bool, _>(self, code.into(), state, serial, time, |_, mods, h| {
            let sym = h.modified_sym();
            let raw = sym.raw();
            if state == KeyState::Pressed && (xkb::keysyms::KEY_XF86Switch_VT_1..=xkb::keysyms::KEY_XF86Switch_VT_12).contains(&raw) {
                vt = Some((raw - xkb::keysyms::KEY_XF86Switch_VT_1 + 1) as i32);
                return FilterResult::Intercept(true);
            }
            if state == KeyState::Released {
                return if held { FilterResult::Intercept(true) } else { FilterResult::Forward };
            }
            if mods.logo || !app_focused {
                let xkb = h.xkb().lock().unwrap();
                let st = unsafe { xkb.state() };
                let text = st.key_get_utf8(code.into());
                let repeat = unsafe { xkb.keymap() }.key_repeats(code.into());
                let mut m = Vec::new();
                for (on, name) in [(mods.shift, "Shift"), (mods.ctrl, "Control"), (mods.alt, "Mod1"), (mods.logo, "Mod4")] {
                    if on {
                        m.push(name);
                    }
                }
                to_hud = Some(json!({"t": "key", "code": code, "name": xkb::keysym_get_name(sym), "text": text,
                                     "mods": m, "repeat": repeat}));
                return FilterResult::Intercept(true);
            }
            FilterResult::Forward
        });
        if routed == Some(true) {
            if state == KeyState::Pressed && vt.is_none() {
                self.hud_keys.insert(code);
            } else if state == KeyState::Released && self.hud_keys.remove(&code) {
                self.send(json!({"t": "keyup", "code": code}));
            }
        }
        if let Some(msg) = to_hud {
            self.send(msg);
        }
        if vt.is_some() {
            self.vt = vt;
        }
    }

    // ---------------------------------------------------------------- rendering
    /// Everything on screen, top first: pointer, app windows (with their popups), the HUD.
    pub fn elements(&mut self, r: &mut GlesRenderer) -> Vec<Elem> {
        let scale = smithay::utils::Scale::from(self.scale as f64);
        let mut out = Vec::new();
        let at = self.pointer.to_physical(scale).to_i32_round();
        match &self.cursor {
            CursorImageStatus::Hidden => {}
            CursorImageStatus::Surface(s) if s.alive() => {
                let hotspot = with_states(s, |st| {
                    st.data_map
                        .get::<std::sync::Mutex<smithay::input::pointer::CursorImageAttributes>>()
                        .map(|a| a.lock().unwrap().hotspot)
                        .unwrap_or_default()
                });
                let pos = at - hotspot.to_physical(self.scale);
                out.extend(render_elements_from_surface_tree(r, s, pos, scale, 1.0, Kind::Cursor).into_iter().map(Elem::Surface));
            }
            _ => {
                if let Ok(e) = MemoryRenderBufferRenderElement::from_buffer(r, at.to_f64(), &self.arrow, None, None, None, Kind::Cursor) {
                    out.push(Elem::Memory(e));
                }
            }
        }
        if let Some(output) = self.output.clone() {
            if let Ok(space) = space_render_elements(r, [&self.space], &output, 1.0) {
                out.extend(space.into_iter().map(Elem::Space));
            }
        }
        if let Some(hud) = &self.hud {
            if let Ok(e) = MemoryRenderBufferRenderElement::from_buffer(r, (0.0, 0.0), &hud.buffer, None, None, None, Kind::Unspecified) {
                out.push(Elem::Memory(e));
            }
        }
        out
    }

    /// After a frame is on screen: let apps draw their next one.
    pub fn frame_done(&mut self) {
        let Some(output) = self.output.clone() else { return };
        let t = self.start.elapsed();
        for w in self.space.elements() {
            w.send_frame(&output, t, Some(std::time::Duration::ZERO), |_, _| Some(output.clone()));
        }
        self.space.refresh();
        self.popups.cleanup();
        let _ = self.dh.flush_clients();
    }
}

/// The Vanta pointer: the same arrow the HUD used to draw, dark fill with a cyan edge.
fn arrow(scale: i32) -> MemoryRenderBuffer {
    let k = scale as f64;
    let (w, h) = ((14.0 * k) as i32, (21.0 * k) as i32);
    let pts = [(1.0, 1.0), (1.0, 19.0), (6.0, 14.0), (13.0, 13.0)].map(|(x, y)| (x * k, y * k));
    let mut buf = MemoryRenderBuffer::new(Fourcc::Argb8888, (w, h), scale, Transform::Normal, None);
    let mut ctx = buf.render();
    let _ = ctx.draw(|mem| {
        for y in 0..h {
            for x in 0..w {
                let p = (x as f64 + 0.5, y as f64 + 0.5);
                let mut inside = false;
                let mut edge = f64::MAX;
                for i in 0..4 {
                    let (a, b) = (pts[i], pts[(i + 1) % 4]);
                    if (a.1 > p.1) != (b.1 > p.1) && p.0 < (b.0 - a.0) * (p.1 - a.1) / (b.1 - a.1) + a.0 {
                        inside = !inside;
                    }
                    let (dx, dy) = (b.0 - a.0, b.1 - a.1);
                    let t = (((p.0 - a.0) * dx + (p.1 - a.1) * dy) / (dx * dx + dy * dy)).clamp(0.0, 1.0);
                    edge = edge.min(((a.0 + t * dx - p.0).powi(2) + (a.1 + t * dy - p.1).powi(2)).sqrt());
                }
                let px = if edge < 1.2 * k { [0xF0, 0xD6, 0x4F, 0xFF] } else if inside { [0x04, 0x03, 0x01, 0xFF] } else { [0, 0, 0, 0] };
                let i = ((y * w + x) * 4) as usize;
                mem[i..i + 4].copy_from_slice(&px); // BGRA in memory = ARGB8888
            }
        }
        Ok::<_, ()>(vec![Rectangle::from_size((w, h).into())])
    });
    drop(ctx);
    buf
}

// -------------------------------------------------------------------- Wayland protocol handlers
#[derive(Default)]
pub struct ClientState {
    compositor: CompositorClientState,
}
impl ClientData for ClientState {
    fn initialized(&self, _: ClientId) {}
    fn disconnected(&self, _: ClientId, _: DisconnectReason) {}
}

impl CompositorHandler for Vanta {
    fn compositor_state(&mut self) -> &mut CompositorState {
        &mut self.compositor_state
    }
    fn client_compositor_state<'a>(&self, client: &'a Client) -> &'a CompositorClientState {
        &client.get_data::<ClientState>().unwrap().compositor
    }
    fn commit(&mut self, surface: &WlSurface) {
        on_commit_buffer_handler::<Self>(surface);
        if !is_sync_subsurface(surface) {
            let mut root = surface.clone();
            while let Some(parent) = get_parent(&root) {
                root = parent;
            }
            if let Some((id, w)) = self.wins.iter().find(|(_, w)| w.toplevel().map(|t| t.wl_surface() == &root).unwrap_or(false)).cloned() {
                w.on_commit();
                let t = w.toplevel().unwrap();
                if !t.is_initial_configure_sent() {
                    // First commit: answer with a configure, and tell the HUD a new app window exists.
                    t.send_configure();
                    let (title, app) = with_states(surface, |st| {
                        let d = st.data_map.get::<XdgToplevelSurfaceData>().unwrap().lock().unwrap();
                        (d.title.clone().unwrap_or_default(), d.app_id.clone().unwrap_or_default())
                    });
                    self.send(json!({"t": "win", "id": id, "title": title, "app": app}));
                }
            }
        }
        self.popups.commit(surface);
        if let Some(PopupKind::Xdg(p)) = self.popups.find_popup(surface) {
            if !p.is_initial_configure_sent() {
                let _ = p.send_configure();
            }
        }
        self.dirty = true;
    }
}

impl BufferHandler for Vanta {
    fn buffer_destroyed(&mut self, _: &wl_buffer::WlBuffer) {}
}
impl ShmHandler for Vanta {
    fn shm_state(&self) -> &ShmState {
        &self.shm_state
    }
}

impl XdgShellHandler for Vanta {
    fn xdg_shell_state(&mut self) -> &mut XdgShellState {
        &mut self.xdg_shell_state
    }
    fn new_toplevel(&mut self, surface: ToplevelSurface) {
        surface.with_pending_state(|st| {
            // until the HUD places it: the size of the centre frame
            let (lw, lh) = (self.size.0 / self.scale, self.size.1 / self.scale);
            st.size = Some((lw * 480 / 1280, lh * 540 / 800).into());
        });
        let id = self.next_id;
        self.next_id += 1;
        self.wins.push((id, Window::new_wayland_window(surface)));
    }
    fn toplevel_destroyed(&mut self, surface: ToplevelSurface) {
        if let Some(pos) = self.wins.iter().position(|(_, w)| w.toplevel() == Some(&surface)) {
            let (id, w) = self.wins.remove(pos);
            self.space.unmap_elem(&w);
            self.send(json!({"t": "gone", "id": id}));
            self.dirty = true;
        }
    }
    fn new_popup(&mut self, surface: PopupSurface, positioner: PositionerState) {
        surface.with_pending_state(|st| st.geometry = positioner.get_geometry());
        let _ = self.popups.track_popup(PopupKind::Xdg(surface));
    }
    fn reposition_request(&mut self, surface: PopupSurface, positioner: PositionerState, token: u32) {
        surface.with_pending_state(|st| {
            st.geometry = positioner.get_geometry();
            st.positioner = positioner;
        });
        surface.send_repositioned(token);
    }
    fn grab(&mut self, _: PopupSurface, _: wl_seat::WlSeat, _: Serial) {}
}

impl XdgDecorationHandler for Vanta {
    // Vanta draws the frame and title, so ask apps not to draw their own title bars.
    fn new_decoration(&mut self, toplevel: ToplevelSurface) {
        toplevel.with_pending_state(|st| st.decoration_mode = Some(zxdg_toplevel_decoration_v1::Mode::ServerSide));
    }
    fn request_mode(&mut self, toplevel: ToplevelSurface, _: zxdg_toplevel_decoration_v1::Mode) {
        self.new_decoration(toplevel);
    }
    fn unset_mode(&mut self, toplevel: ToplevelSurface) {
        self.new_decoration(toplevel);
    }
}

impl SeatHandler for Vanta {
    type KeyboardFocus = WlSurface;
    type PointerFocus = WlSurface;
    type TouchFocus = WlSurface;
    fn seat_state(&mut self) -> &mut SeatState<Vanta> {
        &mut self.seat_state
    }
    fn cursor_image(&mut self, _: &Seat<Self>, image: CursorImageStatus) {
        self.cursor = image;
        self.dirty = true;
    }
    fn focus_changed(&mut self, seat: &Seat<Self>, focused: Option<&WlSurface>) {
        let client = focused.and_then(|s| self.dh.get_client(s.id()).ok());
        set_data_device_focus(&self.dh, seat, client);
    }
}

impl SelectionHandler for Vanta {
    type SelectionUserData = ();
}
impl DataDeviceHandler for Vanta {
    fn data_device_state(&self) -> &DataDeviceState {
        &self.data_device_state
    }
}
impl ClientDndGrabHandler for Vanta {}
impl ServerDndGrabHandler for Vanta {}
impl OutputHandler for Vanta {}

delegate_compositor!(Vanta);
delegate_shm!(Vanta);
delegate_xdg_shell!(Vanta);
delegate_xdg_decoration!(Vanta);
delegate_seat!(Vanta);
delegate_data_device!(Vanta);
delegate_output!(Vanta);

// -------------------------------------------------------------------- start
fn main() {
    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "warn".into()))
        .init();
    let mut event_loop: EventLoop<'static, Vanta> = EventLoop::try_new().unwrap();
    let mut state = Vanta::new(Display::new().unwrap(), &mut event_loop);

    let nested = std::env::args().any(|a| a == "--nested");
    let run = if nested { nested::run } else { udev::run };
    if let Err(e) = run(&mut event_loop, &mut state) {
        eprintln!("vanta: {e}");
        std::process::exit(1);
    }
    std::process::exit(state.exit_code);
}
