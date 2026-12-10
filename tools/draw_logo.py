"""Eigenes Icon für die Integration – kein Proxmox-Logo, keine X-Form."""
import math, sys
import cairocffi as cairo

ORANGE = (0.93, 0.47, 0.10)
ORANGE_DARK = (0.80, 0.38, 0.05)

def rrect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()

def draw_icon(cr, s, dark):
    """Auf Fläche s×s zeichnen (Ursprung oben links)."""
    body = (0.86, 0.87, 0.89) if dark else (0.17, 0.18, 0.20)
    slot = (0.24, 0.25, 0.28) if dark else (0.30, 0.31, 0.34)
    led_off = (0.55, 0.56, 0.60) if dark else (0.55, 0.56, 0.60)
    u = s / 256.0
    # Server-Gehäuse
    rrect(cr, 18*u, 22*u, 188*u, 190*u, 26*u)
    cr.set_source_rgb(*body); cr.fill()
    # drei Einschübe = Host mit VMs/CTs
    for i in range(3):
        y = (42 + i * 56) * u
        rrect(cr, 36*u, y, 152*u, 40*u, 9*u)
        cr.set_source_rgb(*slot); cr.fill()
        # oranger Statusbalken links
        rrect(cr, 46*u, y + 11*u, 46*u, 18*u, 5*u)
        cr.set_source_rgb(*ORANGE); cr.fill()
        # zwei LEDs rechts
        for j, on in enumerate((True, i != 2)):
            cr.arc((158 + j * 18) * u, y + 20*u, 6*u, 0, 2*math.pi)
            cr.set_source_rgb(*((0.35, 0.80, 0.45) if on else led_off)); cr.fill()
    # Badge unten rechts: Kreispfeil (Updates/Backups)
    cx, cy, r = 196*u, 196*u, 50*u
    cr.arc(cx, cy, r + 7*u, 0, 2*math.pi)
    cr.set_source_rgb(*((0.13, 0.14, 0.16) if dark else (1, 1, 1))); cr.fill()
    cr.arc(cx, cy, r, 0, 2*math.pi)
    cr.set_source_rgb(*ORANGE); cr.fill()
    cr.set_source_rgb(1, 1, 1)
    cr.set_line_width(11*u); cr.set_line_cap(cairo.LINE_CAP_ROUND)
    ar = 27*u
    a0, a1 = math.radians(-60), math.radians(225)
    cr.arc(cx, cy, ar, a0, a1); cr.stroke()
    # Pfeilspitze am Ende (a1), tangential im Uhrzeigersinn
    ex, ey = cx + ar*math.cos(a1), cy + ar*math.sin(a1)
    tx, ty = -math.sin(a1), math.cos(a1)      # Tangente
    nx, ny = math.cos(a1), math.sin(a1)       # Normale
    L, W = 20*u, 15*u
    cr.move_to(ex + tx*L*0.75, ey + ty*L*0.75)
    cr.line_to(ex + nx*W - tx*L*0.35, ey + ny*W - ty*L*0.35)
    cr.line_to(ex - nx*W - tx*L*0.35, ey - ny*W - ty*L*0.35)
    cr.close_path(); cr.fill()

def icon(path, size, dark):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surf)
    draw_icon(cr, size, dark)
    surf.write_to_png(path)

def logo(path, height, dark):
    h = height
    # Breite aus den Texten berechnen
    probe = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
    probe.select_font_face("Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    probe.set_font_size(h * 0.42)
    w1 = probe.text_extents("PVE Manager")[4]
    probe.select_font_face("Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
    probe.set_font_size(h * 0.17)
    w2 = probe.text_extents("für Proxmox VE · Updates · Backups")[4]
    width = int(h * 1.10 + max(w1, w2) + h * 0.05)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, h)
    cr = cairo.Context(surf)
    draw_icon(cr, h, dark)
    text = (0.93, 0.94, 0.95) if dark else (0.13, 0.14, 0.16)
    cr.select_font_face("Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    cr.set_font_size(h * 0.42)
    cr.move_to(h * 1.08, h * 0.56)
    cr.set_source_rgb(*text); cr.show_text("PVE")
    x = cr.get_current_point()[0]
    cr.set_source_rgb(*ORANGE); cr.show_text(" Manager")
    cr.select_font_face("Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
    cr.set_font_size(h * 0.17)
    cr.move_to(h * 1.10, h * 0.84)
    cr.set_source_rgb(*((0.70, 0.71, 0.74) if dark else (0.40, 0.41, 0.44)))
    cr.show_text("für Proxmox VE · Updates · Backups")
    surf.write_to_png(path)

out = sys.argv[1]
for dark, pre in ((False, ""), (True, "dark_")):
    icon(f"{out}/{pre}icon.png", 256, dark)
    icon(f"{out}/{pre}icon@2x.png", 512, dark)
    logo(f"{out}/{pre}logo.png", 128, dark)
    logo(f"{out}/{pre}logo@2x.png", 256, dark)
