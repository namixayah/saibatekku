#!/usr/bin/env python3
"""Vanta artwork, shared by the HUD, the login screen and the boot images.

Everything is drawn in a 1280x800 design space (the Dell 14 Plus panel at 200%).
CLI: art.py OUT.png WIDTH HEIGHT [boot|bar]  -> renders boot/splash images.
"""
import math, sys, cairo

C, A, DIM, BG = (.31, .84, .94), (.94, .64, .24), (.56, .66, .71), (.004, .012, .016)
FONT = 'JetBrains Mono'


def slots(W, H):
    """The three window frames: centre, top-right (docs), bottom-right (logs)."""
    k = W / 1280
    return [tuple(round(v * k) for v in r) for r in ((290, 118, 480, 566), (842, 150, 410, 282), (842, 476, 410, 250))]


def text(cr, x, y, s, size=10, col=DIM, align=0.0, alpha=1.0):
    cr.select_font_face(FONT); cr.set_font_size(size)
    cr.set_source_rgba(*col, alpha); cr.move_to(x - cr.text_extents(s).x_advance * align, y); cr.show_text(s); cr.new_path()


def stroke(cr, col, alpha=1.0, width=1.0, dash=()):
    cr.set_source_rgba(*col, alpha); cr.set_line_width(width); cr.set_dash(dash); cr.stroke(); cr.set_dash(())


def ellipse(cr, x, y, rx, ry):
    cr.save(); cr.translate(x, y); cr.scale(1, ry / rx); cr.new_sub_path(); cr.arc(0, 0, rx, 0, 2 * math.pi); cr.restore()


def emblem(cr, x, y, r):
    """The Vanta mark: two offset hexagons around a ringed core."""
    for rr, rot, alpha, w in ((r, 0, 1, 2), (r * .7, 30, .6, 1.2)):
        for i in range(7):
            t = math.radians(60 * i - 90 + rot)
            (cr.move_to if i == 0 else cr.line_to)(x + rr * math.cos(t), y + rr * math.sin(t))
        stroke(cr, C, alpha, w)
    cr.arc(x, y, r * .28, 0, 2 * math.pi); stroke(cr, A, 1, 1.5)
    cr.arc(x, y, r * .1, 0, 2 * math.pi); cr.set_source_rgb(*C); cr.fill()


def platform(cr, x, y, r):
    """Emblem standing on perspective rings, with the amber call-out."""
    ellipse(cr, x, y + r * 1.05, r * 1.6, r * .48); stroke(cr, A, .5)
    ellipse(cr, x, y + r * 1.05, r * 1.2, r * .35); stroke(cr, C, .45, 1, (2, 5))
    ellipse(cr, x, y + r * 1.05, r * .8, r * .22); stroke(cr, C, .7)
    emblem(cr, x, y, r)
    cr.move_to(x + r * .9, y - r * .3); cr.line_to(x + r * 1.3, y - r * .7); cr.line_to(x + r * 1.9, y - r * .7); stroke(cr, A, .85)
    for i, s in enumerate(('VANTA_SYS //', 'NATIVE_DELL14 //', 'ARC_KERNEL')):
        text(cr, x + r * 1.3, y - r * .7 + 14 + i * 13, s, 9, A)


def ruler(cr, status, W=1280):
    """Curved heading ruler across the top, with the status line under it."""
    x0, x1, top, sag = W * .26, W * .74, 44, 26
    y = lambda x: top - sag * (1 - ((x - W / 2) / (x1 - W / 2)) ** 2)
    cr.move_to(x0, top); cr.curve_to(x0 + 100, y(x0 + 100) - 9, x1 - 100, y(x1 - 100) - 9, x1, top); stroke(cr, C, .55)
    for i in range(int((x1 - x0) / 10) + 1):
        x = x0 + i * 10; big = i % 5 == 0
        cr.move_to(x, y(x)); cr.line_to(x, y(x) + (7 if big else 3.5)); stroke(cr, C, .8 if big else .4)
        if i % 10 == 0:
            text(cr, x, y(x) + 18, f'{int((x - W / 2) / (x1 - W / 2) * 330)}°', 7.5, DIM, .5, .8)
    cr.move_to(W / 2, 10); cr.line_to(W / 2, 26); stroke(cr, A, 1, 2)
    text(cr, W / 2, 66, status, 10, C, .5)


def orbit(cr, x, y):
    cr.save(); cr.translate(x, y); cr.rotate(math.radians(-12))
    for rx, ry, a, d in ((80, 34, .55, ()), (58, 24, .8, ()), (36, 15, .5, (3, 4))):
        ellipse(cr, 0, 0, rx, ry); stroke(cr, C, a, 1, d)
    cr.restore()
    cr.arc(x, y, 7, 0, 2 * math.pi); stroke(cr, C, .9)
    cr.arc(x - 48, y + 42, 14, 0, 2 * math.pi); stroke(cr, C, .7)
    for dx, dy, col in ((72, -18, A), (-56, 14, C), (40, -26, A)):
        cr.arc(x + dx, y + dy, 2.5, 0, 2 * math.pi); cr.set_source_rgb(*col); cr.fill()


def brackets(cr, x, y, w, h, col=C):
    """Crosshair corners and edge notches around a window frame."""
    for cx, cy, dx, dy in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
        cr.move_to(cx, cy + dy * 14); cr.line_to(cx, cy); cr.line_to(cx + dx * 14, cy); stroke(cr, col, 1, 1.5)
        px, py = cx - dx * 10, cy - dy * 10
        cr.move_to(px - 5, py); cr.line_to(px + 5, py); cr.move_to(px, py - 5); cr.line_to(px, py + 5); stroke(cr, col, .7)
    for yy in (y, y + h):
        cr.move_to(x + w / 2 - 6, yy); cr.line_to(x + w / 2 + 6, yy); stroke(cr, col, 1, 2)


def connectors(cr, S, tree_x=222):
    """Glowing strands: file tree -> centre frame -> docs and logs frames."""
    (x0, y0, w0, h0), (x1, y1, w1, h1), (x2, y2, w2, h2) = S
    lin, rout = (x0, y0 + h0 * .5), (x0 + w0, y0 + h0 * .46)
    for i, yy in enumerate(range(300, 760, 26)):
        cr.move_to(tree_x, yy); cr.curve_to(tree_x + 36, yy, tree_x + 32, lin[1], *lin); stroke(cr, A if i % 3 == 0 else C, .3)
    for yy, col, (x, y, h) in [(t, A, (x1, y1, h1)) for t in range(30, int(h1) - 20, 22)] + [(t, C, (x2, y2, h2)) for t in range(30, int(h2) - 20, 24)]:
        cr.move_to(*rout); cr.curve_to(rout[0] + 38, rout[1], x - 38, y + yy, x, y + yy); stroke(cr, col, .32)
    for px, py in (lin, rout):
        cr.arc(px, py, 7, 0, 2 * math.pi); cr.set_source_rgb(*BG); cr.fill_preserve(); stroke(cr, C)
        cr.arc(px, py, 2.5, 0, 2 * math.pi); cr.set_source_rgb(*C); cr.fill()


def bottom(cr, items, W=1280, H=800):
    s = '  •  '.join(items); cr.select_font_face(FONT); cr.set_font_size(10.5)
    w = cr.text_extents(s).x_advance + 36; x = (W - w) / 2
    text(cr, W / 2, H - 22, s, 10.5, C, .5)
    for xx in (x, x + w):
        cr.move_to(xx, H - 38); cr.line_to(xx, H - 16); stroke(cr, C, 1, 2)
    cr.move_to(W * .27, H - 10); cr.line_to(W * .73, H - 10); stroke(cr, C, .35)


def boot_scene(cr, W, H, line=''):
    """Bootloader / splash / login background: one picture so they flow together."""
    k = W / 1280; cr.set_source_rgb(*BG); cr.paint(); cr.scale(k, H / 800)
    ruler(cr, line or 'VANTA // DELL_14_PLUS // 16GB // INTEL_ARC')
    for r, a, d in ((300, .07, ()), (230, .12, (2, 10)), (160, .18, ())):
        cr.arc(640, 300, r, 0, 2 * math.pi); stroke(cr, C, a, 1, d)
    emblem(cr, 640, 300, 70)
    text(cr, 640, 420, 'V A N T A', 26, C, .5)
    orbit(cr, 1180, 84)


if __name__ == '__main__':
    out, W, H = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H); cr = cairo.Context(surf)
    if sys.argv[4:] == ['bar']:
        cr.set_source_rgb(*C); cr.paint()
    else:
        boot_scene(cr, W, H)
    surf.write_to_png(out)
