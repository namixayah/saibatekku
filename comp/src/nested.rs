//! Nested backend: runs Vanta inside a window on an existing desktop (or a virtual X server), for testing.
//! `vanta --nested [--greeter]`; set VANTA_SIZE=WxH for the window size (default 2560x1600).

use smithay::{
    backend::{
        renderer::{damage::OutputDamageTracker, gles::GlesRenderer},
        winit::{self, WinitEvent},
    },
    output::{Mode, Output, PhysicalProperties, Subpixel},
    reexports::{calloop::EventLoop, winit::{dpi::PhysicalSize, window::WindowAttributes}},
    utils::Transform,
};

use crate::Vanta;

pub fn run(event_loop: &mut EventLoop<'static, Vanta>, state: &mut Vanta) -> Result<(), Box<dyn std::error::Error>> {
    let (w, h) = std::env::var("VANTA_SIZE")
        .ok()
        .and_then(|s| s.split_once('x').and_then(|(a, b)| Some((a.parse().ok()?, b.parse().ok()?))))
        .unwrap_or((2560u32, 1600u32));
    let attrs = WindowAttributes::default().with_title("vanta").with_inner_size(PhysicalSize::new(w, h)).with_resizable(false);
    let (mut backend, winit) = winit::init_from_attributes::<GlesRenderer>(attrs)?;
    let size = backend.window_size();
    let mode = Mode { size, refresh: 60_000 };
    let output = Output::new(
        "nested".into(),
        PhysicalProperties { size: (0, 0).into(), subpixel: Subpixel::Unknown, make: "Vanta".into(), model: "Nested".into() },
    );
    let _global = output.create_global::<Vanta>(&state.dh);
    output.change_current_state(Some(mode), Some(Transform::Flipped180), None, None);
    output.set_preferred(mode);
    state.set_output(output.clone(), (size.w, size.h));
    state.start_hud();

    let mut damage = OutputDamageTracker::from_output(&output);
    event_loop.handle().insert_source(winit, move |event, _, s| match event {
        WinitEvent::Input(e) => s.input(e),
        WinitEvent::Redraw => {
            {
                let (renderer, mut fb) = backend.bind().unwrap();
                let elements = s.elements(renderer);
                let _ = damage.render_output(renderer, &mut fb, 0, &elements, [0.004, 0.012, 0.016, 1.0]);
            }
            let _ = backend.submit(None);
            s.dirty = false;
            s.frame_done();
            backend.window().request_redraw();
        }
        WinitEvent::CloseRequested => s.signal.stop(),
        _ => {}
    })?;
    event_loop.run(None, state, |_| {})?;
    Ok(())
}
