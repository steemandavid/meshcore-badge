# One conversation (a channel, or a DM with a contact): the chat screen of the MeshCore app.
#
# A separate module from meshcore.py so that screen stays readable; it needs the same imports
# and is only ever loaded by the app (never off-badge).

import lvgl as lv

from mpos import Activity, Intent, MposKeyboard, InputManager

from mcbadge_manager import MeshCoreManager, check_text, MAX_TEXT_LEN
import mcbadge_channel
import mcbadge_clock
from mcbadge_ui import (GREY, ACCENT, narrow_font, focusable, bare, hrow, label, hint, button,
                         refocus, dialog, notice, send_mark)


# Set by meshcore.py once its screens exist (it imports this module, so this module cannot
# import QuickPickActivity back from it). A lazy "from mcbadge import ..." inside a method
# does not work on the badge: the app's folder is no longer on the import path by then.
QUICK_PICK_ACTIVITY = None


class ChatActivity(Activity):
    """A conversation: the messages, an input line, and Quick / Keyboard / Send.

    The messages are rows: a line per day, a line between read and unread messages, and one
    button per message (A or a tap shows its details: time, signal, hops, and for one of our
    own messages whether to send it again or stop waiting for its confirmation).

    The same screen serves channels and DMs; the subclasses say which (is_dm)."""

    is_dm = False
    MAX_ROWS = 80            # messages on screen at once (the newest ones)

    def __init__(self):
        super().__init__()
        self.key = None            # channel name, or the contact's public key
        self.title = ""
        self.manager = None
        self.msg_area = None
        self.input_ta = None
        self.counter = None
        self.send_btn = None
        self.keyboard = None
        self._read_count = 0        # messages already read when this chat was opened
        self._scroll_pending = False
        self._sub = None
        self._rows = []             # the message buttons on screen
        self._row_msgs = []         # the message dict of each row (same order)
        self._row_lbls = []         # the label of each row, and the text it shows
        self._row_days = []         # the date line made just before a row, or None
        self._hidden_lbl = None     # "(the oldest N messages are not shown)"
        self._shown_n = -1          # how many messages those rows were built from
        self._last_day = None
        self._divider = None        # the "new" line, while there is one
        self._follow = True         # the list is at its bottom: keep following new messages

    def onCreate(self):
        intent = self.getIntent()
        extras = (intent.extras if intent is not None else {}) or {}
        m = MeshCoreManager.get_instance()
        if self.is_dm:
            self.key = extras.get("pubkey")
            self.title = extras.get("name") or ""
            if self.key and not self.title:
                entry = m.get_contact(self.key) or m.get_node(self.key) or {}
                self.title = entry.get("name") or self.key[:2]
        else:
            self.key = extras.get("channel", "Public")
            self.title = self.key

        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)

        head = hrow(col)
        t = label(head, self.title, lv.font_montserrat_16, None, 0, False)
        t.set_flex_grow(1)
        self.counter = label(head, "", lv.font_montserrat_14, GREY, 0, False)

        msg_area = lv.obj(col)
        msg_area.set_width(lv.pct(100))
        msg_area.set_flex_grow(1)
        msg_area.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        msg_area.set_style_pad_all(4, 0)
        msg_area.set_style_pad_gap(2, 0)
        # LVGL 9 calls the scroll event SCROLL (it was SCROLLED in 8); this binding has no SCROLLED.
        scroll_event = getattr(lv.EVENT, "SCROLL", None)
        if scroll_event is not None:
            msg_area.add_event_cb(lambda e: self._on_scroll(), scroll_event, None)
        self.msg_area = msg_area

        self.input_ta = lv.textarea(col)
        self.input_ta.set_placeholder_text("Message %s..." % self.title)
        self.input_ta.set_one_line(True)
        self.input_ta.set_width(lv.pct(100))
        draft = MeshCoreManager.get_instance().get_draft(self.key)
        if draft:
            self.input_ta.set_text(draft)          # what you were typing when you left
        self.input_ta.set_max_length(self._limit())    # the counter shows how much is left
        self.input_ta.add_event_cb(lambda e: self._update_counter(), lv.EVENT.VALUE_CHANGED, None)
        self._update_counter()                     # a restored draft counts too

        self.keyboard = MposKeyboard(col)
        self.keyboard.set_textarea(self.input_ta)
        self.keyboard.add_flag(lv.obj.FLAG.HIDDEN)

        bar = hrow(col)
        button(bar, "Quick", self._pick_quick, grow=1)
        button(bar, "Keyboard", self._toggle_keyboard, grow=1)
        self.send_btn = button(bar, "Send", self._send, grow=1, color=ACCENT)

        self.setContentView(col)

    # --- rendering ---------------------------------------------------------- #
    def _msgs(self):
        m = MeshCoreManager.get_instance()
        return m.get_dm_messages(self.key) if self.is_dm else m.get_messages(self.key)

    def _ok_key(self):
        return "delivered" if self.is_dm else "confirmed"

    def _line(self, m):
        """One message as a line of text, newest part first: the time when it is known."""
        when = mcbadge_clock.format_time(m.get("ts"))
        if m.get("incoming"):
            return "%s%s: %s" % (when + " " if when else "", m.get("sender", "?"), m.get("text", ""))
        heard = "" if self.is_dm or not m.get("echoes") else " %dx" % m["echoes"]
        return "%sme: %s%s%s" % (when + " " if when else "", m.get("text", ""),
                                 send_mark(m, self._ok_key()), heard)

    def _render(self):
        mgr = MeshCoreManager.get_instance()
        mgr.clear_unread(self.key)       # showing the messages == reading them
        scroll = self._scroll_pending       # only jump to the divider on entry, then leave it
        self._scroll_pending = False
        msgs = list(self._msgs())
        # marshal to the UI thread + skip if the chat is no longer foreground
        self.update_ui_threadsafe_if_foreground(lambda: self._draw(msgs, scroll))

    def _line_row(self, text):
        """A centered grey line: the date, or the mark between read and unread."""
        lbl = lv.label(self.msg_area)
        lbl.set_text(text)
        lbl.set_width(lv.pct(100))
        lbl.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
        lbl.set_style_text_font(lv.font_montserrat_14, 0)
        lbl.set_style_text_color(lv.color_hex(GREY), 0)
        return lbl

    def _msg_row(self, m, today):
        day = mcbadge_clock.format_day(m.get("ts"), today)
        day_lbl = None
        if day and day != self._last_day:
            self._last_day = day
            day_lbl = self._line_row("---- %s ----" % day)
        btn = bare(lv.button(self.msg_area))
        btn.set_width(lv.pct(100))
        btn.set_style_pad_all(4, 0)
        btn.set_style_pad_gap(0, 0)
        # Explicit colours: the theme's button text is white, which vanished on these rows.
        mine = not m.get("incoming")
        btn.set_style_bg_color(lv.color_hex(0xE4EEF7 if mine else 0xF2F2F2), 0)
        text = self._line(m)
        lbl = label(btn, text, narrow_font(), 0x1F4E79 if mine else 0x202020, 100)
        focusable(btn)
        btn.add_event_cb(lambda e, mm=m: self._details(mm), lv.EVENT.CLICKED, None)
        self._rows.append(btn)
        self._row_msgs.append(m)
        self._row_lbls.append([lbl, text])
        self._row_days.append(day_lbl)

    def _update_rows(self, msgs):
        """Same messages as on screen (an ack, an echo, a resend): change the texts in place.
        A rebuild would cost all rows, and the focus of a joystick user with them (NF-7).
        False when the rows do not match the messages any more."""
        start = len(msgs) - len(self._row_msgs)
        if start < 0:
            return False
        for i, m in enumerate(self._row_msgs):
            if msgs[start + i] is not m:
                return False
        for m, entry in zip(self._row_msgs, self._row_lbls):
            text = self._line(m)
            if text != entry[1]:
                entry[0].set_text(text)
                entry[1] = text
        return True

    def _drop_oldest_row(self, hidden):
        """Past MAX_ROWS: the oldest row goes, so a new message is an append, not a rebuild."""
        btn = self._rows.pop(0)
        self._row_msgs.pop(0)
        self._row_lbls.pop(0)
        day = self._row_days.pop(0)
        btn.delete()
        if day is not None and self._row_days and self._row_days[0] is not None:
            day.delete()        # the next row starts a new day of its own: no orphan line
        elif day is not None:
            self._row_days[0] = day if self._row_days else None
        if self._hidden_lbl is not None:
            self._hidden_lbl.set_text("(the oldest %d messages are not shown)" % hidden)

    def _draw(self, msgs, scroll):
        n = len(msgs)
        # What you send yourself is read: everything up to it, too (you are looking at it).
        # Without this, your first message after opening a chat got a "new" line above it.
        if 0 <= self._shown_n < n and not msgs[-1].get("incoming") and self._read_count < n:
            self._read_count = n
        if self._rows and n == self._shown_n and not scroll and self._update_rows(msgs):
            return                                   # only a status changed: in place
        append = (self._rows and n == self._shown_n + 1
                  and not (self._read_count == n - 1 and 0 < self._read_count)
                  and (n <= self.MAX_ROWS or self._hidden_lbl is not None)
                  and self._update_rows(msgs[:-1]))
        # A chat at its stored limit: the oldest message left as the new one came, so the
        # count is the same. Still an append when the rest is what is on screen.
        shifted = (not append and self._rows and n == self._shown_n and n >= 2
                   and self._hidden_lbl is not None and msgs[-2] is self._row_msgs[-1]
                   and self._update_rows(msgs[:-1]))
        if shifted:
            append = True
            self._drop_oldest_row(n - len(self._rows))
        elif append and n > self.MAX_ROWS:
            self._drop_oldest_row(n - self.MAX_ROWS)
        if not append:
            self.msg_area.clean()
            self._rows = []
            self._row_msgs, self._row_lbls, self._row_days = [], [], []
            self._hidden_lbl = None
            self._last_day = None
            self._divider = None
            today = MeshCoreManager.get_instance().now_s()
            start = max(0, n - self.MAX_ROWS)
            if start:
                self._hidden_lbl = self._line_row("(the oldest %d messages are not shown)" % start)
            for i in range(start, n):
                if i == self._read_count and 0 < i < n:
                    self._divider = self._line_row("---------- new ----------")
                self._msg_row(msgs[i], today)
        else:
            self._msg_row(msgs[-1], MeshCoreManager.get_instance().now_s())
        self._shown_n = n
        try:
            if scroll and self._divider is not None:
                self._divider.scroll_to_view(False)          # LVGL 9: called on the child
            elif scroll or self._follow:
                self.msg_area.scroll_to_y(0x7FFFFFFF, False)     # follow the newest
        except Exception as e:
            print("MeshCore: chat scroll skipped:", repr(e))

    def _on_scroll(self):
        """Notice when the reader scrolled up: new messages must not yank them back down."""
        try:
            self._follow = self.msg_area.get_scroll_bottom() <= 8
        except Exception:
            self._follow = True

    def _limit(self):
        """Characters allowed: 150, or less on a channel, where "name: " shares 160 bytes."""
        if self.is_dm:
            return MAX_TEXT_LEN
        room = mcbadge_channel.group_text_room(MeshCoreManager.get_instance().nickname())
        return max(1, min(MAX_TEXT_LEN, room))

    def _update_counter(self):
        if self.counter is None or self.input_ta is None:
            return
        n = len(self.input_ta.get_text() or "")
        limit = self._limit()
        self.counter.set_text("%d/%d" % (n, limit))
        self.counter.set_style_text_color(lv.color_hex(0xC0392B if n >= limit else GREY), 0)

    # --- keyboard ----------------------------------------------------------- #
    def _keyboard_shown(self):
        try:
            return not self.keyboard.has_flag(lv.obj.FLAG.HIDDEN)
        except Exception:
            return False

    def _toggle_keyboard(self):
        if self._keyboard_shown():
            self.keyboard.hide_keyboard()
        else:
            self.keyboard.show_keyboard()

    def onBackPressed(self, screen):
        """X closes the keyboard first; only when it is already closed does X leave the chat."""
        if self._keyboard_shown():
            self.keyboard.hide_keyboard()
            refocus(self.send_btn)
            return True
        return False

    # --- message details ---------------------------------------------------- #
    def _details(self, m):
        mgr = MeshCoreManager.get_instance()
        lines = [m.get("text", "")]
        when = m.get("ts")
        stamp = ("%s %s" % (mcbadge_clock.format_day(when, mgr.now_s()),
                             mcbadge_clock.format_time(when, True))).strip()
        lines.append("")
        if m.get("incoming"):
            lines.append("From " + (m.get("sender") or "?"))
        elif self.is_dm:
            lines.append("To " + self.title)
        else:
            lines.append("On " + self.key)
        if stamp:
            lines.append(stamp)
        rssi, snr = m.get("rssi"), m.get("snr")
        if rssi is not None:
            lines.append("Signal %d dBm%s" % (rssi, ", SNR %.1f" % snr if snr is not None else ""))
        hops = m.get("hops")
        if hops:
            lines.append("%d hop%s" % (hops, "" if hops == 1 else "s"))
            via = mgr.route_names(m)
            if via:
                lines.append("Via " + " > ".join(via))
        if not m.get("incoming"):
            if m.get("failed"):
                lines.append("Not delivered.")
            elif m.get(self._ok_key()):
                if self.is_dm:
                    lines.append("Delivered.")
                else:
                    n = m.get("echoes") or 1
                    lines.append("Heard back %d time%s (repeated by the mesh)." % (n, "" if n == 1 else "s"))
                    first = [mgr.name_by_prefix(x, include_self=False) or x
                             for x in (m.get("echo_via") or [])]
                    if first:
                        lines.append("First repeater: " + ", ".join(first))
            else:
                lines.append("Waiting for confirmation..." if self.is_dm else "Sent.")
        actions = []
        if not m.get("incoming") and self.is_dm:
            if mgr.pending_dm(m):
                actions.append(("Stop waiting", lambda: (mgr.give_up_dm(self.key, m), self._render())))
            actions.append(("Send again", lambda: self._resend(m)))
        elif m.get("incoming") and not self.is_dm:
            actions.append(("Block %s" % (m.get("sender") or "sender"), lambda: self._block(m)))
        actions.append(("OK", None, None))
        # dialog() takes (label, callback, colour); the other actions here are (label, callback)
        dialog("\n".join(lines), [(a[0], a[1], None) for a in actions], "Message")

    def _resend(self, m):
        ok, err = MeshCoreManager.get_instance().resend_dm(self.key, m.get("text", ""))
        if not ok:
            notice(err or "Could not send")

    def _block(self, m):
        if MeshCoreManager.get_instance().set_blocked(m.get("sender"), True)[0]:
            notice("%s is blocked. Unblock in the gear tab, under Sorting & lists."
                   % (m.get("sender") or "The sender"))

    # --- quick messages ----------------------------------------------------- #
    def _pick_quick(self):
        if QUICK_PICK_ACTIVITY is None:
            notice("The quick messages are not available")
            return
        self.startActivityForResult(Intent(activity_class=QUICK_PICK_ACTIVITY), self._on_quick)

    def _on_quick(self, result):
        if not result or not result.get("result_code"):
            return
        text = result.get("data", {}).get("text") or ""
        lv.async_call(lambda _: self._apply_quick(text), None)

    def _apply_quick(self, text):
        self.input_ta.set_text(text[:self._limit()])
        self._update_counter()
        self.keyboard.hide_keyboard()
        refocus(self.send_btn)           # one A away from sending

    # --- sending ------------------------------------------------------------ #
    def _send(self):
        if self.input_ta is None or not self.key:
            return
        text = self.input_ta.get_text()
        if not text:
            return
        m = MeshCoreManager.get_instance()
        err = check_text(text, None if self.is_dm else m.nickname()) or m.send_problem()
        if err:
            notice("Could not send: " + err)     # the text stays in the input
            return
        self.input_ta.set_text("")
        MeshCoreManager.get_instance().set_draft(self.key, "")
        self._update_counter()
        self.keyboard.hide_keyboard()
        if self.is_dm:
            try:
                import _thread
                from mpos import TaskManager
                _thread.stack_size(TaskManager.good_stack_size())
                _thread.start_new_thread(self._send_thread, (text,))
            except Exception:
                self._send_thread(text)
        else:
            MeshCoreManager.get_instance().send_group_text(self.key, text)

    def _send_thread(self, text):
        ok, err = MeshCoreManager.get_instance().send_dm(self.key, text)
        if not ok:
            self.update_ui_threadsafe_if_foreground(lambda: notice(err or "Could not send"))

    # --- lifecycle ---------------------------------------------------------- #
    def onResume(self, screen):
        super().onResume(screen)
        self.manager = MeshCoreManager.get_instance()
        if self.manager.is_service_enabled() and not self.manager.is_running():
            self.manager.start()
        # freeze the read/unread boundary now, before _render() clears the unread count
        unread = self.manager.get_unread(self.key)
        self._read_count = max(0, len(self._msgs()) - unread)
        self._scroll_pending = True
        self._follow = True
        self._render()
        self._sub = lambda ev, data: self._on_event(ev, data)
        self.manager.add_subscriber(self._sub)
        # MENU has no system use inside a chat: it shows or hides the keyboard.
        InputManager.set_drawer_open_disabled(True, cb=self._toggle_keyboard)

    def onPause(self, screen):
        super().onPause(screen)
        InputManager.set_drawer_open_disabled(False)
        try:
            if self.input_ta is not None and self.key:
                MeshCoreManager.get_instance().set_draft(self.key, self.input_ta.get_text())
        except Exception as e:
            print("MeshCore: draft not kept:", repr(e))
        if self.manager is not None and self._sub is not None:
            self.manager.remove_subscriber(self._sub)
            self._sub = None

    def _on_event(self, event, data):
        if event in ("dm", "message", "unread") and (data is None or (data and data[0] == self.key)):
            self._render()   # _render marshals to the UI thread + foreground-guards itself
        elif event == "clock" and data is None:
            self._render()   # times can be shown now: rebuild


class ChannelChatActivity(ChatActivity):
    """A public #channel or a private channel."""
    is_dm = False


class DMChatActivity(ChatActivity):
    """1:1 encrypted chat with a single contact (identified by its public key)."""
    is_dm = True
