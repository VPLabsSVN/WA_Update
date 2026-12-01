"""Tropicarium central UI theme. Edit RGB values HERE, then restart kiosk.

Each entry is an RGB triplet normalized 0.0..1.0. Opacity remains controlled
by the individual Kivy widget so status and overlays keep existing behavior.
The photos back.png/back2.png are independent and are NOT changed here.
"""
COLORS = {
    # Dark forest over the brighter green floral background
    "screen_overlay": (0.015, 0.105, 0.045),
    "header_band":    (0.035, 0.210, 0.080),
    "footer_band":    (0.040, 0.240, 0.085),

    # Buttons: normal / hover / pressed / disabled
    "button_normal":  (0.075, 0.285, 0.120),
    "button_hover":   (0.115, 0.395, 0.160),
    "button_pressed": (0.045, 0.205, 0.090),
    "button_disabled":(0.255, 0.350, 0.265),

    # Highlights work on dark-green buttons and bright green imagery
    "accent_border":  (0.740, 0.910, 0.245),
    "accent_text":    (0.905, 0.980, 0.665),
    "accent_fill":    (0.215, 0.480, 0.175),
    "accent_generic": (0.500, 0.780, 0.235),
    # V19 — navigation label and clearly readable input fields
    "home_text": (0.105, 0.250, 0.105),
    "input_fill": (0.018, 0.112, 0.042),
    "input_border": (0.485, 0.730, 0.320),
    "input_text": (0.975, 1.000, 0.955),
    "input_hint": (0.820, 0.920, 0.785),

}

def rgba(key, alpha=1.0):
    """Return a Kivy-ready 4-channel tuple for a named color."""
    color = COLORS[key]
    return (color[0], color[1], color[2], float(alpha))
