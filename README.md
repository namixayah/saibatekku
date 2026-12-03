# Vanta

A fully custom desktop for the **Dell 14 Plus** (2560×1600, 16 GB RAM, Intel Core Ultra Series 2 with Intel Arc graphics).
Bootloader, boot splash, login, desktop, terminal and every settings page share one look, drawn by the same code.

![desktop](docs/desktop-preview.png)

## What's in it

| Part | File | What it does |
|---|---|---|
| Compositor | `comp/` (Rust, Smithay) | Owns the screen and input. Draws everything on the GPU and runs apps (Firefox, etc.) as Wayland windows **inside Vanta's frames**. |
| Shell | `lib/shell.py` | The HUD: terminals, launcher, quick settings, every settings page, and the login screen (`--greeter`). Tells the compositor where each app goes. |
| Artwork | `lib/art.py` | Ruler, emblem, orbit, crosshair frames and connectors. Used live by the shell and to render the boot images. |
| Boot | `boot/grub`, `boot/plymouth` | GRUB theme and Plymouth splash. Same artwork, so boot → splash → login → desktop is one picture. |
| Audio | `bin/vanta-audio-fix` | Fixes for Intel Core Ultra Series 2 audio (see below). |
| UCalgary | `lib/fixes.sh`, `fixes.d/` | Corrections layer: each fix is a script that runs at login and can be switched off on the UCalgary page. |
| X11-only apps | `lib/xapp`, `lib/wm.py` | A private Xwayland for apps with no Wayland support. It shows up as one window in a frame and exits with the app. |

## How it fits together

```
 panel + GPU (DRM/KMS)    keyboard / touchpad (libinput)
          ▲                          │
          │   vanta (Rust compositor, Wayland)
          │     ├─ HUD layer  ◄── shared memory ── shell.py (cairo)
          │     └─ app windows ◄── Wayland ─────── Firefox, Krita, foot…
```

- **`vanta`** is a small Wayland compositor. It opens the GPU, the panel and the input devices, composites with OpenGL ES on the Intel Arc GPU, and flips on vblank.
- **`shell.py`** draws the HUD with cairo into a shared-memory buffer, and the compositor shows it as one GPU texture over the apps. The two talk over a socket: the shell sends "put app 2 in this rectangle, give it focus", and the compositor sends keys, clicks and window titles.
- **Apps** are ordinary Wayland clients. Firefox, GTK, Qt, SDL and Electron apps are pointed at Wayland automatically, so they draw on the GPU with no X server, and Vanta's frame is their window border. Apps that only speak X11 (ArtCraft toggle **X11**) get a private Xwayland inside a frame.
- **Keys:** Super+anything always goes to Vanta. Other keys go to the app in the focused frame, or to the HUD when no app has focus (terminals, settings, login).

**Secure input (no keylogging hole).** Vanta does *not* put you in the `input` or `video` group, which would let any program you run read every keystroke from `/dev/input`. The compositor asks logind (through libseat) for the GPU, keyboard and touchpad. logind gives them only to the session that is on screen and takes them back the moment it isn't (switching TTY or user). Apps only get the keys Vanta passes to the window that has focus, the normal Wayland rule.

**Adjustable frames:** drag a frame's top edge to move it, and its bottom-right corner to resize it; apps inside resize with it. Frames snap to an 8 px grid and are remembered per user. Super+R resets the layout. Super+F expands the active frame across the HUD.

Every ArtCraft app runs in its own memory-capped scope, so one big canvas can't freeze 16 GB.

### Try it without rebooting

On any Linux desktop (X11 or Wayland), after building with `cargo build --release --manifest-path comp/Cargo.toml`:

```bash
VANTA_HUD=lib/shell.py VANTA_SIZE=1280x800 comp/target/release/vanta --nested
```

Add `--greeter` to see the login screen. Vanta runs in a window; apps you start from its terminals open inside it.

## Install (Arch Linux base)

On an existing Arch install, from this folder:

```bash
sudo ./install.sh
```

To update later, from the same folder:

```bash
sudo ./update.sh
```

This installs the packages, builds the compositor (a few minutes the first time), sets the boot theme and splash, applies the audio fixes, removes your user and the greeter from the `input` and `video` groups if they were in them (logind gives the active session the screen and keyboard instead), and enables `greetd`, NetworkManager, Bluetooth and power profiles. Reboot afterwards.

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

Either way, `install.sh` runs as root inside the new system, so no `sudo` is needed. To update later, run `sudo /opt/vanta/update.sh`. It pulls the latest code and runs `install.sh` again, which rebuilds the compositor. Log out and back in afterwards (reboot if the boot theme or audio fixes changed).

## Keys

Ctrl+Alt+F1–F12 switch text consoles as usual (Vanta passes them to logind, since the kernel ignores them while Vanta owns the screen). Keys without Super go to the app in the focused frame.

| Keys | Action |
|---|---|
| Super+Enter | new terminal |
| Super+Space (or click the emblem) | launcher: apps, settings pages, commands |
| Super+Tab / Super+1–9 | switch view (terminals and apps) |
| Super+F | focus mode |
| Super+R | reset frame layout |
| Super+Q | close view (asks the app to close) |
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
- **The shell freezes or crashes:** the compositor exits with it, and the fallback takes over. A hung shell gives up after 40 seconds and logs where it was stuck.
- **An app misbehaves in Wayland mode:** set its ArtCraft toggle to **X11**, which runs it in its own Xwayland instead.
- **Logs:** Vanta's messages go to the journal, never onto the screen. Read them with `journalctl -t vanta -b`.
- **Another console:** press Ctrl+Alt+F2 to get a text login on a different console at any time.
