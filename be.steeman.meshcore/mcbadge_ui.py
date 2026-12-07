# Shared UI building blocks for the MeshCore app (LVGL 9 on MicroPythonOS).
#
# Everything here needs lvgl and mpos, so nothing off-badge imports it; tools/check_app.py
# only compiles it. The screens themselves live in meshcore.py.
#
# Buttons and list rows are always real LVGL buttons: they answer to the joystick (focus ring
# + A), and to a tap on the touch screen. X is the system's back button; MENU opens the system
# drawer unless a screen takes it over (see meshcore.py, onResume).

import os

import lvgl as lv
from mpos import DisplayMetrics, FontManager, add_focus_border

SMALL_BTN = 32          # width of a row's small buttons (share, trash, ...)
BADGE_W = 34            # room reserved for the unread counter

BTN_BG = 0x39404B        # buttons: a dark neutral, so the theme's accent focus ring reads on them
RED = 0xC0392B           # destructive, and the unread badge
WHITE = 0xFFFFFF
GREEN = 0x2ECC71
GREY = 0x9AA0A6
ACCENT = 0x0070C0        # the selected segment of a toggle

_outline_warned = False
_narrow_font = None


def narrow_font():
    """Chat text in a narrow face: ~57 characters per line instead of Montserrat's 42.

    Archivo Narrow (OFL 1.1, subset to Latin-1, see fonts/OFL.txt), rendered by tiny_ttf.
    """
    global _narrow_font
    if _narrow_font is None:
        try:
            mydir = os.path.dirname(os.path.abspath(__file__))
            font = FontManager.getFont(size=14,
                                       ttf="M:%s/fonts/ArchivoNarrow-Regular.ttf" % mydir)
            # The send marks in a chat line (lv.SYMBOL.OK / CLOSE / REFRESH) are FontAwesome
            # glyphs from LVGL's private-use range. Without this fallback every message
            # renders its delivery tick as an empty box.
            font.fallback = lv.font_montserrat_14
            _narrow_font = font
        except Exception as e:
            print("MeshCore: narrow font unavailable, using montserrat:", repr(e))
            _narrow_font = lv.font_montserrat_14
    return _narrow_font


def focusable(obj):
    """Tag a widget as one of ours (so the tab focus scoping can park it) and give it a focus
    ring that our layout cannot eat.

    The theme marks focus with an OUTLINE, which LVGL draws OUTSIDE the widget's box, and a
    list row is exactly as big as the buttons in it, so the ring would be clipped away. A
    BORDER is drawn inside the widget. add_focus_border also keeps the highlight off
    touch-only use until the joystick is actually moved."""
    global _outline_warned
    obj.add_flag(lv.obj.FLAG.USER_1)
    try:
        obj.set_style_outline_width(0, lv.PART.MAIN | lv.STATE.FOCUS_KEY)
        obj.set_style_outline_width(0, lv.PART.MAIN | lv.STATE.FOCUSED)
    except Exception as e:
        if not _outline_warned:
            _outline_warned = True
            print("MeshCore: could not drop the theme focus outline:", repr(e))
    add_focus_border(obj, width=2)
    return obj


def dark(btn, color=None):
    btn.set_style_bg_color(lv.color_hex(color if color is not None else BTN_BG), 0)
    return focusable(btn)


def bare(obj):
    """A container that draws nothing of its own: no border, no fill, no padding."""
    obj.set_style_pad_all(0, 0)
    obj.set_style_border_width(0, 0)
    obj.set_style_bg_opa(lv.OPA.TRANSP, 0)
    return obj


def hrow(parent, gap=6):
    """A transparent, non-scrolling row container."""
    row = bare(lv.obj(parent))
    row.set_width(lv.pct(100))
    row.set_height(lv.SIZE_CONTENT)
    row.set_flex_flow(lv.FLEX_FLOW.ROW)
    row.set_style_pad_gap(gap, 0)
    row.set_scrollbar_mode(lv.SCROLLBAR_MODE.OFF)
    return row


def label(parent, text, font=None, color=None, width=100, wrap=True):
    lbl = lv.label(parent)
    lbl.set_text(text)
    if wrap:
        lbl.set_long_mode(lv.label.LONG_MODE.WRAP)
    else:
        lbl.set_long_mode(lv.label.LONG_MODE.CLIP)
    if width:
        lbl.set_width(lv.pct(width))
    if font is not None:
        lbl.set_style_text_font(font, lv.PART.MAIN)
    if color is not None:
        lbl.set_style_text_color(lv.color_hex(color), lv.PART.MAIN)
    return lbl


def hint(parent, text, font=None):
    """Grey small print, at the 14 px minimum of NF-7."""
    return label(parent, text, font or lv.font_montserrat_14, GREY)


def button(parent, text, cb=None, grow=0, color=None, font=None, width=None):
    """A dark, focusable button. grow > 0 makes it share a row with its siblings, width is
    for a fixed size in pixels; otherwise it is as wide as its parent."""
    btn = dark(lv.button(parent), color)
    if grow:
        btn.set_flex_grow(grow)
    elif width:
        btn.set_width(width)
    else:
        btn.set_width(lv.pct(100))
    lbl = lv.label(btn)
    lbl.set_text(text)
    if font is not None:
        lbl.set_style_text_font(font, lv.PART.MAIN)
    if cb is not None:
        btn.add_event_cb(lambda e: cb(), lv.EVENT.CLICKED, None)
    return btn


def rows_container(parent):
    """Style a tab as a flex column and return a scrollable child container for rows."""
    parent.set_flex_flow(lv.FLEX_FLOW.COLUMN)
    parent.set_style_pad_all(6, 0)
    parent.set_style_pad_gap(6, 0)
    c = bare(lv.obj(parent))
    c.set_width(lv.pct(100))
    c.set_flex_grow(1)
    c.set_flex_flow(lv.FLEX_FLOW.COLUMN)
    c.set_style_pad_gap(4, 0)
    return c


def badge_label(parent, n):
    """The red unread counter at the right of a row."""
    if not n:
        return None
    bl = lv.label(parent)
    bl.set_width(BADGE_W)
    bl.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
    bl.set_text(str(n) if n < 100 else "99+")
    bl.set_style_bg_color(lv.color_hex(RED), 0)
    bl.set_style_bg_opa(lv.OPA.COVER, 0)
    bl.set_style_text_color(lv.color_hex(WHITE), 0)
    bl.set_style_pad_all(5, 0)
    bl.set_style_radius(12, 0)
    return bl


def list_row(parent, title, on_open, sub=None, badge=0, buttons=(), icon=None, on_focus=None,
             on_long=None):
    """One list row: a name button (tap / A = open), an optional second line, an unread badge
    and optional small buttons.

    buttons: [(symbol, color_or_None, callback)]. Everything stays a real button, so the row
    works with the joystick (focus ring + A) and with a tap. Returns the name button, so the
    caller can put the focus back on it after rebuilding a list.

    on_long: a long press (touch) does this instead of opening: what MENU does for the focused
    row, which a touch user has no other way to reach."""
    row = hrow(parent)
    row.set_flex_align(lv.FLEX_ALIGN.SPACE_BETWEEN, lv.FLEX_ALIGN.CENTER, lv.FLEX_ALIGN.CENTER)
    nb = dark(lv.button(row))
    if buttons or badge:
        # A fixed width, in pixels. With flex-grow the name button's minimum width is the
        # length of its (clipped) title, so a row with small buttons beside it grew wider
        # than the screen and scrolled sideways. The tab has 6 px of padding on each side.
        nb.set_width(DisplayMetrics.width() - 12 - len(buttons) * (SMALL_BTN + 6)
                     - (BADGE_W + 6 if badge else 0))
    else:
        nb.set_flex_grow(1)
    long_done = [False]       # LVGL still sends CLICKED on the release after a long press

    def _clicked(e):
        if long_done[0]:
            long_done[0] = False
            return
        if on_open is not None:
            on_open()

    def _long(e):
        long_done[0] = True
        on_long()

    if on_open is not None or on_long is not None:
        nb.add_event_cb(_clicked, lv.EVENT.CLICKED, None)
    if on_long is not None:
        nb.add_event_cb(_long, lv.EVENT.LONG_PRESSED, None)
    if on_focus is not None:
        nb.add_event_cb(lambda e: on_focus(), lv.EVENT.FOCUSED, None)
    if sub:
        nb.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        nb.set_style_pad_all(6, 0)
        nb.set_style_pad_gap(2, 0)
        label(nb, (icon + " " if icon else "") + title, lv.font_montserrat_14, None, 100, False)
        hint(nb, sub)
    else:
        lbl = label(nb, (icon + " " if icon else "") + title, lv.font_montserrat_14, None, 100)
    badge_label(row, badge)
    for symbol, color, cb in buttons:
        b = focusable(lv.button(row))
        b.set_style_bg_color(lv.color_hex(color if color is not None else BTN_BG), 0)
        b.set_width(SMALL_BTN)
        b.add_event_cb(lambda e, f=cb: f(), lv.EVENT.CLICKED, None)
        lv.label(b).set_text(symbol)
    return nb


def _focused():
    try:
        grp = lv.group_get_default()
        return grp.get_focused() if grp is not None else None
    except Exception:
        return None


def refocus(obj):
    """Give the input focus to a widget. (lv.group_focus_obj(): this LVGL binding's group
    object has no focus_obj method, so a call to that silently does nothing.)"""
    try:
        if obj is not None and obj.is_valid():
            lv.group_focus_obj(obj)
    except Exception as e:
        print("MeshCore: could not move the focus:", repr(e))


def dialog(text, actions, title=None):
    """A message box with one button per action: [(label, callback, color_or_None)].

    The first action gets the focus, so a joystick user presses A for the usual choice, and
    the focus returns to whatever had it once the box closes."""
    prev = _focused()

    def _close(mbox):
        try:
            mbox.close()
        except Exception:
            pass
        refocus(prev)

    mbox = lv.msgbox()
    mbox.set_width(DisplayMetrics.pct_of_width(90))
    if title:
        mbox.add_title(title)
    mbox.add_text(text)
    # Three buttons fit side by side on 320 px; more go in rows of three of their own, above
    # the message box's own footer.
    bottom = list(actions)
    if len(actions) > 3:
        holder = None
        try:
            holder = mbox.get_content()
        except Exception as e:
            print("MeshCore: dialog row skipped:", repr(e))
        if holder is not None:
            first = None
            for i in range(0, len(actions), 3):
                row = hrow(holder)
                row.set_width(lv.pct(100))
                for text_, cb, color in actions[i:i + 3]:
                    b = button(row, text_, lambda f=cb: (_close(mbox), f() if f else None),
                               grow=1, color=color)
                    if first is None:
                        first = b
            refocus(first)
            return mbox
    first = None
    for text_, cb, color in bottom:
        b = mbox.add_footer_button(text_)
        if color is not None:
            b.set_style_bg_color(lv.color_hex(color), 0)
        focusable(b)
        b.add_event_cb(lambda e, f=cb: (_close(mbox), f() if f else None), lv.EVENT.CLICKED, None)
        if first is None:
            first = b
    refocus(first)
    return mbox


def confirm(text, on_yes, yes="OK", no="Cancel", title=None):
    return dialog(text, [(yes, on_yes, None), (no, None, None)] if no else [(yes, on_yes, None)],
                  title)


def notice(text, title=None):
    return dialog(text, [("OK", None, None)], title)


def menu(title, items):
    """A context menu: items is [(label, callback)], plus a Cancel button."""
    return dialog("", [(lbl, cb, None) for lbl, cb in items] + [("Cancel", None, None)], title)


# --- chat rendering --------------------------------------------------------- #
# A chat is one big wrapped label, so the "unread" divider is a text line and "scroll to it"
# means scrolling the message area to that line's y (get_letter_pos gives it, wrapping and all).
# read_count is frozen when the chat opens, so the line stays put while you read.
UNREAD_LINE = "---------- new ----------"


def chat_text(msgs, read_count, fmt):
    """Render message lines, with the divider after the first read_count messages.

    Returns (text, divider_char) where divider_char is the character index the divider line
    starts at, or -1 when there is no divider (nothing unread, or nothing read)."""
    lines = []
    divider = -1
    for i, m in enumerate(msgs):
        if i == read_count and 0 < i < len(msgs):
            divider = sum(len(line) + 1 for line in lines)
            lines.append(UNREAD_LINE)
        lines.append(fmt(m))
    return "\n".join(lines), divider


def show_chat(lbl, area, text, divider, scroll):
    lbl.set_text(text)
    if area is None:
        return
    try:
        if divider < 0:
            area.scroll_to_y(0x7FFFFFFF, False)     # all read: follow the newest (clamped)
        elif scroll:
            area.update_layout()                    # wrapping must be settled before we ask
            pos = lv.point_t()
            lbl.get_letter_pos(divider, pos)
            area.scroll_to_y(max(0, pos.y - 4), False)
    except Exception as e:
        print("MeshCore: chat scroll skipped:", repr(e))


def send_mark(m, ok_key):
    """Delivery state of one of our own messages, as a trailing symbol.

    ok_key is what counts as proof: a DM is "delivered" when the recipient's ack comes back; a
    channel message is "confirmed" when we hear a repeater re-flood it (channels have no
    acks). In between, a resend in flight shows the refresh symbol, and a message we gave up
    on shows a cross."""
    if m.get(ok_key):
        return " " + lv.SYMBOL.OK
    if m.get("failed"):
        return " " + lv.SYMBOL.CLOSE
    if m.get("attempt"):
        return " " + lv.SYMBOL.REFRESH
    return ""


def ago(seconds):
    """"5 min ago" / "just now" / "3 h ago"."""
    if seconds is None:
        return ""
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return "%d min ago" % (seconds // 60)
    if seconds < 86400:
        return "%d h ago" % (seconds // 3600)
    return "%d d ago" % (seconds // 86400)
