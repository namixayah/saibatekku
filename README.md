# Vanta

A fully custom desktop for the **Dell 14 Plus** (2560×1600, 16 GB RAM, Intel Core Ultra Series 2 with Intel Arc graphics).
Bootloader, boot splash, login, desktop, terminal and every settings page share one look, drawn by the same code.

![desktop](docs/desktop-preview.png)

## What's in it

| Part | File | What it does |
|---|---|---|
| Artwork | `lib/art.py` | The ruler, emblem, orbit, crosshair frames and connectors. Draws the HUD live and renders the boot images. |
| Window manager | `lib/wm.py` | Small X11 window manager. New windows snap into the three HUD frames. |
| Desktop | `lib/hud.py` | The HUD behind all windows, showing live CPU, memory, Arc GPU, Wi‑Fi, Bluetooth, volume, battery and logs. |
| Panel | `lib/panel.py` | Launcher, quick settings, Wi‑Fi, Bluetooth, audio, display, power, ArtCraft and UCalgary pages. |
| Terminal | `lib/term.py` | VTE terminal in the Vanta colours. |
| Login | `lib/greeter.py` | greetd login screen using the same artwork as the boot screens. |
| Boot | `boot/grub`, `boot/plymouth` | GRUB theme and Plymouth splash, with backgrounds rendered by `art.py`. |
| Audio | `bin/vanta-audio-fix` | Fixes for Intel Core Ultra Series 2 audio (see below). |
| UCalgary | `lib/fixes.sh`, `fixes.d/` | Corrections layer: each fix is a script that runs at login and can be switched off in the panel. |

The desktop itself is about 700 lines of Python; everything including configs and scripts is about 950 lines.

## Why X11, not Wayland

Apps need either Wayland or X11 to show windows, so one of them has to be there.
Running on X11 means no Wayland compositor, no niri and no waybar: the window manager is ~140 lines of our own Python.
The design is opaque panels on black, so no compositor is needed for transparency either. The Intel Arc runs through
Xorg's built-in `modesetting` driver with glamor acceleration.

## Install (Arch Linux base)

```bash
sudo ./install.sh
```

This installs the packages, sets the boot theme and splash, applies the audio fixes and enables `greetd`, NetworkManager, Bluetooth and power profiles. Reboot afterwards.

## Keys

| Keys | Action |
|---|---|
| Super+Enter | terminal |
| Super+Space | launcher |
| Super+A | quick settings |
| Super+Q | close window |
| Super+F | fullscreen |
| Super+Tab | rotate windows through the frames |
| Super+1 / 2 / 3 | workspaces |
| Super+Shift+E | log out |
| Volume / brightness / mute keys | work as labelled |

## Audio on Intel Core Ultra Series 2

`vanta-audio-fix` (run by the installer, or from Panel → Audio):

1. Installs current `linux-firmware`, `sof-firmware` and `alsa-ucm-conf`. Series 2 speakers sit behind the SOF DSP and SoundWire codecs, and older versions of these packages give "Dummy Output".
2. Warns if the kernel is older than 6.12.
3. Selects the SOF driver (`dsp_driver=3`) and stops the codec powering down between sounds.
4. Stops PipeWire suspending outputs, which removes pops, crackle and cut-off first syllables, and pins a 48 kHz clock.
5. Rebuilds the initramfs.

Still no sound after rebooting? Run `vanta-audio-fix legacy`, which forces the HDA legacy driver (a known workaround when the SOF topology doesn't match the kernel), then reboot.
Use `vanta-audio-fix status` and `vanta-audio-fix test` to check.

## ArtCraft and UCalgary

- **ArtCraft:** add apps in Panel → ArtCraft. Each one launches in its own memory-capped scope (default 8 GB), so one big canvas can't freeze the laptop.
- **UCalgary:** put corrections in `~/.config/vanta/fixes.d/` as executable scripts. They run at every login and show ok / fail / off in the panel. The eduroam fix creates the campus Wi‑Fi profile from your UCID.
