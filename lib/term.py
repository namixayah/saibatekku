#!/usr/bin/env python3
"""vanta-term: VTE terminal in the Vanta palette. Usage: vanta-term [-e command...]
Ctrl+Shift+C / Ctrl+Shift+V copy and paste."""
import os, sys, gi
gi.require_version('Gtk', '3.0'); gi.require_version('Vte', '2.91')
from gi.repository import Gtk, Gdk, Vte, GLib, Pango

def rgba(h): c = Gdk.RGBA(); c.parse(h); return c
PALETTE = ['#0B1418', '#FF6B6B', '#6EE7A8', '#F0A43C', '#4FD6F0', '#B78CFF', '#7FE3F5', '#C9DCE3',
           '#3E5964', '#FF8F8F', '#9BF0C4', '#F7C987', '#9BEAF8', '#D3B8FF', '#BFF3FB', '#FFFFFF']
argv = [os.environ.get('SHELL', '/bin/bash')]
if '-e' in sys.argv:   # run a command and keep the window open to read its output
    argv = ['/bin/sh', '-c', ' '.join(sys.argv[sys.argv.index('-e') + 1:]) + '; printf "\\n[enter] close"; read _']

t = Vte.Terminal()
t.set_colors(rgba('#C9DCE3'), rgba('#010304'), [rgba(c) for c in PALETTE])
t.set_color_cursor(rgba('#F0A43C')); t.set_font(Pango.FontDescription('JetBrains Mono 10')); t.set_scrollback_lines(20000)
t.spawn_async(Vte.PtyFlags.DEFAULT, os.path.expanduser('~'), argv, None, GLib.SpawnFlags.SEARCH_PATH, None, None, -1, None, None)

def keys(_, e):
    both = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
    if e.state & both == both:
        k = Gdk.keyval_name(e.keyval).lower()
        if k == 'c': t.copy_clipboard_format(Vte.Format.TEXT); return True
        if k == 'v': t.paste_clipboard(); return True
    return False

css = Gtk.CssProvider(); css.load_from_data(b'vte-terminal { padding: 10px; }')
Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
t.connect('key-press-event', keys); t.connect('child-exited', lambda *_: Gtk.main_quit())
w = Gtk.Window(title='vanta-term'); w.add(t); w.connect('destroy', Gtk.main_quit); w.show_all(); Gtk.main()
