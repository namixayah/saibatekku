#!/bin/bash
# Install Vanta on an Arch Linux base (Dell 14 Plus, Core Ultra Series 2, Intel Arc, 2560x1600).
# Re-runnable. Run from a TTY or an existing session:  sudo ./install.sh
set -e
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
cd "$(dirname "$(readlink -f "$0")")"

echo ">> packages"
pacman -S --needed --noconfirm \
  linux linux-firmware mesa vulkan-intel intel-media-driver \
  libinput libxkbcommon seatd python python-cairo ttf-jetbrains-mono \
  greetd networkmanager bluez bluez-utils brightnessctl power-profiles-daemon plymouth \
  xorg-xwayland xorg-xsetroot python-xlib \
  pkgconf   # Xwayland: only for X11-only apps, on demand
command -v cargo >/dev/null || pacman -S --needed --noconfirm rust   # builds the compositor (skip if rustup is there)

# pyte (terminal emulation): from the repos if packaged, else from PyPI
pacman -S --needed --noconfirm python-pyte 2>/dev/null ||
  { pacman -S --needed --noconfirm python-pip && pip install --break-system-packages pyte; }

echo ">> compositor (Rust; the first build takes a few minutes)"
cargo build --release --locked --manifest-path comp/Cargo.toml
install -m755 comp/target/release/vanta /usr/bin/vanta

echo ">> vanta files"
install -d /usr/lib/vanta /usr/share/vanta/fixes.d
rm -f /usr/lib/vanta/seat.py /etc/X11/xorg.conf.d/20-vanta.conf   # left over from older Vanta versions
install -m755 lib/shell.py lib/art.py lib/wm.py lib/session lib/xapp lib/fixes.sh /usr/lib/vanta/
install -m755 fixes.d/*.sh /usr/share/vanta/fixes.d/
install -m755 bin/vanta-audio-fix /usr/local/bin/
install -Dm644 conf/greetd.toml /etc/greetd/config.toml
getent passwd greeter >/dev/null || useradd -r -M -s /usr/bin/nologin greeter
# No `input` or `video` groups: logind grants the GPU, keyboard and touchpad to the compositor of the
# session on screen only (through libseat). Undo the group grant from older Vanta versions:
gpasswd -d greeter video 2>/dev/null || true
for u in greeter ${SUDO_USER:-}; do gpasswd -d "$u" input 2>/dev/null || true; done

echo ">> boot splash (same art as the login screen)"
P=/usr/share/plymouth/themes/vanta; install -d $P
install -m644 boot/plymouth/vanta.plymouth boot/plymouth/vanta.script $P/
python3 lib/art.py $P/splash.png 2560 1600 && python3 lib/art.py $P/bar.png 8 8 bar
plymouth-set-default-theme vanta
grep -q '^HOOKS=.*plymouth' /etc/mkinitcpio.conf || sed -i '/^HOOKS=/s/\b\(systemd\|udev\)\b/& plymouth/' /etc/mkinitcpio.conf

echo ">> bootloader theme"
if [ -f /etc/default/grub ]; then
  G=/usr/share/grub/themes/vanta; install -d $G; install -m644 boot/grub/theme.txt $G/
  python3 lib/art.py $G/bg.png 2560 1600
  grub-mkfont -s 24 -o $G/mono.pf2 /usr/share/fonts/TTF/JetBrainsMono-Regular.ttf
  sed -i '/^GRUB_THEME=/d; /^GRUB_GFXMODE=/d' /etc/default/grub
  printf 'GRUB_THEME="%s/theme.txt"\nGRUB_GFXMODE=2560x1600,auto\n' $G >> /etc/default/grub
  grep -q 'splash' /etc/default/grub || sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT="/&quiet splash /' /etc/default/grub
  grub-mkconfig -o /boot/grub/grub.cfg
else
  echo "   GRUB not found: theme skipped. Add 'quiet splash' to your kernel command line for the splash."
fi

echo ">> audio fixes for Core Ultra Series 2"
/usr/local/bin/vanta-audio-fix sof     # also rebuilds the initramfs (picks up the plymouth hook)

echo ">> services"
systemctl disable getty@tty1 2>/dev/null || true
systemctl enable greetd NetworkManager bluetooth power-profiles-daemon
echo "Done. Reboot to start Vanta."
