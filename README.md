# Vanta

A fully custom desktop for the **Dell 14 Plus** (2560×1600, 16 GB RAM, Intel Core Ultra Series 2 with Intel Arc graphics).
Bootloader, boot splash, login, desktop, terminal and every settings page share one look, drawn by the same code.

![desktop](docs/desktop-preview.png)

## What's in it

| Part | File | What it does |
|---|---|---|
| Shell | `lib/shell.py` | **The whole desktop in one program**, drawn straight to the screen. HUD, terminals, launcher, quick settings, every settings page, and the login screen (`--greeter`). |
| Artwork | `lib/art.py` | Ruler, emblem, orbit, crosshair frames and connectors. Used live by the shell and to render the boot images. |
| Boot | `boot/grub`, `boot/plymouth` | GRUB theme and Plymouth splash. Same artwork, so boot → splash → login → desktop is one picture. |
| Audio | `bin/vanta-audio-fix` | Fixes for Intel Core Ultra Series 2 audio (see below). |
| UCalgary | `lib/fixes.sh`, `fixes.d/` | Corrections layer: each fix is a script that runs at login and can be switched off on the UCalgary page. |
| Outside apps | `lib/xapp`, `lib/wm.py` | Temporary X server for apps that need one (browsers, Krita…). Only runs while that app is open. |

## No X11, no Wayland

The kernel drives the screen itself through **DRM/KMS**, and the keyboard and touchpad through evdev.
`shell.py` draws every frame with cairo into two plain framebuffers it gets from the kernel (DRM "dumb buffers") and flips between them. There is no SDL, EGL, X11 or Wayland between Vanta and the panel.

**Secure input (no keylogging hole).** Vanta does *not* put you in the `input` group, which would let any program you run read every keystroke from `/dev/input`. Instead `seat.py` makes the shell the controller of its login session and asks logind for each keyboard and touchpad (`TakeDevice`). logind hands those devices only to the controller of the session that is active on screen, and revokes them the moment it isn't (switching TTY or user). libinput decodes the devices and xkbcommon applies your keyboard layout (`XKB_DEFAULT_LAYOUT`, default `us`). Other programs, including the terminals inside Vanta, only get the keys Vanta passes to them. The screen is opened the same way: logind opens the GPU for Vanta and only lets it drive the display while its session is active, so the `video` group isn't needed either.
There is no display server between Vanta and the kernel. Because Vanta draws every pixel, the layout isn't fixed:

- **Adjustable frames:** drag a frame's top edge to move it, and its bottom-right corner to resize it. Frames snap to an 8 px grid and are remembered per user. Super+R resets the layout.
- **Focus mode:** Super+F expands the active frame across the HUD. The terminal grid resizes to fit.
- **Night light** tints the whole frame. No gamma API is needed, since Vanta owns every pixel.

**Outside apps.** Programs written for X11 or Wayland can't draw to the screen on their own.
When you launch one, Vanta hands over the screen and starts a temporary X server running just that app, then takes the screen back when the app closes.
ArtCraft apps marked **DRM** (SDL/kmsdrm programs) take the screen directly with no X at all.
Every ArtCraft app runs in its own memory-capped scope, so one big canvas can't freeze 16 GB.

## Install (Arch Linux base)

On an existing Arch install, from this folder:

```bash
sudo ./install.sh
```

This installs the packages, sets the boot theme and splash, applies the audio fixes, removes your user and the greeter from the `input` and `video` groups if they were in them (logind gives the active session the screen and keyboard instead), and enables `greetd`, NetworkManager, Bluetooth and power profiles. Reboot afterwards.

### Install with archinstall (from the Arch ISO)

**Option A: one command.** Boot the Arch ISO, connect to the internet (`iwctl` for Wi-Fi), then run:

```bash
archinstall --config-url https://raw.githubusercontent.com/namixayah/saibatekku/vanta-desktop/archinstall/vanta.json
```

[`archinstall/vanta.json`](archinstall/vanta.json) pre-selects the `linux` kernel, PipeWire audio, NetworkManager and `git`. It also adds one post-install command that clones this repo to `/opt/vanta` and runs `install.sh` inside the new system. The normal archinstall menu still opens, so you choose the rest yourself:

- **Disk layout, locale, hostname, root password and your user account.**
- **Bootloader: GRUB.** The Vanta boot theme is GRUB-only. With systemd-boot or Limine everything else still installs, but the boot menu stays plain.
- **Profile: Minimal.** Don't pick a desktop or greeter profile; Vanta brings its own login screen (greetd).

Then choose Install and reboot when it finishes.

> This only works while the repo is public; raw.githubusercontent.com can't serve a private repo. If it's private, use Option B.

**Option B: by hand at the end of archinstall.** Run plain `archinstall` with the choices above, and add `git` under *Additional packages*. When it finishes, choose **chroot into installation**, then run:

```bash
git clone https://github.com/namixayah/saibatekku /opt/vanta
```

```bash
/opt/vanta/install.sh
```

```bash
exit
```

```bash
reboot
```

Either way, `install.sh` runs as root inside the new system, so no `sudo` is needed. To update later, run `git -C /opt/vanta pull` and then `sudo /opt/vanta/install.sh`.

## Keys

Ctrl+Alt+F1–F12 switch text consoles as usual (Vanta passes them to logind, since the kernel ignores them while Vanta owns the screen).

| Keys | Action |
|---|---|
| Super+Enter | new terminal |
| Super+Space (or click the emblem) | launcher: apps, settings pages, commands |
| Super+Tab / Super+1–9 | switch view |
| Super+F | focus mode |
| Super+R | reset frame layout |
| Super+Q | close view |
| Super+Shift+E | log out |
| Volume / brightness / mute keys | work as labelled |

## Audio on Intel Core Ultra Series 2

`vanta-audio-fix` (run by the installer, or from the Audio page):

1. Installs current `linux-firmware`, `sof-firmware` and `alsa-ucm-conf`. Series 2 speakers sit behind the SOF DSP and SoundWire codecs, and older versions of these packages give "Dummy Output".
2. Warns if the kernel is older than 6.12.
3. Selects the SOF driver (`dsp_driver=3`) and stops the codec powering down between sounds.
4. Stops PipeWire suspending outputs, which removes pops, crackle and cut-off first syllables, and pins a 48 kHz clock.
5. Rebuilds the initramfs.

Still no sound after rebooting? Run `vanta-audio-fix legacy`, which forces the HDA legacy driver (a known workaround when the SOF topology doesn't match the kernel), then reboot.
Use `vanta-audio-fix status` and `vanta-audio-fix test` to check.

## ArtCraft and UCalgary

- **ArtCraft:** add apps on the ArtCraft page (Super+Space → ARTCRAFT). Each one launches in its own memory-capped scope (default 8 GB), so one big canvas can't freeze the laptop.
- **UCalgary:** put corrections in `~/.config/vanta/fixes.d/` as executable scripts. They run at every login and show ok / fail / off in the panel. The eduroam fix creates the campus Wi‑Fi profile from your UCID.

## If something goes wrong

- **Vanta can't start the login screen:** greetd falls back to a plain text login, so you can still sign in.
- **The desktop fails after you log in:** you get a normal shell instead of a dead screen.
- **The screen freezes:** Vanta gives up after 40 seconds, logs where it was stuck, and the fallback takes over.
- **Logs:** Vanta's messages go to the journal, never onto the screen. Read them with `journalctl -t vanta -b`.
- **Another console:** press Ctrl+Alt+F2 to get a text login on a different console at any time.
