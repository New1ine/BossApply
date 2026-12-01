"""Shared visual theme tokens, widget factories, and UI helpers for BossApply."""
import sys

import customtkinter as ctk

# Color palette
BG = "#F5F7FB"
WHITE = "#FFFFFF"
TEXT = "#162033"
MUTED = "#4B5563"
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
ACCENT_SOFT = "#EAF1FF"
ACCENT_SOFT_HOVER = "#D9E7FF"
SUCCESS = "#16A34A"
SUCCESS_TEXT = "#188264"
DANGER = "#C24141"
DANGER_SOFT = "#FEE2E2"
DANGER_SOFT_HOVER = "#FECACA"
DANGER_TEXT = "#B91C1C"
ERROR_BORDER = "#DC2626"
NEUTRAL_BG = "#F0F2F6"
NEUTRAL_HOVER = "#E1E6EF"
BORDER = "#E5E9F0"
SURFACE = "#F2F5FA"
SEGMENT_BG = "#E9EDF3"
SEGMENT_HOVER = "#DFE5EE"
SUCCESS_SOFT = "#DCFCE7"
LOG_BG = "#EDF2F8"

# Font sizes
FS_CAPTION = 12
FS_BODY = 13
FS_INPUT = 14
FS_TITLE = 15
FS_BRAND = 17


def primary_button(parent, **kw):
    defaults = dict(fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=WHITE)
    defaults.update(kw)
    return ctk.CTkButton(parent, **defaults)


def secondary_button(parent, **kw):
    defaults = dict(fg_color=ACCENT_SOFT, hover_color=ACCENT_SOFT_HOVER, text_color=ACCENT)
    defaults.update(kw)
    return ctk.CTkButton(parent, **defaults)


def danger_button(parent, **kw):
    defaults = dict(fg_color=DANGER_SOFT, hover_color=DANGER_SOFT_HOVER, text_color=DANGER_TEXT)
    defaults.update(kw)
    return ctk.CTkButton(parent, **defaults)


def segmented_button(parent, **kw):
    defaults = dict(
        fg_color=SEGMENT_BG, unselected_color=SEGMENT_BG,
        unselected_hover_color=SEGMENT_HOVER,
        selected_color=WHITE, selected_hover_color=WHITE,
        text_color=TEXT, text_color_disabled=MUTED,
    )
    defaults.update(kw)
    return ctk.CTkSegmentedButton(parent, **defaults)


def card(parent):
    frame = ctk.CTkFrame(parent, fg_color=WHITE, corner_radius=14, border_width=1, border_color=BORDER)
    frame.pack(fill="x", pady=(0, 12))
    return frame


def section_title(parent, text):
    label = ctk.CTkLabel(parent, text=text, font=ctk.CTkFont(size=FS_TITLE, weight="bold"), text_color=TEXT)
    label.pack(anchor="w", padx=18, pady=(14, 8))
    return label


def bind_textbox_scroll(textbox):
    """Isolate mouse-wheel scrolling to a CTkTextbox so outer CTkScrollableFrame doesn't scroll."""
    inner = textbox._textbox

    def _on_wheel(event):
        if sys.platform == "darwin":
            delta = -int(event.delta)
        else:
            delta = -int(event.delta / 120) if event.delta else 0
            if delta == 0 and event.delta:
                delta = -1 if event.delta > 0 else 1
        if delta:
            inner.yview_scroll(delta, "units")
        return "break"

    def _on_linux_scroll(units):
        def _handler(_event):
            inner.yview_scroll(units, "units")
            return "break"
        return _handler

    inner.bind("<MouseWheel>", _on_wheel)
    if not sys.platform.startswith("win") and sys.platform != "darwin":
        inner.bind("<Button-4>", _on_linux_scroll(-1))
        inner.bind("<Button-5>", _on_linux_scroll(1))


def bind_dynamic_wrap(label, parent, pad=36):
    """Dynamically update CTkLabel wraplength from parent width minus horizontal padding."""
    last = [None]

    def _update(event=None):
        width = event.width if event is not None else parent.winfo_width()
        if width <= 1:
            return
        scale = ctk.ScalingTracker.get_widget_scaling(label) or 1.0
        target = max(120, int(width / scale) - pad)
        if target != last[0]:
            last[0] = target
            label.configure(wraplength=target)

    parent.bind("<Configure>", _update, add="+")
