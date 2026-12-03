//! Real hardware: the GPU and panel through DRM/KMS, input through libinput. Both are opened by
//! logind (libseat), so only the session on screen can use them and nobody needs `video`/`input`.
//! One GPU, one panel: what a laptop has.

use std::{cell::RefCell, rc::Rc};

use smithay::{
    backend::{
        allocator::{
            gbm::{GbmAllocator, GbmBufferFlags, GbmDevice},
            Fourcc,
        },
        drm::{
            compositor::{DrmCompositor, FrameFlags},
            exporter::gbm::GbmFramebufferExporter,
            DrmDevice, DrmDeviceFd, DrmEvent,
        },
        egl::{EGLContext, EGLDisplay},
        libinput::{LibinputInputBackend, LibinputSessionInterface},
        renderer::{gles::GlesRenderer, ImportDma},
        session::{libseat::LibSeatSession, Event as SessionEvent, Session},
        udev::{all_gpus, primary_gpu},
    },
    output::{Mode as WlMode, Output, PhysicalProperties, Subpixel},
    reexports::{
        calloop::EventLoop,
        drm::control::{connector, Device as _, ModeTypeFlags},
        input::Libinput,
        rustix::fs::OFlags,
    },
    utils::DeviceFd,
};

use crate::Vanta;

type Compositor = DrmCompositor<GbmAllocator<DrmDeviceFd>, GbmFramebufferExporter<DrmDeviceFd>, (), DrmDeviceFd>;

struct Gpu {
    compositor: Compositor,
    renderer: GlesRenderer,
    drm: DrmDevice,
    session: LibSeatSession,
    pending: bool, // a frame is queued and waiting for vblank
}

impl Gpu {
    fn render(&mut self, s: &mut Vanta) {
        if !s.dirty || self.pending || !self.session.is_active() {
            return;
        }
        s.dirty = false;
        let elements = s.elements(&mut self.renderer);
        match self.compositor.render_frame(&mut self.renderer, &elements, [0.004, 0.012, 0.016, 1.0], FrameFlags::DEFAULT) {
            Ok(r) if !r.is_empty => match self.compositor.queue_frame(()) {
                Ok(()) => self.pending = true,
                Err(e) => tracing::warn!("queue_frame: {e:?}"),
            },
            Ok(_) => s.frame_done(),
            Err(e) => tracing::warn!("render: {e:?}"),
        }
    }
}

pub fn run(event_loop: &mut EventLoop<'static, Vanta>, state: &mut Vanta) -> Result<(), Box<dyn std::error::Error>> {
    let (mut session, notifier) = LibSeatSession::new().map_err(|e| format!("no seat session (logind): {e}"))?;
    let seat = session.seat();
    let path = primary_gpu(&seat)?
        .or_else(|| all_gpus(&seat).ok()?.into_iter().next())
        .ok_or("no GPU found")?;
    let fd = session.open(&path, OFlags::RDWR | OFlags::CLOEXEC | OFlags::NOCTTY | OFlags::NONBLOCK)?;
    let fd = DrmDeviceFd::new(DeviceFd::from(fd));
    let (mut drm, drm_events) = DrmDevice::new(fd.clone(), true)?;
    let gbm = GbmDevice::new(fd)?;
    let egl = unsafe { EGLDisplay::new(gbm.clone())? };
    let renderer = unsafe { GlesRenderer::new(EGLContext::new(&egl)?)? };

    // The panel: the first connected connector, its preferred mode, a CRTC that can drive it.
    let res = drm.resource_handles()?;
    let (conn, mode, crtc) = res
        .connectors()
        .iter()
        .filter_map(|c| drm.get_connector(*c, false).ok())
        .filter(|c| c.state() == connector::State::Connected && !c.modes().is_empty())
        .find_map(|c| {
            let mode = *c.modes().iter().find(|m| m.mode_type().contains(ModeTypeFlags::PREFERRED)).unwrap_or(&c.modes()[0]);
            let crtc = c.encoders().iter().filter_map(|e| drm.get_encoder(*e).ok()).find_map(|e| res.filter_crtcs(e.possible_crtcs()).first().copied())?;
            Some((c, mode, crtc))
        })
        .ok_or("no connected display")?;
    let (mm_w, mm_h) = conn.size().unwrap_or((0, 0));
    let output = Output::new(
        format!("{}-{}", conn.interface().as_str(), conn.interface_id()),
        PhysicalProperties { size: (mm_w as i32, mm_h as i32).into(), subpixel: Subpixel::Unknown, make: "Dell".into(), model: "14 Plus".into() },
    );
    let wl_mode = WlMode::from(mode);
    let _global = output.create_global::<Vanta>(&state.dh);
    output.change_current_state(Some(wl_mode), None, None, None);
    output.set_preferred(wl_mode);
    state.set_output(output.clone(), (mode.size().0 as i32, mode.size().1 as i32));

    let surface = drm.create_surface(crtc, mode, &[conn.handle()])?;
    let planes = drm.planes(&crtc).ok();
    let formats = renderer.dmabuf_formats();
    let compositor = DrmCompositor::new(
        &output,
        surface,
        planes,
        GbmAllocator::new(gbm.clone(), GbmBufferFlags::RENDERING | GbmBufferFlags::SCANOUT),
        GbmFramebufferExporter::new(gbm.clone(), None),
        [Fourcc::Xrgb8888, Fourcc::Argb8888],
        formats,
        drm.cursor_size(),
        Some(gbm),
    )
    .map_err(|e| format!("display setup: {e:?}"))?;

    let mut libinput = Libinput::new_with_udev::<LibinputSessionInterface<LibSeatSession>>(session.clone().into());
    libinput.udev_assign_seat(&seat).map_err(|_| "libinput: could not assign seat")?;
    let gpu = Rc::new(RefCell::new(Gpu { compositor, renderer, drm, session, pending: false }));

    let handle = event_loop.handle();
    handle.insert_source(LibinputInputBackend::new(libinput.clone()), |event, _, s| s.input(event))?;
    let g = gpu.clone();
    handle.insert_source(drm_events, move |event, _, s| {
        if let DrmEvent::VBlank(_) = event {
            let mut g = g.borrow_mut();
            let _ = g.compositor.frame_submitted();
            g.pending = false;
            s.frame_done();
            g.render(s);
        }
    })?;
    let g = gpu.clone();
    handle.insert_source(notifier, move |event, _, s| {
        let mut g = g.borrow_mut();
        match event {
            // Another VT/user took the screen: logind already revoked our devices.
            SessionEvent::PauseSession => {
                libinput.suspend();
                g.drm.pause();
            }
            SessionEvent::ActivateSession => {
                let _ = libinput.resume();
                let _ = g.drm.activate(false);
                let _ = g.compositor.reset_state();
                g.pending = false;
                s.dirty = true;
                g.render(s);
            }
        }
    })?;

    state.start_hud();
    let g = gpu.clone();
    event_loop.run(None, state, move |s| {
        let mut g = g.borrow_mut();
        if let Some(vt) = s.vt.take() {
            let _ = g.session.change_vt(vt);
        }
        g.render(s);
    })?;
    Ok(())
}
