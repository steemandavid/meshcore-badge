# MeshCore client UI.
#
# Views on top of MeshCoreManager, which owns the radio and receives/sends in the background
# (started at boot by MeshCoreBootService when the radio service is enabled).
#
#   MeshCoreHome              -- launcher activity. Tabs: Chats, Contacts (contacts or
#                                discovered nodes), Channels, and a gear tab (service, radio
#                                settings, identity).
#   ChannelChatActivity / DMChatActivity -- one conversation (mcbadge_chat.py).
#   QuickPickActivity         -- the quick messages: one press puts one in your message.
#   ListEditorActivity        -- edit a list of short texts (quick messages, blocked senders).
#   ContactActivity           -- what is known about a contact.
#   PositionActivity          -- the position of this badge, and settings to or from the SD card.
#   SettingsListActivity      -- a list of settings, each edited with the OS's InputActivity.
#   AddChannelActivity        -- a public #channel, or a private one with a key or a link.
#   ShareQRActivity           -- a contact or a channel as a QR code.
#
# Input: everything is a real button, so it works with the joystick (focus ring, A = choose),
# with a tap on the touch screen, and with X = back (the system's). MENU is the system drawer,
# except where a screen takes it over: in a chat it shows or hides the keyboard.
#
# Only one LoRa app can own the shared SX1262, so turn the radio service off before using
# another LoRa app.
# Adverts are learned UNVERIFIED (their signatures are not checked); only a chat node that you
# ADD as a contact can exchange DMs with you, and the contact + history are persisted.

import time

import lvgl as lv

from mpos import (Activity, Intent, MposKeyboard, InputActivity, DisplayMetrics,
                  add_focus_border)
from mpos.ui.input_manager import InputManager      # navigation gating (the MENU button)
from mcbadge_chat import ChatActivity, ChannelChatActivity, DMChatActivity

import mcbadge_manager
import mcbadge_chat
import mcbadge_clock
import mcbadge_geo
from mcbadge_manager import MeshCoreManager, check_text, MAX_TEXT_LEN
from mcbadge_advert import ADV_TYPE_CHAT, ADV_TYPE_NAMES, ADV_TYPE_REPEATER, ADV_TYPE_ROOM
import mcbadge_req
import mcbadge_rptcfg
import mcbadge_version
import mcbadge_presets
import mcbadge_settings
# The UI helpers. Imported at module load like every sibling: a lazy import inside a function
# runs after the app dir has left sys.path and fails on MicroPython.
from mcbadge_ui import (BTN_BG, RED, WHITE, GREEN, GREY, ACCENT, dark, hrow, label, hint, button,
                         rows_container, list_row, refocus, dialog, confirm, notice, menu, ago)

try:
    from mpos.ui import STAR_SYMBOL, QR_SYMBOL
except Exception:                       # an OS without the extra symbols
    STAR_SYMBOL, QR_SYMBOL = lv.SYMBOL.OK, lv.SYMBOL.SD_CARD

MODE_CONTACTS = 0
MODE_DISCOVERED = 1
DISCOVERED_ROWS = 60       # rows built at once for the Discovered list (a busy mesh has hundreds)


def _row_key(*parts):
    return tuple(str(p) for p in parts)


# --------------------------------------------------------------------------- #
# Home: the four tabs
# --------------------------------------------------------------------------- #
class MeshCoreHome(Activity):

    def __init__(self):
        super().__init__()
        self.manager = None
        self.tabview = None
        self.chats_list = None
        self.contacts_list = None
        self.channels_list = None
        self.seg_buttons = {}
        self.mode = MODE_CONTACTS
        self.disc_sort = "heard"       # heard | name | hops | distance
        self.disc_filter = 0           # 0 = every type, else an ADV_TYPE_*
        self.name_label = None
        self.identity_label = None
        self.radio_label = None
        self.gen_id_btn = None
        self.backup_id_btn = None
        self.advert_btn = None
        self.share_qr_btn = None
        self.new_id_btn = None
        self.service_btn = None
        self.service_btn_label = None
        self.diag_label = None
        self._diag_timer = None
        self._keygen_busy = False       # guard: one keygen thread at a time
        self._advert_busy = False       # guard: one advertise thread at a time
        self._sub = None
        self._focused = None            # key of the list row that has (or had) the focus
        self._refresh_timer = None     # coalesces refreshes: many events, one rebuild
        self._row_buttons = {}          # key -> the row's name button, for restoring focus
        # Once per app launch, not once per resume: MicroPythonOS builds a fresh
        # MeshCoreHome per launch, while returning from a chat activity resumes this same
        # instance -- so an instance attribute nags on launch and not on every tab round-trip.
        self._compat_nagged = False

    def onCreate(self):
        screen = lv.obj()
        tabview = lv.tabview(screen)
        self.tabview = tabview
        tabview.set_tab_bar_size(36)

        self._build_chats_tab(tabview.add_tab("Chats"))
        self._build_contacts_tab(tabview.add_tab("Contacts"))
        self._build_channels_tab(tabview.add_tab("Channels"))
        self._build_me_tab(tabview.add_tab(lv.SYMBOL.SETTINGS))   # "Me" -> a gear icon

        # make the settings/gear tab narrow (it's just an icon) so the others get more room
        try:
            bar = tabview.get_tab_bar()
            gear = bar.get_child(3)
            gear.set_flex_grow(0)
            gear.set_width(44)
        except Exception as e:
            print("MeshCoreHome: tab-bar sizing skipped:", repr(e))

        tabview.add_event_cb(lambda e: (self._sync_tab_focus(), self._refocus()),
                             lv.EVENT.VALUE_CHANGED, None)
        self._sync_tab_focus()

        self.setContentView(screen)

    # --- focus scoping ------------------------------------------------------ #
    def _sync_tab_focus(self):
        """Keep only the ACTIVE tab's widgets in the keyboard/joystick focus group.

        LVGL scrolls tabview pages out of view but never hides them, so widgets on the
        other tabs stay focus candidates. The OS ranks candidates by weighted distance
        (13*forward^2 + sideways^2), so a row one screen to the left could beat the next
        widget further down this tab -- focus jumped to another tab, and LVGL then
        scrolled the tabview to reveal it. Park the inactive pages' widgets instead.
        """
        try:
            grp = lv.group_get_default()
            if grp is None or self.tabview is None:
                return
            content = self.tabview.get_content()
            active = self.tabview.get_tab_active()
            pages = [content.get_child(i) for i in range(content.get_child_count())]
            if 0 <= active < len(pages):
                # add before removing: if focus sits on a page we're about to park, LVGL
                # refocuses on the fly and should land on this page, not on the tab bar.
                self._set_page_focusable(grp, pages[active], True)
            for i, page in enumerate(pages):
                if i != active:
                    self._set_page_focusable(grp, page, False)
        except Exception as e:
            print("MeshCoreHome: tab focus sync skipped:", repr(e))

    @staticmethod
    def _set_page_focusable(grp, page, on):
        stack = [page]
        while stack:
            o = stack.pop()
            if o.has_flag(lv.obj.FLAG.USER_1):
                if on:
                    grp.add_obj(o)          # a no-op if it's already a member
                else:
                    lv.group_remove_obj(o)
            for i in range(o.get_child_count()):
                stack.append(o.get_child(i))

    def _rebuild(self, container, build):
        """Empty a list and fill it again, with the focus back on the row that had it.

        Messages arrive while the list is on screen; without this every refresh would drop the
        focus ring (the focused row is deleted), and the joystick would start over at the top."""
        if container is None:
            return
        keep = self._focused
        self._row_buttons = {}
        container.clean()
        build()
        self._sync_tab_focus()
        if keep in self._row_buttons:
            refocus(self._row_buttons[keep])

    def _row(self, key, parent, title, on_open, **kw):
        def _focused(k=key):
            self._focused = k
        btn = list_row(parent, title, on_open, on_focus=_focused, **kw)
        self._row_buttons[key] = btn
        return btn

    def _refocus(self):
        """After a tab switch: the row that was focused on this tab gets the ring back."""
        try:
            btn = self._row_buttons.get(self._focused)
            if btn is not None:
                refocus(btn)
        except Exception:
            pass

    # --- Chats tab ---------------------------------------------------------- #
    def _build_chats_tab(self, tab):
        bar = hrow(tab)
        self.mark_read_btn = button(bar, "Mark all read", self._mark_all_read)
        self.mark_read_lbl = self.mark_read_btn.get_child(0)
        self.chats_list = rows_container(tab)

    def _refresh_chats(self):
        m = MeshCoreManager.get_instance()
        convs = m.get_conversations()
        unread = sum(c["unread"] for c in convs)
        self.mark_read_lbl.set_text("Mark all read" + (" (%d)" % unread if unread else ""))

        def _fill():
            if not convs:
                hint(self.chats_list, "No conversations yet. Channels and contacts you chat "
                                      "with are listed here, newest first.")
            for c in convs:
                icon = lv.SYMBOL.CALL if c["kind"] == "dm" else self._channel_icon(c["key"])
                self._row(("chat", c["key"]), self.chats_list, c["title"],
                          lambda k=c["key"], kind=c["kind"]: self._open_chat(k, kind),
                          on_long=lambda k=c["key"]: self._chats_menu(k),
                          sub=("Draft: " + m.get_draft(c["key"])) if m.get_draft(c["key"])
                          else (c["last_text"] or "no messages yet"), badge=c["unread"], icon=icon)
        self._rebuild(self.chats_list, _fill)

    @staticmethod
    def _channel_icon(name):
        kind = MeshCoreManager.get_instance().channel_kind(name)
        if kind == "private":
            return lv.SYMBOL.EYE_CLOSE
        return lv.SYMBOL.EYE_OPEN if kind == "hashtag" else lv.SYMBOL.AUDIO

    def _open_chat(self, key, kind):
        cls = DMChatActivity if kind == "dm" else ChannelChatActivity
        extra = {"pubkey": key} if kind == "dm" else {"channel": key}
        self.startActivity(Intent(activity_class=cls, extras=extra))

    def _chats_menu(self, chat_key=None):
        """MENU on the Chats tab, or a long press on a chat."""
        m = MeshCoreManager.get_instance()
        items = [("Search", self._ask_search), ("Mark all read", self._mark_all_read)]
        if chat_key is not None:
            items.insert(0, ("Mark read", lambda k=chat_key: m.clear_unread(k)))
        menu("Chats", items)

    def _ask_search(self):
        setting = {"key": "search", "title": "Search messages", "ui": "textarea",
                   "placeholder": "words to find",
                   "note": "Finds messages that contain every word, in every chat kept on "
                           "this badge, newest first. The sender's name counts too."}
        self.startActivityForResult(
            Intent(activity_class=InputActivity, extras={"setting": setting, "value": ""}),
            self._on_search)

    def _on_search(self, result):
        if not result or not result.get("result_code"):
            return
        query = (result.get("data", {}).get("value") or "").strip()
        if query:
            self.startActivity(Intent(activity_class=SearchActivity, extras={"query": query}))

    def _mark_all_read(self):
        MeshCoreManager.get_instance().mark_all_read()

    # --- Contacts tab ------------------------------------------------------- #
    def _build_contacts_tab(self, tab):
        bar = hrow(tab)
        self.seg_buttons[MODE_CONTACTS] = button(bar, "Contacts", lambda: self._set_mode(MODE_CONTACTS), grow=1)
        self.seg_buttons[MODE_DISCOVERED] = button(bar, "Discovered", lambda: self._set_mode(MODE_DISCOVERED), grow=1)
        self.contacts_list = rows_container(tab)

    def _set_mode(self, mode):
        self.mode = mode
        self._focused = None
        self._refresh_contacts()

    def _refresh_contacts(self):
        if self.contacts_list is None:
            return
        for mode, btn in self.seg_buttons.items():
            btn.set_style_bg_color(lv.color_hex(ACCENT if mode == self.mode else BTN_BG), 0)
        if self.mode == MODE_DISCOVERED:
            self._refresh_discovered()
        else:
            self._refresh_contact_list()

    def _refresh_contact_list(self):
        m = MeshCoreManager.get_instance()

        def _fill():
            if not m.has_identity():
                hint(self.contacts_list, "Generate an identity (" + lv.SYMBOL.SETTINGS +
                     " tab) to use DMs")
                return
            contacts = m.get_contacts()
            if not contacts:
                hint(self.contacts_list, "No contacts yet. Open Discovered and pick a chat node "
                                         "that advertised itself.")
            for c in contacts:
                pub = c.get("pubkey")
                if not pub:
                    continue
                name = c.get("name") or ("id " + c.get("id", "??"))
                fav = bool(c.get("fav"))
                self._row(("contact", pub), self.contacts_list, "%s  %s" % (name, c.get("id", "")),
                          lambda p=pub, t=c.get("type"): self._open_contact(p, t),
                          on_long=lambda p=pub: self._contact_menu(p),
                          sub=self._contact_sub(c),
                          badge=m.get_unread(pub),
                          buttons=[(STAR_SYMBOL, GREEN if fav else BTN_BG,
                                    lambda p=pub, f=fav: self._favorite(p, not f)),
                                   (lv.SYMBOL.TRASH, RED, lambda p=pub, n=name: self._ask_delete_contact(p, n))])
        self._rebuild(self.contacts_list, _fill)

    @staticmethod
    def _contact_sub(c):
        parts = [c.get("type_name") or "chat"]
        rssi = c.get("rssi")
        if rssi is not None:
            parts.append("%ddBm" % rssi)
        path = c.get("path")
        if path:
            hops = ((c.get("path_raw") or 0) & 63) or len(path)
            parts.append("%d hop%s" % (hops, "" if hops == 1 else "s"))
        dist = MeshCoreManager.get_instance().distance_text(c)
        if dist:
            parts.append(dist)
        return "  ".join(parts)

    def _open_contact(self, pubkey_hex, node_type):
        if node_type in (ADV_TYPE_REPEATER, ADV_TYPE_ROOM):
            self.startActivity(Intent(activity_class=ServerActivity, extras={"pubkey": pubkey_hex}))
            return
        if node_type not in (None, ADV_TYPE_CHAT):
            notice("This is a %s, not a chat node, so it cannot be messaged."
                   % ADV_TYPE_NAMES.get(node_type, "node"))
            return
        self._open_chat(pubkey_hex, "dm")

    def _favorite(self, pubkey_hex, on):
        MeshCoreManager.get_instance().set_favorite(pubkey_hex, on)

    def _refresh_discovered(self):
        m = MeshCoreManager.get_instance()

        def _fill():
            nodes = m.get_discovered()
            if not nodes:
                hint(self.contacts_list, "Nothing heard yet. Nodes that advertise themselves "
                                         "show up here while the radio service is on.")
            nodes = self._sorted_nodes(nodes)
            if len(nodes) > DISCOVERED_ROWS:
                hint(self.contacts_list, "The %d most recent of %d nodes. Narrow it with MENU."
                     % (DISCOVERED_ROWS, len(nodes)))
                nodes = nodes[:DISCOVERED_ROWS]
            for n in nodes:
                pub = n.get("pubkey")
                name = n.get("name") or ("id " + n.get("id", "??"))
                mark = ("  " + lv.SYMBOL.OK) if m.is_contact(pub) else ""
                rssi = n.get("rssi")
                parts = [n.get("type_name") or "node"]
                if rssi is not None:
                    parts.append("%ddBm" % rssi)
                parts.append("%s hop%s" % (n.get("hops", 0), "" if n.get("hops", 0) == 1 else "s"))
                dist = m.distance_text(n)
                if dist:
                    parts.append(dist)
                parts.append(ago(m.since_heard(n)))
                self._row(("node", pub), self.contacts_list, "%s  %s%s" % (name, n.get("id", ""), mark),
                          lambda p=pub, t=n.get("type"): self._node_tapped(p, t),
                          on_long=self._discovered_menu,
                          sub="  ".join(parts))
        self._rebuild(self.contacts_list, _fill)

    def _sorted_nodes(self, nodes):
        m = MeshCoreManager.get_instance()
        if self.disc_filter:
            nodes = [n for n in nodes if n.get("type") == self.disc_filter]
        if self.disc_sort == "name":
            return sorted(nodes, key=lambda n: (n.get("name") or "~").lower())
        if self.disc_sort == "hops":
            return sorted(nodes, key=lambda n: (n.get("hops", 0), -(n.get("seq", 0))))
        if self.disc_sort == "distance":
            # nearest first; nodes without a position after them, newest first
            return sorted(nodes, key=lambda n: (m.distance_key(n), -(n.get("seq", 0))))
        return nodes

    def _discovered_menu(self):
        m = MeshCoreManager.get_instance()
        def set_sort(k):
            self.disc_sort = k
            self._refresh_contacts()
        def set_filter(t):
            self.disc_filter = t
            self._refresh_contacts()
        types = [("Every type", 0)] + [(n, t) for t, n in ((ADV_TYPE_CHAT, "Chat nodes"),
                                                           (2, "Repeaters"), (3, "Room servers"),
                                                           (4, "Sensors"))]
        menu("Discovered", [
            ("Find repeaters nearby",
             lambda: self.startActivity(Intent(activity_class=DiscoverActivity))),
            ("By last heard", lambda: set_sort("heard")), ("By name", lambda: set_sort("name")),
            ("By hops", lambda: set_sort("hops")),
            ("By distance", lambda: self._sort_by_distance(set_sort)),
            ("Show: %s" % dict((b, a) for a, b in types).get(self.disc_filter, "?"),
             lambda: menu("Show", [(a, lambda t=t: set_filter(t)) for a, t in types] + [("Cancel", None)])),
            ("Cancel", None)])

    def _sort_by_distance(self, set_sort):
        if MeshCoreManager.get_instance().position() is None:
            notice("Set your own position first (Settings, Position): distances are measured "
                   "from there to the nodes that advertise one.")
            return
        set_sort("distance")

    def _node_tapped(self, pubkey_hex, node_type):
        m = MeshCoreManager.get_instance()
        if node_type in (ADV_TYPE_REPEATER, ADV_TYPE_ROOM):
            # not something to chat with: log in and read its status
            self.startActivity(Intent(activity_class=ServerActivity, extras={"pubkey": pubkey_hex}))
            return
        if node_type != ADV_TYPE_CHAT:
            notice("A %s. There is nothing this app does with it yet."
                   % ADV_TYPE_NAMES.get(node_type, "node"))
            return
        if not m.is_contact(pubkey_hex):
            ok, err = m.add_contact(pubkey_hex)
            if not ok:
                notice("Could not add it: %s" % err)
                return
        self._open_chat(pubkey_hex, "dm")

    def _ask_delete_contact(self, pubkey_hex, name):
        confirm("Remove contact %s?\n(this also deletes the chat history)" % name,
                lambda: self._do_remove_contact(pubkey_hex), yes="Delete")

    def _do_remove_contact(self, pubkey_hex):
        MeshCoreManager.get_instance().remove_contact(pubkey_hex)
        lv.async_call(lambda _: self._refresh_all(), None)

    # --- Channels tab ------------------------------------------------------- #
    def _build_channels_tab(self, tab):
        add_btn = button(tab, lv.SYMBOL.PLUS + " New channel", self._prompt_add_channel)
        self.channels_list = rows_container(tab)

    def _refresh_channels(self):
        m = MeshCoreManager.get_instance()

        def _fill():
            for name in m.get_channel_names():
                kind = m.channel_kind(name)
                self._row(("channel", name), self.channels_list, name,
                          lambda n=name: self._open_chat(n, "channel"),
                          on_long=lambda n=name: self._channel_menu(n),
                          sub={"public": "the public channel, everyone has it",
                               "hashtag": "public #channel: anyone who knows the name can join",
                               "private": "private: only with the key"}[kind],
                          badge=m.get_unread(name), icon=self._channel_icon(name),
                          buttons=[(QR_SYMBOL, BTN_BG, lambda n=name: self._share_channel(n))]
                          + ([] if name == "Public" else
                             [(lv.SYMBOL.TRASH, RED, lambda n=name: self._ask_delete_channel(n))]))
        self._rebuild(self.channels_list, _fill)

    def _share_channel(self, name):
        uri = MeshCoreManager.get_instance().channel_uri(name)
        if not uri:
            return
        self.startActivity(Intent(activity_class=ShareQRActivity, extras={
            "uri": uri, "title": name,
            "note": "Scan in the MeshCore app (Channels, +)\nto join this channel."}))

    def _ask_delete_channel(self, name):
        confirm("Delete channel %s?\n(its messages are deleted too)" % name,
                lambda: self._do_remove_channel(name), yes="Delete")

    def _do_remove_channel(self, name):
        MeshCoreManager.get_instance().remove_channel(name)
        lv.async_call(lambda _: self._refresh_all(), None)

    def _prompt_add_channel(self):
        self.startActivityForResult(Intent(activity_class=AddChannelActivity),
                                    self._on_add_channel)

    def _on_add_channel(self, result):
        if not result or not result.get("result_code"):
            return
        data = result.get("data", {})
        name = (data.get("name") or "").strip()
        key = (data.get("key") or "").strip()
        if not name and not key:
            return
        ok, err = MeshCoreManager.get_instance().add_channel(name, key)
        print("MeshCore: add_channel(%r, key=%s) -> ok=%s err=%s"
              % (name, "yes" if key else "no (public #channel)", ok, err))
        if not ok:
            confirm("Could not add it:\n%s" % err, lambda: None, yes="OK", no="")
        lv.async_call(lambda _: self._refresh_all(), None)

    # --- unsupported-firmware notice ---------------------------------------- #
    def _nag_if_unsupported(self):
        """Warn, once per app launch, when the badge coprocessor firmware is too old.

        On CH32 firmware below 2.0.2 the LoRa reset this app performs to recover a wedged
        radio can crash the coprocessor outright -- black screen, and only a power-cycle
        gets the badge back (MicroPythonOS#224).  The app still runs: the reset path is
        spaced and rate-limited to make that unlikely, but the defect is in firmware and we
        cannot fix it from here, so the user gets told rather than silently gambled with.

        Also runs the one-time migration that turns the background radio service off, and
        says so in the dialog when it fired -- otherwise the setting would silently change
        under someone who had it on before the update.

        Deliberately not dismissable-for-good: an unsupported badge is unsupported on every
        launch, and a "don't show again" would hide the one explanation for a black screen.
        The acknowledgement is a checkbox plus OK so it cannot be dismissed by reflex.
        """
        if self._compat_nagged:
            return
        self._compat_nagged = True    # set first: a failure here must not retry every resume
        try:
            version, supported = MeshCoreManager.coprocessor_status()
        except Exception as e:
            print("MeshCoreHome: coprocessor check failed:", repr(e))
            return
        if supported:
            return

        # Before the dialog, and before onResume gets to start(): flip the service off if
        # this is the first launch on unsupported firmware.
        try:
            turned_off = self.manager.apply_compat_autodisable() or self.manager.was_compat_autodisabled()
        except Exception as e:
            print("MeshCoreHome: compat autodisable failed:", repr(e))
            turned_off = False
        if turned_off:
            # The Me tab was built in onCreate, before the flip, so its button still says ON.
            self._sync_service_button()

        fmt = mcbadge_version.format_version
        # The OS floor goes in the log, not the dialog: it is the useful number in a serial
        # capture, and the useless one on screen (no such release is downloadable).
        print("MeshCoreHome: unsupported coprocessor firmware %s (need %s, OS floor %s)"
              % (fmt(version), fmt(mcbadge_version.MIN_CH32_FW),
                 fmt(mcbadge_version.MIN_MPOS_RELEASE)))

        grp = None
        prev = None
        try:
            grp = lv.group_get_default()
            prev = grp.get_focused()
        except Exception:
            pass

        def _restore_focus():
            try:
                if grp is not None and prev is not None:
                    refocus(prev)
            except Exception:
                pass

        text = (
            "This badge runs coprocessor firmware %s.\n"
            "MeshCore needs %s or newer.\n\n"
            "On older firmware, resetting the LoRa radio can crash the coprocessor: the "
            "screen goes black and only switching the badge off and on again recovers it.\n\n"
            "Update your badge to the latest MicroPythonOS -- it installs the new "
            "coprocessor firmware for you at the next boot. If OSUpdate says the badge is "
            "already up to date, see the MeshCore README."
            % (fmt(version), fmt(mcbadge_version.MIN_CH32_FW)))
        if turned_off:
            text += ("\n\nThe background radio service has been turned OFF. You can turn it "
                     "back on in the Me tab, but the risk above applies until you update.")

        mbox = lv.msgbox()
        mbox.set_width(DisplayMetrics.pct_of_width(90))
        mbox.add_title("Unsupported badge firmware")
        mbox.add_text(text)

        try:
            content = mbox.get_content()
        except Exception:
            content = mbox            # older binding without get_content(): parent to the box
        ack = lv.checkbox(content)
        ack.set_text("I understand this badge is not supported")
        ack.set_style_pad_top(8, 0)
        add_focus_border(ack)

        # No Cancel button: ticking the box and pressing OK is the only way out.
        ok = mbox.add_footer_button("OK")
        ok.add_state(lv.STATE.DISABLED)

        def _on_ack(e):
            if ack.has_state(lv.STATE.CHECKED):
                ok.remove_state(lv.STATE.DISABLED)
            else:
                ok.add_state(lv.STATE.DISABLED)

        ack.add_event_cb(_on_ack, lv.EVENT.VALUE_CHANGED, None)
        ok.add_event_cb(lambda e: (mbox.close(), _restore_focus()),
                        lv.EVENT.CLICKED, None)

        # Land the focus ring on the checkbox, so arrow-key users reach it first.
        try:
            if grp is not None:
                refocus(ack)
        except Exception:
            pass


    # --- Me tab ------------------------------------------------------------- #
    def _build_me_tab(self, tab):
        tab.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        tab.set_style_pad_all(12, 0)
        tab.set_style_pad_gap(10, 0)

        # --- radio service on/off ---
        # Deliberately a BUTTON, not a switch: a focused switch toggles on arrow keys, so just
        # navigating over it flipped the radio. A button only fires on ENTER/tap, and then asks.
        self.service_btn = dark(lv.button(tab))
        self.service_btn.set_width(lv.pct(100))
        self.service_btn.add_event_cb(lambda e: self._on_service_button(), lv.EVENT.CLICKED, None)
        self.service_btn_label = lv.label(self.service_btn)
        self.service_btn_label.set_long_mode(lv.label.LONG_MODE.WRAP)
        self.service_btn_label.set_width(lv.pct(100))
        self._sync_service_button()

        svc_note = label(tab, "On = run the LoRa node (receive in the background + send). "
                              "Off = radio idle. You'll be asked to confirm. Turn off before "
                              "using another LoRa app.", lv.font_montserrat_14)

        # --- live radio diagnostics (updated by a timer while this screen is open) ---
        diag_box = lv.obj(tab)
        diag_box.set_width(lv.pct(100))
        diag_box.set_height(lv.SIZE_CONTENT)
        diag_box.set_style_pad_all(8, 0)
        self.diag_label = lv.label(diag_box)
        self.diag_label.set_text("Radio: ...")
        self.diag_label.set_long_mode(lv.label.LONG_MODE.WRAP)
        self.diag_label.set_width(lv.pct(100))
        self.diag_label.set_style_text_font(lv.font_montserrat_14, lv.PART.MAIN)

        # Coprocessor firmware, read once here rather than from the 2s diagnostics timer:
        # it cannot change while the badge is on, and reading it is an I2C transaction --
        # the same bus whose traffic patterns this whole release is about.
        self._build_firmware_line(tab)

        button(tab, "Radio settings", self._open_radio_settings)
        self.radio_label = hint(tab, "")

        self.name_label = label(tab, "Name: " + MeshCoreManager.get_instance().nickname())
        button(tab, "Edit name", self._prompt_name)

        # --- identity ---
        self.identity_label = label(tab, "")

        self.gen_id_btn = button(tab, "Generate identity (slow)", self._generate_identity)
        self.backup_id_btn = button(tab, "Backup keys to SD", self._backup_identity)
        self.advert_btn = button(tab, "Advertise now", self._advertise_now)
        self.share_qr_btn = button(tab, "Share my contact (QR)", self._share_contact)
        self.new_id_btn = button(tab, "New identity...", self._ask_new_identity)

        button(tab, "Restart radio", self._restart_radio)
        button(tab, "Packet log", lambda: self.startActivity(Intent(activity_class=PacketLogActivity)))
        button(tab, "Phone app (Bluetooth)", lambda: self.startActivity(Intent(activity_class=PhoneAppActivity)))

        button(tab, "Messaging settings", self._open_message_settings)
        button(tab, "Notifications & adverts", self._open_notify_settings)
        button(tab, "Sorting, retention, blocked", self._open_list_settings)
        button(tab, "Position & backup", self._open_position)

        label(tab, "Your name is the sender on public # channels. An identity "
                   "(Ed25519 keypair) is needed to advertise and for DMs.", lv.font_montserrat_14)

        self._refresh_identity()
        self._refresh_radio()

    def _open_radio_settings(self):
        self.startActivity(Intent(activity_class=SettingsListActivity, extras={
            "title": "Radio settings", "items": radio_items()}))

    def _open_message_settings(self):
        self.startActivity(Intent(activity_class=SettingsListActivity, extras={
            "title": "Messaging", "items": message_items()}))

    def _open_notify_settings(self):
        self.startActivity(Intent(activity_class=SettingsListActivity, extras={
            "title": "Notifications & adverts", "items": notify_items()}))

    def _open_list_settings(self):
        self.startActivity(Intent(activity_class=SettingsListActivity, extras={
            "title": "Sorting and lists", "items": list_items()}))

    def _open_position(self):
        self.startActivity(Intent(activity_class=PositionActivity))

    def _refresh_name(self):
        if self.name_label is not None:
            self.name_label.set_text("Name: " + MeshCoreManager.get_instance().nickname())

    def _refresh_radio(self):
        if self.radio_label is not None:
            self.radio_label.set_text(MeshCoreManager.get_instance().radio_info()["description"])

    def _refresh_identity(self):
        if self.identity_label is None:
            return
        from binascii import hexlify
        m = MeshCoreManager.get_instance()
        pub, _ = m.get_identity()
        if pub:
            self.identity_label.set_text(
                "Node ID: %02x\nKey: %s..." % (pub[0], hexlify(pub).decode()[:16]))
            self.gen_id_btn.add_flag(lv.obj.FLAG.HIDDEN)
            self.backup_id_btn.remove_flag(lv.obj.FLAG.HIDDEN)
            self.advert_btn.remove_flag(lv.obj.FLAG.HIDDEN)
            self.share_qr_btn.remove_flag(lv.obj.FLAG.HIDDEN)
            self._show(self.new_id_btn, not (m.is_keygen_running() or self._keygen_busy))
        elif m.is_keygen_running() or self._keygen_busy:
            self.identity_label.set_text("Generating identity...\n(first start -- takes a while)")
            self.gen_id_btn.add_flag(lv.obj.FLAG.HIDDEN)
            self.backup_id_btn.add_flag(lv.obj.FLAG.HIDDEN)
            self.advert_btn.add_flag(lv.obj.FLAG.HIDDEN)
            self.share_qr_btn.add_flag(lv.obj.FLAG.HIDDEN)
            self._show(self.new_id_btn, False)
        else:
            self.identity_label.set_text("Identity: not generated")
            self._show(self.gen_id_btn, True)
            self._show(self.backup_id_btn, False)
            self._show(self.advert_btn, False)
            self._show(self.share_qr_btn, False)
            self._show(self.new_id_btn, False)

    def _ask_new_identity(self):
        """F-ID-5: a new identity replaces the old one; there is no way back without a backup."""
        confirm("Make a NEW identity?\nThis badge becomes a different node: contacts must add "
                "it again, DMs to the old one do not arrive, and saved server passwords cannot "
                "be read any more. Make a backup to SD first if you may want the old one back.",
                self._generate_identity, yes="New identity", no="Cancel")

    @staticmethod
    def _show(widget, on):
        if on:
            widget.remove_flag(lv.obj.FLAG.HIDDEN)
        else:
            widget.add_flag(lv.obj.FLAG.HIDDEN)

    def _generate_identity(self):
        # keygen is slow (pure-Python) -> run off the UI thread; ignore re-taps while busy
        if self._keygen_busy:
            return
        self._keygen_busy = True
        self.update_ui_threadsafe_if_foreground(
            lambda: self.identity_label.set_text("Generating identity...\n(may take a while)"))
        try:
            import _thread
            from mpos import TaskManager
            _thread.stack_size(TaskManager.good_stack_size())
            _thread.start_new_thread(self._generate_identity_thread, ())
        except Exception as e:
            print("MeshCoreHome: could not start keygen thread:", repr(e))
            self._generate_identity_thread()

    def _generate_identity_thread(self):
        pub = None
        try:
            pub = MeshCoreManager.get_instance().generate_identity()
        except Exception as e:
            print("MeshCoreHome: keygen failed:", repr(e))
        finally:
            self._keygen_busy = False
        self.update_ui_threadsafe_if_foreground(
            lambda: (self._refresh_identity(),
                     None if pub else self.identity_label.set_text(
                         self.identity_label.get_text() + "\nCould not make an identity.")))

    def _backup_identity(self):
        confirm("The backup file holds the PRIVATE key: whoever has it can be this badge on "
                "the mesh and read its DMs. Keep the SD card to yourself, or delete the file "
                "after copying it somewhere safe.", self._backup_identity_now,
                yes="Back up", no="Cancel")

    def _backup_identity_now(self):
        ok, info = MeshCoreManager.get_instance().backup_identity_to_sd()
        msg = ("Backed up to %s" % info) if ok else ("Backup failed: %s" % info)
        print("MeshCoreHome: backup ->", msg)
        self.update_ui_threadsafe_if_foreground(
            lambda: self.identity_label.set_text(self.identity_label.get_text() + "\n" + msg))

    def _advertise_now(self):
        dialog("Everyone: through the repeaters (flood).\nNearby: only nodes that hear "
               "this badge directly (zero hop).",
               [("Everyone", lambda: self._advertise(True), None),
                ("Nearby", lambda: self._advertise(False), None),
                ("Cancel", None, None)], "Advertise")

    def _advertise(self, flood):
        # signing is slow -> run off the UI thread; ignore re-taps while busy
        if self._advert_busy:
            return
        self._advert_flood = flood
        self._advert_busy = True
        self.update_ui_threadsafe_if_foreground(
            lambda: self.identity_label.set_text(self.identity_label.get_text() + "\nAdvertising..."))
        try:
            import _thread
            from mpos import TaskManager
            _thread.stack_size(TaskManager.good_stack_size())
            _thread.start_new_thread(self._advertise_thread, ())
        except Exception:
            self._advertise_thread()

    def _advertise_thread(self):
        ok, err = False, "?"
        try:
            ok, err = MeshCoreManager.get_instance().advertise(getattr(self, "_advert_flood", True))
        except Exception as e:
            err = str(e) or repr(e)
        finally:
            self._advert_busy = False
        line = "Advertised." if ok else ("Advert failed: %s" % err)
        self.update_ui_threadsafe_if_foreground(
            lambda: (self._refresh_identity(),
                     self.identity_label.set_text(self.identity_label.get_text() + "\n" + line)))

    def _share_contact(self):
        m = MeshCoreManager.get_instance()
        uri = m.contact_uri()
        if not uri:
            return
        self.startActivity(Intent(activity_class=ShareQRActivity, extras={
            "uri": uri,
            "title": "Scan to add " + m.nickname(),
            "note": "Scan in the MeshCore mobile app\n(Add Contact) to message me."}))

    def _prompt_name(self):
        current = MeshCoreManager.get_instance().nickname()
        setting = {"key": "name", "title": "Set name", "ui": "textarea",
                   "placeholder": current}
        self.startActivityForResult(
            Intent(activity_class=InputActivity, extras={"setting": setting, "value": current}),
            self._on_name_result)

    def _on_name_result(self, result):
        if not result or not result.get("result_code"):
            return
        name = result.get("data", {}).get("value", "").strip()
        if name and MeshCoreManager.get_instance().set_nickname(name):
            lv.async_call(lambda _: self.name_label.set_text("Name: " + name), None)

    @staticmethod
    def _build_firmware_line(tab):
        """Show the coprocessor firmware version, flagged when it is below the minimum."""
        try:
            version, supported = MeshCoreManager.coprocessor_status()
        except Exception:
            return
        if version is None:
            return          # not a fri3d_2026 badge (or unreadable) -- nothing useful to say
        fmt = mcbadge_version.format_version
        lbl = lv.label(tab)
        lbl.set_long_mode(lv.label.LONG_MODE.WRAP)
        lbl.set_width(lv.pct(100))
        lbl.set_style_text_font(lv.font_montserrat_14, lv.PART.MAIN)
        if supported:
            lbl.set_text("Badge firmware: %s" % fmt(version))
        else:
            lbl.set_text("Badge firmware: %s  -- UNSUPPORTED, needs %s. Update MicroPythonOS."
                         % (fmt(version), fmt(mcbadge_version.MIN_CH32_FW)))
            lbl.set_style_text_color(lv.color_hex(RED), lv.PART.MAIN)


    def _restart_radio(self):
        print("MeshCoreHome: restart radio requested")
        MeshCoreManager.get_instance().restart()

    def _sync_service_button(self, on=None):
        if self.service_btn_label is None:
            return
        if on is None:
            on = MeshCoreManager.get_instance().is_service_enabled()
        self.service_btn_label.set_text(
            "Radio service: ON  (tap to turn off)" if on else "Radio service: OFF  (tap to turn on)")

    def _on_service_button(self):
        m = MeshCoreManager.get_instance()
        want = not m.is_service_enabled()
        confirm("Turn the radio service ON?" if want else "Turn the radio service OFF?",
                lambda: m.set_service_enabled(want), yes="Yes", no="No")

    # --- live diagnostics --------------------------------------------------- #
    @staticmethod
    def _fmt_status(s):
        if not s["enabled"]:
            return "Radio service: OFF"
        if not s["ready"]:
            return "Radio: recovering..." if s["recovering"] else "Radio: starting..."
        state = {"listening": "listening (RX)", "transmitting": "transmitting",
                 "standby": "idle (standby)", "tuning": "tuning",
                 "stuck": "STUCK -- power-cycle the badge"}.get(s["mode"], "starting...")
        lines = ["Radio: " + state]
        rx = s["last_rx_ms"]
        seen = ("  (%ds ago)" % (rx // 1000)) if (rx is not None and rx < 3600000) else ""
        lines.append("Received %d pkts%s" % (s["rx_count"], seen))
        lines.append("Sent %d" % s["tx_count"] + ("  (%d queued)" % s["tx_pending"] if s["tx_pending"] else ""))
        if s["reinits"]:
            # Radio resets are the number fri3d-meshcore#7 wants compared across OS versions,
            # so show the CH32 reset count next to the re-init count rather than only logging it.
            line = "Auto-recoveries: %d  (resets %d" % (s["reinits"], s["ch32_resets"])
            if s["ch32_reset_fails"]:
                line += ", %d unconfirmed" % s["ch32_reset_fails"]
            lines.append(line + ")")
        lines.append("Discovered %d  Contacts %d" % (s["nodes"], s["contacts"]))
        return "\n".join(lines)

    def _diag_tick(self):
        if self.diag_label is None:
            return
        try:
            self.diag_label.set_text(self._fmt_status(MeshCoreManager.get_instance().radio_status()))
        except Exception as e:
            print("MeshCoreHome: diag tick error:", repr(e))

    # --- MENU: a context menu for the focused row --------------------------- #
    def _on_menu(self):
        try:
            tab = self.tabview.get_tab_active()
        except Exception:
            tab = 0
        key = self._focused
        m = MeshCoreManager.get_instance()
        if tab == 0:
            self._chats_menu(key[1] if key and key[0] == "chat" else None)
        elif tab == 1 and key and key[0] == "contact":
            self._contact_menu(key[1])
        elif tab == 1:
            self._discovered_menu()
        elif tab == 2 and key and key[0] == "channel":
            self._channel_menu(key[1])
        else:
            self._system_drawer()

    def _channel_menu(self, name):
        """MENU on a channel, or a long press on it."""
        m = MeshCoreManager.get_instance()
        items = [("Share", lambda: self._share_channel(name)),
                 ("Mark read", lambda: m.clear_unread(name)),
                 ("Mute" if not m.is_muted(name) else "Unmute",
                  lambda: m.set_muted(name, not m.is_muted(name))),
                 ("Keep (days)", lambda: self._channel_retention(name)),
                 ("Flood scope", lambda: self._channel_scope(name))]
        if m.channel_kind(name) == "private":
            items.insert(1, ("Rename", lambda: self._rename_channel(name)))
        if name != "Public":
            items.append(("Delete", lambda: self._ask_delete_channel(name)))
        menu(name, items)

    def _system_drawer(self):
        # Nothing of ours to offer: the system drawer after all. It may only be asked while
        # the gating is off, because toggle_drawer() itself calls this method back when the
        # gating is on (which recursed until the stack ran out).
        InputManager.set_drawer_open_disabled(False)
        try:
            from mpos.ui import topmenu
            topmenu.toggle_drawer()
        finally:
            InputManager.set_drawer_open_disabled(True, cb=self._on_menu)

    def _contact_menu(self, pub):
        """MENU on a contact, or a long press on it."""
        m = MeshCoreManager.get_instance()
        on = not m.is_favorite(pub)
        c = m.get_contact(pub) or {}
        menu(c.get("name") or "Contact", [
            ("Chat", lambda: self._open_contact(pub, c.get("type"))),
            ("Info", lambda: self._contact_info(pub)),
            ("Unfavorite" if not on else "Favorite", lambda: self._favorite(pub, on)),
            ("Remove", lambda: self._ask_delete_contact(pub, c.get("name"))),
        ])

    def _contact_info(self, pubkey_hex):
        self.startActivity(Intent(activity_class=ContactActivity, extras={"pubkey": pubkey_hex}))

    def _rename_channel(self, name):
        m = MeshCoreManager.get_instance()
        setting = {"key": "rename", "title": "Rename channel", "ui": "textarea",
                   "note": "A private channel's name is only a label here; the key is what "
                           "makes it private."}

        def _on_result(result, old=name):
            if not result or not result.get("result_code"):
                return
            new = (result.get("data", {}).get("value") or "").strip()
            ok, err = m.rename_channel(old, new)
            if not ok:
                notice(err)
        self.startActivityForResult(Intent(activity_class=InputActivity,
                                           extras={"setting": setting, "value": name}), _on_result)

    def _channel_scope(self, name):
        m = MeshCoreManager.get_instance()
        general = m.get_setting("flood_scope") or "off"
        setting = {"key": "scope", "title": name + ": flood scope", "ui": "textarea",
                   "placeholder": "empty = general setting (%s)" % general,
                   "note": "The region this channel's messages are flooded in, like be. Empty "
                           "follows the general setting (now: %s); - sends this channel "
                           "unscoped. Repeaters that do not know the region drop the "
                           "message." % general}

        def _on_result(result, n=name):
            if not result or not result.get("result_code"):
                return
            ok, err = m.set_channel_scope(n, result.get("data", {}).get("value"))
            if not ok:
                notice(err)
        self.startActivityForResult(Intent(activity_class=InputActivity,
                                           extras={"setting": setting, "value": m.channel_scope(name)}),
                                    _on_result)

    def _channel_retention(self, name):
        m = MeshCoreManager.get_instance()
        setting = {"key": "retention", "title": name + ": keep messages (days)", "ui": "slider",
                   "min": 0, "max": 365,
                   "note": "0 = use the general setting. Messages older than this are deleted."}

        def _on_result(result, n=name):
            if not result or not result.get("result_code"):
                return
            try:
                days = int(float(result.get("data", {}).get("value")))
            except (TypeError, ValueError):
                return
            m.set_channel_opt(n, "retention_d", days)
            m.apply_retention()
        self.startActivityForResult(Intent(activity_class=InputActivity,
                                           extras={"setting": setting,
                                                   "value": str(m.get_channel_opt(name, "retention_d", 0))}),
                                     _on_result)

    # --- lifecycle ---------------------------------------------------------- #
    def _refresh_all(self):
        self._refresh_chats()
        self._refresh_contacts()
        self._refresh_channels()
        self._refresh_radio()

    def onResume(self, screen):
        super().onResume(screen)
        self.manager = MeshCoreManager.get_instance()
        # Before anything touches the radio: if the coprocessor firmware is too old, say so.
        self._nag_if_unsupported()
        # only run the radio when the service is enabled (the Me-tab toggle is the control)
        if self.manager.is_service_enabled() and not self.manager.is_running():
            print("MeshCoreHome: service enabled, starting manager")
            self.manager.start()
        self.manager.ensure_identity()   # first start (radio off too): mint a key + a name
        self._refresh_all()
        self._refresh_identity()
        self._sub = lambda ev, data: self._on_event(ev, data)
        self.manager.add_subscriber(self._sub)
        # live radio diagnostics on the Me tab, refreshed while this screen is foreground
        self._diag_tick()
        if self._diag_timer is None:
            self._diag_timer = lv.timer_create(lambda t: self._diag_tick(), 2000, None)
        # MENU is ours while this screen is in front: it opens a menu for the focused row.
        InputManager.set_drawer_open_disabled(True, cb=self._on_menu)

    def onPause(self, screen):
        super().onPause(screen)
        InputManager.set_drawer_open_disabled(False)    # hand MENU back to the system
        if self.manager is not None and self._sub is not None:
            self.manager.remove_subscriber(self._sub)
            self._sub = None
        for timer in (self._diag_timer, self._refresh_timer):
            if timer is not None:
                try:
                    timer.delete()
                except Exception:
                    pass
        self._diag_timer = None
        self._refresh_timer = None

    def _refresh_soon(self, what="all"):
        """Rebuild the lists shortly: one rebuild for a burst of events.

        On a busy mesh an advert arrives every few seconds, and with a hundred discovered nodes
        a rebuild of the list is real work. Events that arrive inside the delay fold into it."""
        # the scope widens: a node event and then a message within the delay need "all"
        pending = getattr(self, "_refresh_what", None)
        self._refresh_what = what if pending in (None, what) else "all"
        if self._refresh_timer is not None:
            return
        try:
            self._refresh_timer = lv.timer_create(lambda t: self._refresh_now(), 700, None)
            self._refresh_timer.set_repeat_count(1)
        except Exception as e:
            print("MeshCoreHome: refresh timer failed:", repr(e))
            self._refresh_now()

    def _refresh_now(self, what=None):
        self._refresh_timer = None
        what = what or getattr(self, "_refresh_what", None) or "all"
        self._refresh_what = None
        if what == "contacts":
            self._refresh_contacts()
        else:
            self._refresh_all()

    def _on_event(self, event, data):
        # runs on the manager's worker thread -> marshal to the UI only if still foreground
        ui = self.update_ui_threadsafe_if_foreground
        if event == "node":
            ui(lambda: self._refresh_soon("contacts"))
        elif event in ("contacts", "dm", "unread", "channels", "message"):
            ui(self._refresh_soon)
        elif event == "identity":
            ui(lambda: (self._refresh_identity(), self._refresh_name(), self._refresh_soon()))
        elif event == "nickname":
            ui(lambda: (self._refresh_name(), self._refresh_soon()))
        elif event == "settings":
            ui(self._refresh_radio)
        elif event == "service":
            ui(lambda: self._sync_service_button(data))
        elif event == "contacts_full":
            ui(lambda: notice("The contact list is full (%d). New nodes are not added: remove "
                              "a contact, or raise the limit in Messaging settings." % data))


# --------------------------------------------------------------------------- #
# Settings: a list of rows, each one edited with the OS's InputActivity
# --------------------------------------------------------------------------- #
class DiscoverActivity(Activity):
    """Which repeaters can this badge reach directly (F-CT-7)? Sends one discover request when
    it opens; each repeater in range answers after a random delay with how well it heard us.
    A tap opens the repeater."""

    def __init__(self):
        super().__init__()
        self.list = None
        self.head = None
        self._sub = None
        self._timer = None
        self._dirty = True

    def onCreate(self):
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        self.head = label(col, "Repeaters nearby", lv.font_montserrat_16)
        bar = hrow(col)
        button(bar, "Ask again", self._ask, grow=1)
        self.list = rows_container(col)
        self.setContentView(col)
        self._ask()

    def onResume(self, screen):
        super().onResume(screen)
        self._sub = lambda ev, data: self._on_event(ev)
        MeshCoreManager.get_instance().add_subscriber(self._sub)
        self._timer = lv.timer_create(lambda t: self._tick(), 1000, None)
        self._dirty = True

    def onPause(self, screen):
        super().onPause(screen)
        if self._sub is not None:
            MeshCoreManager.get_instance().remove_subscriber(self._sub)
            self._sub = None
        if self._timer is not None:
            self._timer.delete()
            self._timer = None

    def _ask(self):
        ok, err = MeshCoreManager.get_instance().discover_repeaters()
        if not ok:
            notice(err or "Could not send")
        self._dirty = True

    def _on_event(self, event):
        if event == "discover":
            self._dirty = True

    def _tick(self):
        m = MeshCoreManager.get_instance()
        found, waiting = m.discovered()
        if not self._dirty and waiting:
            return
        was_waiting = getattr(self, "_was_waiting", None)
        if not self._dirty and was_waiting == waiting:
            return
        self._dirty = False
        self._was_waiting = waiting
        self.head.set_text("Repeaters nearby: %d%s" % (len(found), ", listening..." if waiting else ""))
        self.list.clean()
        if not found:
            hint(self.list, "Waiting for answers (up to a minute)." if waiting else
                 "No repeater answered. Only repeaters in direct radio range answer.")
        for r in found:
            pub = r["pubkey"]
            list_row(self.list, "%s  %s" % (r.get("name") or "repeater", pub[:2]),
                     lambda p=pub: self.startActivity(Intent(activity_class=ServerActivity,
                                                             extras={"pubkey": p})),
                     sub="heard us at SNR %.1f, we hear it at %s%s" % (
                         r["snr_in"], "SNR %.1f" % r["snr_out"] if r.get("snr_out") is not None else "?",
                         ", %d dBm" % r["rssi"] if r.get("rssi") is not None else ""))


class PhoneAppActivity(Activity):
    """The MeshCore phone app uses the badge as its radio over Bluetooth (F-CP-1): on/off, the
    name and PIN to pair with, and whether a phone is connected. Refreshed every 2 s."""

    def __init__(self):
        super().__init__()
        self.state = None
        self.toggle = None
        self._timer = None

    def onCreate(self):
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        label(col, "Phone app (Bluetooth)", lv.font_montserrat_16)
        self.state = label(col, "", lv.font_montserrat_14)
        self.toggle = button(col, "Turn on", self._toggle)
        button(col, "Forget paired phones", self._forget)
        label(col, "In the MeshCore app, add a Bluetooth device and pick the name above; "
                   "type the PIN when the phone asks. The badge stays a normal node: its "
                   "contacts, channels and messages are what the app shows. Bluetooth "
                   "takes most of the badge's fast memory, so leave it off when you do not "
                   "use it.", lv.font_montserrat_14)
        self.setContentView(col)

    def onResume(self, screen):
        super().onResume(screen)
        self._timer = lv.timer_create(lambda t: self._tick(), 2000, None)
        self._tick()

    def onPause(self, screen):
        super().onPause(screen)
        if self._timer is not None:
            self._timer.delete()
            self._timer = None

    def _tick(self):
        if self.state is None:
            return
        st = MeshCoreManager.get_instance().companion_status()
        if not st["on"]:
            text = "Off."
        elif st["failed"]:
            text = "Bluetooth could not start. Turn it off and on again."
        elif not st["running"] and st.get("low_memory"):
            text = ("Not enough memory for Bluetooth: WiFi was used since the badge started, "
                    "and it keeps that memory. To use the phone app, forget the saved WiFi "
                    "networks (Settings, WiFi) and restart the badge.")
        elif not st["running"] and st.get("wifi_wait"):
            text = "Waiting for WiFi to finish what it is doing..."
        elif not st["running"]:
            text = "Starting (after the radio is up)..."
        elif st["connected"]:
            text = "Connected%s%s." % (", paired" if st["paired"] else ", not paired yet",
                                      (": " + st["app"]) if st["app"] else "")
        else:
            text = "Waiting for a phone."
        if st["running"] and st.get("wifi_held"):
            text += "\nWiFi is paused while the phone link is on (not enough memory for both)."
        if st.get("refused") and not st["paired"]:
            text += "\n%d commands ignored: the phone must pair with the PIN." % st["refused"]
        self.state.set_text("%s\nName: %s\nPIN: %06d" % (text, st["name"], st["pin"]))
        self.toggle.get_child(0).set_text("Turn off" if st["on"] else "Turn on")

    def _toggle(self):
        m = MeshCoreManager.get_instance()
        m.set_setting("companion", not m.get_setting("companion"))
        self._tick()

    def _forget(self):
        confirm("Forget every paired phone? They pair again with the PIN.",
                lambda: MeshCoreManager.get_instance().companion_forget_phones(), yes="Forget")


class PacketLogActivity(Activity):
    """The packets the radio heard, newest first (F-RD-5): route, type, path, size and signal,
    marked "decoded" when this app understood it (an advert, a message for us, an answer).
    Kept in memory, the last 100. Refreshed at most every 2 s while it is on screen."""

    def __init__(self):
        super().__init__()
        self.text = None
        self.head = None
        self._sub = None
        self._timer = None
        self._dirty = True

    def onCreate(self):
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(4, 0)
        self.head = label(col, "Packet log", lv.font_montserrat_16)
        self.text = label(col, "", lv.font_montserrat_14)
        self.setContentView(col)

    def onResume(self, screen):
        super().onResume(screen)
        self._dirty = True
        self._sub = lambda ev, data: self._on_event(ev)
        MeshCoreManager.get_instance().add_subscriber(self._sub)
        self._timer = lv.timer_create(lambda t: self._tick(), 2000, None)
        self._tick()

    def onPause(self, screen):
        super().onPause(screen)
        if self._sub is not None:
            MeshCoreManager.get_instance().remove_subscriber(self._sub)
            self._sub = None
        if self._timer is not None:
            self._timer.delete()
            self._timer = None

    def _on_event(self, event):
        if event == "packet":
            self._dirty = True          # drawn by the timer, on the UI thread

    def _tick(self):
        if not self._dirty or self.text is None:
            return
        self._dirty = False
        m = MeshCoreManager.get_instance()
        pkts = m.get_packets()
        s = m.radio_status()
        self.head.set_text("Packet log: %d received, %d sent" % (s.get("rx_count") or 0,
                                                                  s.get("tx_count") or 0))
        self.text.set_text("\n".join(pkts) if pkts else "Nothing heard yet.")


class SearchActivity(Activity):
    """The messages that match a search (F-UX-5); a tap opens the chat. Extras: query."""

    def onCreate(self):
        intent = self.getIntent()
        query = ((intent.extras if intent is not None else {}) or {}).get("query") or ""
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        hits = MeshCoreManager.get_instance().search_messages(query)
        label(col, "\"%s\": %s" % (query, "%d found" % len(hits) if hits else "nothing found"),
              lv.font_montserrat_16)
        lst = rows_container(col)
        for h in hits:
            when = ("%s %s" % (mcbadge_clock.format_day(h["ts"]), mcbadge_clock.format_time(h["ts"]))
                    ).strip() if h["ts"] else ""
            list_row(lst, "%s  %s" % (h["title"], when),
                     lambda k=h["key"], kind=h["kind"]: self._open(k, kind),
                     sub="%s: %s" % (h["sender"], h["text"]))
        if len(hits) >= 40:
            hint(lst, "The newest 40. Add a word to narrow it down.")
        self.setContentView(col)

    def _open(self, key, kind):
        cls = DMChatActivity if kind == "dm" else ChannelChatActivity
        extra = {"pubkey": key} if kind == "dm" else {"channel": key}
        self.startActivity(Intent(activity_class=cls, extras=extra))


class SettingsListActivity(Activity):
    """A list of settings rows.

    Intent extras: "title" and "items". An item is a dict:
      title                 text of the row
      name                  the setting's key, or ("group", "field") for one field of a dict
      ui                    "dropdown", "radiobuttons", "slider" or "textarea"
      options               [(label, value)] for dropdown / radiobuttons
      min, max              for slider
      note, help            shown while editing / under the row
      get(), on_save(value) optional: read the value, and store it (returns (ok, err))
      readonly              a row that only shows a value
    Every change goes through MeshCoreManager.set_setting(), which validates it and applies
    it (a radio setting re-tunes the radio)."""

    def __init__(self):
        super().__init__()
        self.items = []
        self.list = None
        self.pending = None            # the item being edited

    def onCreate(self):
        intent = self.getIntent()
        extras = (intent.extras if intent is not None else {}) or {}
        self.items = list(extras.get("items") or [])
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        label(col, extras.get("title") or "Settings", lv.font_montserrat_16)
        self.list = rows_container(col)
        self._fill()
        self.setContentView(col)

    def onResume(self, screen):
        super().onResume(screen)
        # A dialog from a failed save, or a value changed elsewhere: show what is true now.
        self._fill()

    @staticmethod
    def _typed(item, raw):
        """The option's own value for what InputActivity returned (it returns strings)."""
        for _lbl, value in item.get("options", ()):
            if str(value) == str(raw):
                return value
        try:
            if item.get("ui") == "slider" or item.get("cast") == "int":
                return int(float(raw))
            if item.get("cast") == "float":
                return float(raw)
        except (TypeError, ValueError):
            return raw
        return raw

    def _value(self, item):
        if item.get("get"):
            return item["get"]()
        m = MeshCoreManager.get_instance()
        if "group" in item:
            return (m.get_setting(item["group"]) or {}).get(item["field"])
        if "name" in item:                    # (a row that opens another screen has none)
            return m.get_setting(item["name"])
        return None

    def _shown(self, item):
        v = self._value(item)
        if v in (None, "") and item.get("empty"):
            return item["empty"]                # what an empty value means, e.g. "off"
        for lbl, value in item.get("options", ()):
            if str(value) == str(v):
                return lbl
        return "" if v is None else str(v)

    def _fill(self):
        self.list.clean()
        for item in self.items:
            sub = self._shown(item)
            if item.get("help"):
                sub = (sub + "  " if sub else "") + item["help"]
            list_row(self.list, item["title"], None if item.get("readonly") else
                     (lambda it=item: self._edit(it)), sub=sub or None)

    def _edit(self, item):
        if item.get("activity"):
            self.startActivity(Intent(activity_class=item["activity"], extras=item.get("extras") or {}))
            return
        self.pending = item
        setting = {"key": item.get("name") or item.get("field") or "", "title": item["title"],
                   "ui": item.get("ui", "textarea"), "note": item.get("note", "")}
        if item.get("ui") in ("dropdown", "radiobuttons"):
            setting["ui_options"] = [(lbl, str(value)) for lbl, value in item["options"]]
        if item.get("ui") == "slider":
            setting["min"] = item.get("min", 0)
            setting["max"] = item.get("max", 100)
        if item.get("ui") == "textarea":
            setting["placeholder"] = item.get("placeholder", "")
        cur = self._value(item)
        self.startActivityForResult(
            Intent(activity_class=InputActivity,
                   extras={"setting": setting, "value": "" if cur is None else str(cur)}),
            self._on_result)

    def _on_result(self, result):
        item = self.pending
        if item is None or not result or not result.get("result_code"):
            return
        self.pending = None
        value = self._typed(item, result.get("data", {}).get("value"))
        lv.async_call(lambda _: self._save(item, value), None)

    def _save(self, item, value):
        m = MeshCoreManager.get_instance()
        try:
            if item.get("on_save"):
                ok, err = item["on_save"](value)
            elif "group" in item:
                data = dict(m.get_setting(item["group"]) or {})
                data[item["field"]] = value
                ok, err = m.set_setting(item["group"], data)
            else:
                ok, err = m.set_setting(item["name"], value)
        except Exception as e:
            ok, err = False, str(e)
        if not ok:
            notice(err or "Could not save that")
        self._fill()


def radio_items():
    """The rows of "Radio settings" (F-RD-1): a MeshCore preset, or your own values."""
    m = MeshCoreManager.get_instance()
    titles = mcbadge_presets.preset_titles()

    def use_now():
        return "custom" if m.get_setting("preset") is None else "preset"

    def set_use(value):
        if value == "custom":
            # start the custom values from what is in use now, so nothing silently changes
            # (without the power: "Transmit power" stays the one setting for it)
            now = dict(m.radio())
            now.pop("power", None)
            ok, err = m.set_setting("custom_radio", now)
            if not ok:
                return (ok, err)
            return m.set_setting("preset", None)
        title = m.get_setting("preset") or mcbadge_presets.DEFAULT_PRESET
        return m.set_setting("preset", title)        # the custom values are kept for later

    custom = {"group": "custom_radio"}
    return [
        {"title": "In use now", "readonly": True, "get": lambda: m.radio_info()["description"],
         "help": "match your local mesh"},
        {"title": "Use", "ui": "radiobuttons", "get": use_now, "on_save": set_use,
         "options": [("A MeshCore preset", "preset"), ("My own values", "custom")]},
        {"title": "Preset", "name": "preset", "ui": "dropdown",
         "options": [(t, t) for t in titles], "help": "what nearby nodes use",
         "note": "Pick the preset your local mesh uses. Everyone has to be on the same one."},
        dict(custom, title="Frequency", field="freq", ui="textarea", cast="float",
             note="In MHz, e.g. 869.618. Must stay inside the band you may use."),
        dict(custom, title="Bandwidth", field="bw", ui="dropdown",
             options=[("%s kHz" % b, b) for b in mcbadge_presets.BANDWIDTHS]),
        dict(custom, title="Spreading factor", field="sf", ui="dropdown",
             options=[("SF%d" % sf, sf) for sf in range(mcbadge_presets.SF_MIN,
                                                        mcbadge_presets.SF_MAX + 1)]),
        dict(custom, title="Coding rate", field="cr", ui="dropdown",
             options=[("4/%d" % cr, cr) for cr in range(mcbadge_presets.CR_MIN,
                                                        mcbadge_presets.CR_MAX + 1)]),
        {"title": "Transmit power", "name": "tx_power", "ui": "slider", "min": 0, "max": 22,
         "help": "dBm"},
    ]


def message_items():
    """The rows of "Messaging" (F-DM-2, F-DT-3)."""
    return [
        {"title": "Path hash size", "name": "path_hash_mode", "ui": "radiobuttons",
         "options": [("1-byte (max 64 hops)", 0), ("2-byte (max 32 hops)", 1),
                     ("3-byte (max 21 hops)", 2)],
         "note": "Repeaters with firmware older than 1.14 drop 2-byte and 3-byte messages."},
        {"title": "Flood scope (region)", "name": "flood_scope", "ui": "textarea",
         "placeholder": "empty = no scope", "empty": "off (unscoped)",
         "note": "The region your messages, adverts and requests are flooded in, as current "
                 "MeshCore apps do (for example: be). Repeaters that refuse unscoped floods "
                 "only pass on scoped ones. Empty: unscoped."},
        {"title": "DM attempts", "name": "dm_attempts", "ui": "slider", "min": 1, "max": 4,
         "help": "per route",
         "note": "How often a direct message is sent before the route is given up on. With a "
                 "route it is tried this often directly, then as often again flooded."},
        {"title": "Retry after", "name": "retry_after_s", "ui": "slider", "min": 5, "max": 120,
         "help": "seconds",
         "note": "How long to wait for a delivery confirmation before a message is sent again."},
        {"title": "Messages kept", "name": "max_messages", "ui": "slider", "min": 20, "max": 500,
         "help": "per chat",
         "note": "Older messages are dropped when a chat grows beyond this."},
        {"title": "Contacts", "name": "max_contacts", "ui": "slider", "min": 10, "max": 300,
         "help": "at most",
         "note": "A full list takes no new contacts (also not automatically): remove one first."},
        {"title": "Answer test messages", "name": "test_reply", "ui": "radiobuttons",
         "options": [("On", True), ("Off", False)],
         "help": "with hops and path",
         "note": "Answer a message with the word \"test\" in it, on the #test channel or to a "
                 "contact, with its hops and the repeaters it came through, e.g. "
                 "\"@[Bob] ack Dendermonde 2 hops 2f,5b\". Once a minute "
                 "per sender; not on muted channels. Badges with the same answer text are a "
                 "team: on #test only the first of them answers. Other channels (also Public) get no answer."},
        {"title": "Test answer text", "name": "test_reply_text", "ui": "textarea",
         "placeholder": "ack Dendermonde", "empty": "ack",
         "note": "The start of the answer, before the hops and path. Empty: \"ack\". "
                 "Give all your badges the same text: then only one of them answers a test."},
    ]


def notify_items():
    """The rows of "Notifications & adverts" (F-NT-1, F-ID-2)."""
    return [
        {"title": "LED flash", "name": "led_notify", "ui": "radiobuttons",
         "options": [("On", True), ("Off", False)],
         "help": "new message",
         "note": "Light the badge's LEDs for a few seconds when a message arrives while the "
                 "app is not in front: green for a DM, blue for a channel."},
        {"title": "New chat nodes", "name": "notify_new_node", "ui": "radiobuttons",
         "options": [("Notify", True), ("Quiet", False)],
         "help": "heard for the first time",
         "note": "A notification when a chat node is heard for the first time since the badge "
                 "started (not a contact yet). One notification, replaced by the next one."},
        {"title": "Advertise automatically", "name": "auto_advert_h", "ui": "dropdown",
         "options": [("Off", 0), ("Every 3 hours", 3), ("Every 6 hours", 6),
                     ("Every 12 hours", 12), ("Once a day", 24)],
         "note": "Let other nodes find this badge without tapping Advertise now. Each one is a "
                 "flood, so it is never more often than every 3 hours."},
    ] + [
        # A slider, not a dropdown: the open 24-hour list is taller than the screen, and
        # scrolling it crashed the badge (2026-12-15; display and LoRa share one SPI bus).
        # The options only give the row its "22:00" text.
        {"title": "Quiet hours: from", "name": "quiet_start", "ui": "slider", "min": 0, "max": 23,
         "options": [("%02d:00" % h, h) for h in range(24)],
         "help": "same as 'until' = off",
         "note": "The hour (0 to 23) from which a message does not raise a system notification, "
                 "so the buzzer stays quiet. The LEDs still flash. Same as 'until' = off."},
        {"title": "Quiet hours: until", "name": "quiet_end", "ui": "slider", "min": 0, "max": 23,
         "options": [("%02d:00" % h, h) for h in range(24)],
         "note": "The hour (0 to 23) at which the quiet hours end."},
        {"title": "Add nearby chat nodes", "name": "auto_add_hops", "ui": "dropdown",
         "options": [("Off", 0), ("In direct range", 1), ("Up to 1 hop away", 2),
                     ("Up to 2 hops away", 3), ("Up to 3 hops away", 4), ("Up to 5 hops away", 5)],
         "note": "Add a chat node as a contact by itself when it is heard this near, so people "
                 "around you can message you without looking you up."},
    ]


def list_items():
    """The rows of "Sorting and lists" (F-CH-4, F-CH-5, F-DT-3)."""
    return [
        {"title": "Sort the Chats tab", "name": "chats_sort", "ui": "radiobuttons",
         "options": [("Newest message first", "recent"), ("By name", "name")]},
        {"title": "Sort the channels", "name": "channel_sort", "ui": "radiobuttons",
         "options": [("As they were added", "added"), ("By name", "name")]},
        {"title": "Keep messages", "name": "retention_d", "ui": "slider", "min": 0, "max": 365,
         "help": "days, 0 = always",
         "note": "Messages older than this are deleted (a channel can keep them longer: its "
                 "menu in the Channels tab)."},
        {"title": "Blocked senders", "activity": ListEditorActivity, "extras": blocked_list_extras(),
         "help": "dropped on channels"},
    ]


# --------------------------------------------------------------------------- #
# Repeater settings (F-RP-5, write)
# --------------------------------------------------------------------------- #
_RISK_TEXT = {
    mcbadge_rptcfg.RISK_SERVICE: "This changes how the repeater serves everyone around it.",
    mcbadge_rptcfg.RISK_REBOOT: "The repeater is off the air for a moment, and changes that wait "
                                "for a reboot take effect.",
    mcbadge_rptcfg.RISK_ACCESS: "This changes who can log in to the repeater.",
}
_CLI_TIMEOUT_S = 15


class RepeaterSettingsActivity(Activity):
    """The settings of a repeater we are admin of, read and changed over the air.

    Intent extras: pubkey, section (None for the overview). Every command is built by
    mcbadge_rptcfg from a known setting and a checked value; nothing typed goes out as a
    command. Commands go one at a time: the next leaves when the answer to the previous one
    is in, or after _CLI_TIMEOUT_S seconds."""

    def __init__(self):
        super().__init__()
        self.pubkey = None
        self.section = None
        self.list = None
        self.status = None
        self._queue = []
        self._waiting = None          # (command, deadline)
        self._failed = set()
        self._sub = None
        self._timer = None
        self._dirty = True
        self._pending_edit = None
        self._note = ""

    # --- screen -------------------------------------------------------------
    def onCreate(self):
        extras = (self.getIntent().extras if self.getIntent() is not None else {}) or {}
        self.pubkey = extras.get("pubkey")
        self.section = extras.get("section")
        m = MeshCoreManager.get_instance()
        e = m.server(self.pubkey) or {}
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        name = e.get("name") or (m.get_node(self.pubkey) or {}).get("name") or "Repeater"
        label(col, "%s: %s" % (name, self.section or "settings"), lv.font_montserrat_16)
        self.status = label(col, "", lv.font_montserrat_14)
        if self.section:
            bar = hrow(col)
            button(bar, "Read again", self._read_all, grow=1)
        self.list = rows_container(col)
        self.setContentView(col)

    def onResume(self, screen):
        super().onResume(screen)
        m = MeshCoreManager.get_instance()
        self._sub = lambda ev, data: self._on_event(ev, data)
        m.add_subscriber(self._sub)
        self._timer = lv.timer_create(lambda t: self._tick(), 1000, None)
        if self.section and not self._queue and self._waiting is None:
            self._queue = [c for c in self._reads() if m.cli_value(self.pubkey, c) is None]
            self._next()
        self._dirty = True

    def onPause(self, screen):
        super().onPause(screen)
        if self._sub is not None:
            MeshCoreManager.get_instance().remove_subscriber(self._sub)
            self._sub = None
        if self._timer is not None:
            self._timer.delete()
            self._timer = None

    def _reads(self):
        return [mcbadge_rptcfg.get_command(s[1]) for s in mcbadge_rptcfg.settings_in(self.section)]

    def _read_all(self):
        self._failed = set()
        self._queue = [c for c in self._reads() if c not in self._queue]
        if self._waiting is None:
            self._next()
        self._dirty = True

    def _fill(self):
        m = MeshCoreManager.get_instance()
        self.list.clean()
        if not self.section:
            for sec in mcbadge_rptcfg.SECTIONS:
                list_row(self.list, sec, lambda s=sec: self.startActivity(Intent(
                    activity_class=RepeaterSettingsActivity,
                    extras={"pubkey": self.pubkey, "section": s})))
            got = m.cli_value(self.pubkey, "get radio")
            list_row(self.list, "Radio: frequency, bandwidth, SF, CR", self._edit_radio,
                     sub=got[0] if got else "tap to read and change")
            list_row(self.list, "Admin password", self._edit_password, sub="change, entered twice")
            list_row(self.list, "Regions", self._regions)
            list_row(self.list, "Permissions of a contact", self._permissions)
            list_row(self.list, "Actions", self._actions, sub="advert, clock sync, reboot, ...")
            hint(self.list, "Changes go over the air to the repeater and take some seconds each. "
                            "The app offers only settings it can check: no free commands, and "
                            "never power off, firmware update or a new identity.")
            return
        for s in mcbadge_rptcfg.settings_in(self.section):
            cmd = mcbadge_rptcfg.get_command(s[1])
            got = m.cli_value(self.pubkey, cmd)
            if got is not None:
                sub = got[0] if got[0] != "" else "(empty)"
                for lbl, val in s[3].get("choices", ()):
                    if val == got[0]:
                        sub = lbl
            elif self._waiting and self._waiting[0] == cmd:
                sub = "reading..."
            elif cmd in self._failed:
                sub = "no answer"
            else:
                sub = "not read yet"
            list_row(self.list, s[2], lambda st=s: self._edit(st), sub=sub)

    # --- the command queue ----------------------------------------------------
    def _next(self):
        if self._waiting is not None or not self._queue:
            return
        cmd = self._queue.pop(0)
        ok, err = MeshCoreManager.get_instance().server_cli(self.pubkey, cmd)
        if not ok:
            self._queue = []
            self._set_status(err or "Could not send")
            return
        if cmd in mcbadge_rptcfg.NO_REPLY:
            self._set_status("Sent: %s. The repeater is back in about ten seconds." % cmd)
            self._next()
            return
        self._waiting = (cmd, time.time() + _CLI_TIMEOUT_S)
        self._dirty = True

    def _tick(self):
        if self._waiting is not None and time.time() > self._waiting[1]:
            self._failed.add(self._waiting[0])
            self._set_status("No answer to: %s" % self._shown_cmd(self._waiting[0]))
            self._waiting = None
            self._next()
        if self._dirty:
            self._dirty = False
            self._fill()
            if self._waiting is not None:
                left = len(self._queue)
                self.status.set_text("Waiting for the repeater%s..." % (
                    " (%d more)" % left if left else ""))
            else:
                self.status.set_text(self._note)

    def _on_event(self, event, data):
        if event != "server" or not data or data[0] != self.pubkey or data[1] != "cli":
            return
        e = MeshCoreManager.get_instance().server(self.pubkey) or {}
        cli = e.get("cli") or {}
        if self._waiting is not None and cli.get("command") in (
                self._waiting[0], "password ***"):
            self._waiting = None
        if not self._is_read(cli.get("command") or ""):
            self._set_status("%s: %s" % (cli.get("command"), cli.get("reply")))
        self._dirty = True
        self._next()           # runs on the worker: server_cli only queues a packet

    @staticmethod
    def _is_read(cmd):
        return cmd.startswith("get ")

    @staticmethod
    def _shown_cmd(cmd):
        return "password ***" if cmd.startswith("password ") else cmd

    def _set_status(self, text):
        """The outcome of the last change; the timer puts it on screen (on the UI thread)."""
        self._note = text
        self._dirty = True

    def _send(self, cmd, after=None):
        """Queue one change, followed by the reads that show its effect."""
        self._queue = [cmd] + list(after or ()) + [c for c in self._queue if c not in (after or ())]
        self._set_status("Sending: %s" % self._shown_cmd(cmd))
        self._next()
        self._dirty = True

    def _confirm_send(self, cmd, after=None, extra=""):
        risk = mcbadge_rptcfg.risk_of(cmd)
        text = "Send to the repeater:\n%s" % self._shown_cmd(cmd)
        if extra:
            text += "\n\n" + extra
        elif risk in _RISK_TEXT:
            text += "\n\n" + _RISK_TEXT[risk]
        confirm(text, lambda: self._send(cmd, after), yes="Send")

    # --- editing one setting ------------------------------------------------
    def _edit(self, s):
        key, title, t = s[1], s[2], s[3]
        if t["kind"] == "onoff":
            menu(title, [("on", lambda: self._change(key, "on")),
                         ("off", lambda: self._change(key, "off"))])
            return
        if t["kind"] == "choice":
            menu(title, [(lbl, lambda v=val: self._change(key, v)) for lbl, val in t["choices"]])
            return
        got = MeshCoreManager.get_instance().cli_value(self.pubkey, mcbadge_rptcfg.get_command(key))
        self._input(title, got[0] if got else "", s[5], lambda v: self._change(key, v))

    def _input(self, title, value, note, then):
        self._pending_edit = then
        setting = {"key": "rpt", "title": title, "ui": "textarea", "note": note or "",
                   "placeholder": ""}
        self.startActivityForResult(
            Intent(activity_class=InputActivity, extras={"setting": setting, "value": value or ""}),
            self._on_input)

    def _on_input(self, result):
        then, self._pending_edit = self._pending_edit, None
        if then is None or not result or not result.get("result_code"):
            return
        value = result.get("data", {}).get("value")
        lv.async_call(lambda _: then("" if value is None else str(value)), None)

    def _change(self, key, text):
        cmd, err = mcbadge_rptcfg.set_command(key, text)
        if err:
            notice(err)
            return
        after = [mcbadge_rptcfg.get_command(key)]
        if mcbadge_rptcfg.risk_of(cmd) == mcbadge_rptcfg.RISK_NONE:
            self._send(cmd, after)
        else:
            self._confirm_send(cmd, after)

    # --- radio ------------------------------------------------------------------
    def _edit_radio(self):
        m = MeshCoreManager.get_instance()
        got = m.cli_value(self.pubkey, "get radio")
        if got is None:
            self._send("get radio")
            notice("Reading the repeater's radio settings. Tap the row again once they show.")
            return
        cur = mcbadge_rptcfg.parse_radio(got[0])
        self._input("Radio: MHz, kHz, SF, CR", ",".join(cur) if cur else got[0],
                    "frequency, bandwidth, spreading factor, coding rate, e.g. 869.618,62.5,8,8",
                    self._radio_values)

    def _radio_values(self, text):
        parts = [p.strip() for p in text.split(",")]
        if len(parts) != 4:
            notice("Four values, separated by commas: frequency, bandwidth, SF, CR")
            return
        temp, err = mcbadge_rptcfg.tempradio_command(*(parts + ["10"]))
        save, _ = mcbadge_rptcfg.radio_command(*parts)
        if err:
            notice(err)
            return
        mine = MeshCoreManager.get_instance().radio_info().get("description") or "its own settings"
        warn = ("This badge stays on %s. To reach the repeater on the new settings, put the "
                "badge on them too." % mine)
        menu("Radio %s" % ",".join(parts), [
            ("Try 10 min", lambda: self._confirm_send(
                temp, ["get radio"], "The repeater switches at once and goes back to its saved "
                "settings after 10 minutes or a reboot. " + warn)),
            ("Save", lambda: self._confirm_send(
                save, ["get radio"], "Saved now, used after the next reboot. Until you reboot "
                "it nothing changes. " + warn)),
        ])

    # --- admin password -------------------------------------------------------
    def _edit_password(self):
        self._input("New admin password", "", "1 to 15 characters, no spaces",
                    lambda first: self._input("The same password again", "", "",
                                              lambda again: self._password(first, again)))

    def _password(self, first, again):
        cmd, err = mcbadge_rptcfg.check_password(first, again)
        if err:
            notice(err)
            return
        self._confirm_send(cmd, None, "From now on the repeater wants this password for "
                           "admin logins. This badge stays logged in and remembers it.")

    # --- regions, permissions, actions --------------------------------------
    def _regions(self):
        ask = lambda op, title, note="": (lambda: self._input(title, "", note, lambda v: self._region(op, v)))
        menu("Regions", [
            ("Show", lambda: self._send("region")),
            ("Home", lambda: self._send("region home")),
            ("Default", lambda: self._send("region default")),
            ("Add", ask("put", "Add region", "name, or name and parent region")),
            ("Remove", ask("remove", "Remove region")),
            ("Allow flood", ask("allowf", "Allow flood in region")),
            ("Deny flood", ask("denyf", "Deny flood in region")),
            ("Set home", ask("home", "Home region")),
            ("Set default", ask("default", "Default scope region")),
            ("Save", lambda: self._send("region save")),
        ])

    def _region(self, op, text):
        parts = text.split()
        if not parts or len(parts) > (2 if op == "put" else 1):
            notice("A region name%s" % (" and optionally its parent" if op == "put" else ""))
            return
        cmd, err = mcbadge_rptcfg.region_command(op, parts[0], parts[1] if len(parts) > 1 else None)
        if err:
            notice(err)
            return
        self._confirm_send(cmd, None, "Region changes are kept until a reboot; Save makes them "
                           "permanent.")

    def _permissions(self):
        m = MeshCoreManager.get_instance()
        contacts = [c for c in m.get_contacts() if len(c.get("pubkey") or "") == 64][:9]
        if not contacts:
            notice("Permissions are given per contact: add the node as a contact first.")
            return
        menu("Whose permissions?", [((c.get("name") or c["pubkey"][:8])[:14],
                                     lambda c=c: self._role(c)) for c in contacts])

    def _role(self, contact):
        own, _ = MeshCoreManager.get_instance().get_identity()
        own_hex = bytes(own).hex() if own else None

        def pick(perms):
            cmd, err = mcbadge_rptcfg.setperm_command(contact["pubkey"], perms, own_hex)
            if err:
                notice(err)
                return
            self._confirm_send(cmd, None, "%s gets: %s." % (
                contact.get("name") or contact["pubkey"][:8],
                dict((v, k) for k, v in mcbadge_rptcfg.ROLES)[perms]))
        menu("Role", [(lbl, lambda p=p: pick(p)) for lbl, p in mcbadge_rptcfg.ROLES])

    def _actions(self):
        items = []
        for _key, title, cmd, _risk, ask in mcbadge_rptcfg.ACTIONS:
            if ask:
                items.append((title, lambda c=cmd, a=ask: confirm(a, lambda: self._send(c), yes="Send")))
            else:
                items.append((title, lambda c=cmd: self._send(c)))
        menu("Actions", items)


# --------------------------------------------------------------------------- #
# Quick messages
# --------------------------------------------------------------------------- #
class QuickPickActivity(Activity):
    """The quick messages, one button each: pick one and it is put in your message, ready to
    send with A (F-UX-2)."""

    def __init__(self):
        super().__init__()
        self.list = None

    def onCreate(self):
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        bar = hrow(col)
        t = label(bar, "Quick message", lv.font_montserrat_16, None, 0, False)
        t.set_flex_grow(1)
        button(bar, "Edit list", self._edit, width=80)
        hint(col, "Pick one: it goes into your message, then A sends it.")
        self.list = rows_container(col)
        self.setContentView(col)

    def onResume(self, screen):
        super().onResume(screen)
        self._fill()

    def _fill(self):
        self.list.clean()
        m = MeshCoreManager.get_instance()
        items = m.get_quick_messages()
        pos = m.position()
        if pos is not None:
            text = mcbadge_geo.share_text(pos[0], pos[1])
            button(self.list, lv.SYMBOL.GPS + " My position", lambda t=text: self._pick(t))
        if not items:
            hint(self.list, "The list is empty. Edit list adds messages.")
        for text in items:
            button(self.list, text, lambda t=text: self._pick(t))

    def _pick(self, text):
        self.setResult(True, {"text": text})
        self.finish()

    def _edit(self):
        self.startActivity(Intent(activity_class=ListEditorActivity, extras=quick_list_extras()))


class ListEditorActivity(Activity):
    """Edit a list of short texts: the quick messages, the blocked senders.

    A row per item (change it, or throw it away), plus Add. Intent extras:
      title, hint     text at the top
      get()           the list as it is now
      save([str])     stores a new list; returns (ok, err)
      max             how many items may be in it
    """

    def __init__(self):
        super().__init__()
        self.list = None
        self.add_btn = None
        self._get = lambda: []
        self._save = None
        self._max = 12
        self._cb = None            # what to do with the text InputActivity returns

    def onCreate(self):
        intent = self.getIntent()
        extras = (intent.extras if intent is not None else {}) or {}
        self._get = extras.get("get") or self._get
        self._save = extras.get("save")
        self._max = extras.get("max") or 12
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        label(col, extras.get("title") or "List", lv.font_montserrat_16)
        if extras.get("hint"):
            hint(col, extras["hint"])
        self.list = rows_container(col)
        self.add_btn = button(col, lv.SYMBOL.PLUS + " Add", self._add)
        self._fill()
        self.setContentView(col)

    def _items(self):
        try:
            return list(self._get())
        except Exception as e:
            print("MeshCore: list read error:", repr(e))
            return []

    def _fill(self):
        self.list.clean()
        items = self._items()
        for text in items:
            list_row(self.list, text, lambda t=text: self._change(t),
                     buttons=[(lv.SYMBOL.TRASH, RED, lambda t=text: self._remove(t))])
        if len(items) >= self._max:
            self.add_btn.add_flag(lv.obj.FLAG.HIDDEN)
        else:
            self.add_btn.remove_flag(lv.obj.FLAG.HIDDEN)

    def _ask(self, title, value, cb):
        self._cb = cb
        setting = {"key": "item", "title": title, "ui": "textarea", "value": value}
        self.startActivityForResult(
            Intent(activity_class=InputActivity, extras={"setting": setting, "value": value}),
            self._on_result)

    def _on_result(self, result):
        cb = self._cb
        self._cb = None
        if cb is None or not result or not result.get("result_code"):
            return
        text = (result.get("data", {}).get("value") or "").strip()
        if text:
            lv.async_call(lambda _: self._save_list(cb(text)), None)

    def _save_list(self, items):
        if self._save is None:
            return
        ok, err = self._save(items)
        if not ok:
            notice(err or "Could not save that")
        self._fill()

    def _change(self, old):
        self._ask("Edit", old, lambda new, old=old: [new if t == old else t for t in self._items()])

    def _add(self):
        self._ask("Add", "", lambda new: self._items() + [new])

    def _remove(self, old):
        self._save_list([t for t in self._items() if t != old])


def quick_list_extras():
    m = MeshCoreManager.get_instance()
    return {"title": "Quick messages", "max": mcbadge_settings.MAX_QUICK_MESSAGES,
            "hint": "Up to %d. In a chat, Quick puts one in your message with a single press."
                    % mcbadge_settings.MAX_QUICK_MESSAGES,
            "get": m.get_quick_messages, "save": m.set_quick_messages}


def blocked_list_extras():
    m = MeshCoreManager.get_instance()
    return {"title": "Blocked senders", "max": mcbadge_settings.MAX_BLOCKED,
            "hint": "Channel messages from these names are dropped.",
            "get": lambda: m.get_setting("blocked_senders") or [],
            "save": lambda items: m.set_setting("blocked_senders", items)}


class ContactActivity(Activity):
    """What is known about a contact, and what can be done with it (F-CT-5).

    Intent extras: pubkey. The signal and the position come from its last advert and are not
    saved; a route is saved until it stops working or is reset here."""

    def __init__(self):
        super().__init__()
        self.pubkey = None
        self.list = None
        self._trace_tag = None
        self._ping_box = None
        self._sub = None

    def onCreate(self):
        intent = self.getIntent()
        self.pubkey = ((intent.extras if intent is not None else {}) or {}).get("pubkey")
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        self.list = rows_container(col)
        self._fill()
        self.setContentView(col)

    def onResume(self, screen):
        super().onResume(screen)
        self._fill()              # a favorite was toggled, a route reset, the node heard again
        self._sub = lambda ev, data: self._on_event(ev, data)
        MeshCoreManager.get_instance().add_subscriber(self._sub)

    def onPause(self, screen):
        super().onPause(screen)
        if self._sub is not None:
            MeshCoreManager.get_instance().remove_subscriber(self._sub)
            self._sub = None

    def _on_event(self, event, data):
        if event == "trace" and data is not None and data == self._trace_tag:
            r = MeshCoreManager.get_instance().trace_result(data) or {}
            text = "\n".join(["Back after %.1f s" % ((r.get("ms") or 0) / 1000.0)] + (r.get("lines") or []))
            self.update_ui_threadsafe_if_foreground(lambda: self._show_ping(text))
        elif event == "contacts" and data == self.pubkey:
            self.update_ui_threadsafe_if_foreground(self._fill)

    @staticmethod
    def _row(parent, title, value):
        list_row(parent, title, None, sub=value or "-")

    def _fill(self):
        m = MeshCoreManager.get_instance()
        c = m.get_contact(self.pubkey) or {}
        n = m.get_node(self.pubkey) or {}
        self.list.clean()
        if not c:
            hint(self.list, "This is not a contact (any more).")
            return
        fav = bool(c.get("fav"))
        path = c.get("path")
        if path:
            hops = ((c.get("path_raw") or 0) & 63) or len(path)
            route = "%d hop%s, used for DMs" % (hops, "" if hops == 1 else "s")
        else:
            route = "none learned: DMs are flooded"
        rssi = c.get("rssi") if c.get("rssi") is not None else n.get("rssi")
        snr = c.get("snr") if c.get("snr") is not None else n.get("snr")
        heard = m.since_heard(c if c.get("heard_ms") is not None else n)
        lat, lon = n.get("lat"), n.get("lon")
        pos = "%s, %s" % (c.get("lat"), c.get("lon")) if c.get("lat") is not None else (
            "%s, %s" % (lat, lon) if lat is not None else "")
        self._row(self.list, "Name", c.get("name"))
        self._row(self.list, "Type", c.get("type_name") or "chat")
        self._row(self.list, "Node id", c.get("id"))
        self._row(self.list, "Public key", self.pubkey)
        self._row(self.list, "Route", route)
        self._row(self.list, "Signal", "%s dBm%s" % (rssi, ", SNR %.1f" % snr if snr is not None else "")
                  if rssi is not None else "")
        self._row(self.list, "Last heard", ago(heard) or "this session" if heard is not None else "not yet")
        dist = m.distance_text(c)
        self._row(self.list, "Position", (pos + ("  (%s)" % dist if dist else "")) if pos
                  else "not advertised")
        bar = hrow(self.list)
        button(bar, "Chat", lambda: self._open_chat(), grow=1)
        button(bar, "Unfavorite" if fav else "Favorite", lambda: self._fav(m, not fav), grow=1)
        bar2 = hrow(self.list)
        button(bar2, "Reset route", lambda: (m.reset_path(self.pubkey), notice("Route forgotten")),
                grow=1)
        button(bar2, "Remove", lambda: self._ask_remove(m, c.get("name")), grow=1, color=RED)
        bar3 = hrow(self.list)
        button(bar3, "Set route", self._ask_route, grow=1)
        button(bar3, "Ping route", lambda: self._ping(m), grow=1)
        if path:
            hint(self.list, "Route: %s (nearest repeater first)" % m.contact_route_text(self.pubkey))

    def _ask_route(self):
        m = MeshCoreManager.get_instance()
        setting = {"key": "route", "title": "Route to this contact", "ui": "textarea",
                   "placeholder": "72b5,8454 (empty = flood)",
                   "note": "The repeaters to go through, nearest first, as hashes of 1, 2 or 3 "
                           "bytes in hex (all the same length). Empty forgets the route."}
        self.startActivityForResult(
            Intent(activity_class=InputActivity,
                   extras={"setting": setting, "value": m.contact_route_text(self.pubkey)}),
            self._on_route)

    def _on_route(self, result):
        if not result or not result.get("result_code"):
            return
        text = (result.get("data", {}).get("value") or "").strip()
        ok, err = MeshCoreManager.get_instance().set_contact_path(self.pubkey, text)
        notice("Route set." if ok and text else ("Route forgotten." if ok else err))

    def _ping(self, m):
        ok, err, tag = m.trace_contact(self.pubkey)
        if not ok:
            notice(err or "Could not ping")
            return
        self._trace_tag = tag
        self._ping_box = notice("Ping sent along the route. The answer shows here when it comes "
                                "back; no answer means a hop did not pass it on.", "Ping")

    def _show_ping(self, text):
        """The answer replaces the "sent" box, which is often still open: a trace over one
        repeater is back within two seconds."""
        box, self._ping_box = self._ping_box, None
        try:
            if box is not None and box.is_valid():
                box.close()
        except Exception:
            pass
        notice(text, "Ping")

    def _open_chat(self):
        self.startActivity(Intent(activity_class=DMChatActivity, extras={"pubkey": self.pubkey}))

    def _fav(self, m, on):
        m.set_favorite(self.pubkey, on)

    def _ask_remove(self, m, name):
        confirm("Remove contact %s?\n(this also deletes the chat history)" % (name or ""),
                lambda: (m.remove_contact(self.pubkey), self.finish()), yes="Delete")


class ServerActivity(Activity):
    """A repeater or a room server we are not chatting with but asking things of (F-RP-1..3).

    Intent extras: pubkey. Log in with the server's password; then ask its status and its
    owner information. As administrator, Read sends read-only commands and Settings opens
    RepeaterSettingsActivity, which changes the server's settings through mcbadge_rptcfg.
    The password is kept sealed on the badge, and used to log in again next time."""

    def __init__(self):
        super().__init__()
        self.pubkey = None
        self.manager = None
        self.state = None
        self.result = None
        self.title = None
        self.status_btn = None
        self.owner_btn = None
        self.telem_btn = None
        self.nbr_btn = None
        self.cli_btn = None
        self.cfg_btn = None
        self.login_btn = None
        self._busy = False
        self._sub = None
        self._auto = False

    def onCreate(self):
        intent = self.getIntent()
        self.pubkey = ((intent.extras if intent is not None else {}) or {}).get("pubkey")
        m = MeshCoreManager.get_instance()
        node = m.get_node(self.pubkey) or m.get_contact(self.pubkey) or {}
        e = m.server(self.pubkey) or {}
        col = lv.obj()
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_style_pad_all(6, 0)
        col.set_style_pad_gap(6, 0)
        self.title = label(col, e.get("name") or node.get("name") or "Server", lv.font_montserrat_16)
        hint(col, "%s, node %s" % (node.get("type_name") or e.get("type_name") or "server",
                                   (self.pubkey or "?")[:2]))
        self.state = label(col, "", lv.font_montserrat_14)
        bar = hrow(col)
        self.login_btn = button(bar, "Log in", self._ask_password, grow=1)
        self.status_btn = button(bar, "Status", lambda: self._ask(mcbadge_req.REQ_GET_STATUS), grow=1)
        self.owner_btn = button(bar, "Owner", lambda: self._ask(mcbadge_req.REQ_GET_OWNER), grow=1)
        bar = hrow(col)
        self.telem_btn = button(bar, "Telemetry", lambda: self._ask(
            mcbadge_req.REQ_GET_TELEMETRY, mcbadge_req.telemetry_request_data()), grow=1)
        self.nbr_btn = button(bar, "Neighbours", self._ask_neighbours, grow=1)
        button(bar, "Trace", self._trace, grow=1)
        bar = hrow(col)
        self.cli_btn = button(bar, "Read", self._ask_cli, grow=1)
        self.cfg_btn = button(bar, "Settings", self._settings, grow=1)
        self.result = label(col, "")
        hint(col, "Read and Settings need the admin password. Settings changes the repeater "
                  "over the air, one checked setting at a time; there are no free commands. "
                  "An answer takes some seconds.")
        self.setContentView(col)

    def onResume(self, screen):
        super().onResume(screen)
        self.manager = MeshCoreManager.get_instance()
        if self.manager.is_service_enabled() and not self.manager.is_running():
            self.manager.start()
        self._refresh()
        self._sub = lambda ev, data: self._on_event(ev, data)
        self.manager.add_subscriber(self._sub)
        # log in by itself the first time this screen opens, when a password was kept
        if not self._auto:
            self._auto = True
            e = self.manager.server(self.pubkey)
            if not e or (e.get("secret") is None and not e.get("await")):
                pw = self.manager.server_password(self.pubkey)
                if pw:
                    self._login(pw, keep=False)

    def onPause(self, screen):
        super().onPause(screen)
        if self.manager is not None and self._sub is not None:
            self.manager.remove_subscriber(self._sub)
            self._sub = None

    def _refresh(self):
        m = MeshCoreManager.get_instance()
        e = m.server(self.pubkey) or {}
        if e.get("await"):
            state = "Logging in, waiting for the server..."
        elif e.get("secret") is None:
            state = "Not logged in."
        else:
            state = "Logged in as %s." % (e.get("role") or "guest")
        lines = []
        if e.get("last") == "stats" and e.get("stats"):
            lines = mcbadge_req.format_stats(e["stats"])
        elif e.get("last") == "owner" and e.get("owner"):
            o = e["owner"]
            lines = ["Firmware %s" % o.get("firmware"), "Name %s" % o.get("name"),
                     "Owner: %s" % (o.get("owner") or "not set")]
        elif e.get("last") == "telemetry" and e.get("telemetry"):
            lines = mcbadge_req.format_telemetry(e["telemetry"])
        elif e.get("last") == "neighbours" and e.get("neighbours"):
            lines = mcbadge_req.format_neighbours(e["neighbours"], m.name_by_prefix)
        elif e.get("last") == "cli" and e.get("cli"):
            lines = ["> %s" % e["cli"]["command"], e["cli"]["reply"]]
        elif e.get("last") == "raw" and e.get("raw"):
            lines = ["Answer (%d bytes): %s" % (len(e["raw"]["data"]), e["raw"]["data"].hex()[:48])]
        logged_in = e.get("secret") is not None
        cli_ok = bool(e.get("admin")) and logged_in
        title = e.get("name") or (m.get_node(self.pubkey) or {}).get("name") or "Server"
        text = "\n".join(lines)

        def apply():
            # all widget work here, on the UI thread: _refresh also runs on the worker
            for b in (self.status_btn, self.owner_btn, self.telem_btn, self.nbr_btn):
                if logged_in:
                    b.remove_state(lv.STATE.DISABLED)
                else:
                    b.add_state(lv.STATE.DISABLED)
            for b in (self.cli_btn, self.cfg_btn):
                if cli_ok:
                    b.remove_state(lv.STATE.DISABLED)
                else:
                    b.add_state(lv.STATE.DISABLED)
            self.title.set_text(title)
            self.state.set_text(state)
            self.result.set_text(text)
        self.update_ui_threadsafe_if_foreground(apply)

    def _on_event(self, event, data):
        if event == "server" and data and data[0] == self.pubkey:
            self._refresh()          # _refresh marshals to the UI thread itself
        elif event == "trace" and data is not None and data == getattr(self, "_trace_tag", None):
            r = MeshCoreManager.get_instance().trace_result(data) or {}
            text = "\n".join(["Trace back after %.1f s" % ((r.get("ms") or 0) / 1000.0)]
                             + (r.get("lines") or []))
            self.update_ui_threadsafe_if_foreground(lambda: self.result.set_text(text))

    def _ask_password(self):
        pw = MeshCoreManager.get_instance().server_password(self.pubkey) or ""
        setting = {"key": "password", "title": "Password of this server", "ui": "textarea",
                   "placeholder": "empty: only if the server lists this badge"}
        self.startActivityForResult(
            Intent(activity_class=InputActivity, extras={"setting": setting, "value": pw}),
            self._on_password)

    def _on_password(self, result):
        if not result or not result.get("result_code"):
            return
        pw = (result.get("data", {}).get("value") or "").strip()
        # empty is a login too: a server that has us on its access list lets us in
        lv.async_call(lambda _: self._login(pw, keep=bool(pw)), None)

    def _login(self, pw, keep=True):
        """Off the UI thread: deriving the shared key takes about 0.6 s."""
        self._busy = True
        try:
            import _thread
            from mpos import TaskManager
            _thread.stack_size(TaskManager.good_stack_size())
            _thread.start_new_thread(self._login_thread, (pw, keep))
        except Exception:
            self._login_thread(pw, keep)

    def _login_thread(self, pw, keep):
        m = MeshCoreManager.get_instance()
        try:
            ok, err = m.server_login(self.pubkey, pw)
            if ok and keep:
                m.remember_server_password(self.pubkey, pw)
            if not ok:
                self.update_ui_threadsafe_if_foreground(lambda: notice(err or "Could not log in"))
        finally:
            self._busy = False

    def _settings(self):
        self.startActivity(Intent(activity_class=RepeaterSettingsActivity,
                                  extras={"pubkey": self.pubkey}))

    def _ask_cli(self):
        menu("Read", [(lbl, lambda c=cmd: self._cli(c))
                                     for lbl, cmd in mcbadge_req.CLI_READ_COMMANDS])

    def _cli(self, command):
        ok, err = MeshCoreManager.get_instance().server_cli(self.pubkey, command)
        if not ok:
            notice(err or "Could not send")
            return
        self.result.set_text("> %s\nwaiting for the answer..." % command)

    def _trace(self):
        ok, err, tag = MeshCoreManager.get_instance().trace_server(self.pubkey)
        if not ok:
            notice(err or "Could not trace")
            return
        self._trace_tag = tag
        self.update_ui_threadsafe_if_foreground(lambda: self.result.set_text("Trace sent..."))

    def _ask_neighbours(self):
        import os
        self._ask(mcbadge_req.REQ_GET_NEIGHBOURS,
                  mcbadge_req.neighbours_request_data(nonce=os.urandom(4)))

    def _ask(self, req_type, data=b""):
        ok, err = MeshCoreManager.get_instance().server_request(self.pubkey, req_type, data)
        if not ok:
            notice(err or "Could not ask")


class PositionActivity(Activity):
    "Where this badge is, and what goes to or comes from the SD card (F-ID-3, F-ID-5, F-DT-2)."

    def __init__(self):
        super().__init__()
        self.lat_ta = None
        self.lon_ta = None
        self.keyboard = None

    def onCreate(self):
        m = MeshCoreManager.get_instance()
        screen = lv.obj()
        screen.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        screen.set_style_pad_all(8, 0)
        screen.set_style_pad_gap(6, 0)
        label(screen, "Position", lv.font_montserrat_16)
        hint(screen, "In decimal degrees. It goes into your advert, so other nodes can show how "
                     "far away you are. Leave empty to advertise no position.")
        self.lat_ta = self._field(screen, "Latitude", m.get_setting("lat") or "", "51.0234")
        self.lon_ta = self._field(screen, "Longitude", m.get_setting("lon") or "", "3.5178")
        button(screen, lv.SYMBOL.OK + " Save position", self._save)
        self.keyboard = MposKeyboard(screen)
        self.keyboard.set_textarea(self.lat_ta)
        self.keyboard.add_flag(lv.obj.FLAG.HIDDEN)
        label(screen, "SD card", lv.font_montserrat_16)
        hint(screen, "Settings means contacts, channels and settings, never your keys.")
        button(screen, "Save settings to SD", lambda: self._sd("export"))
        button(screen, "Load settings from SD", lambda: self._sd("import"))
        button(screen, "Take identity from SD backup", lambda: self._sd("identity"))
        self.setContentView(screen)

    def _field(self, parent, lbl, value, placeholder):
        label(parent, lbl, lv.font_montserrat_14)
        ta = lv.textarea(parent)
        ta.set_one_line(True)
        ta.set_width(lv.pct(100))
        ta.set_placeholder_text(placeholder)
        ta.set_text(value)
        ta.add_event_cb(lambda e, t=ta: self.keyboard.set_textarea(t), lv.EVENT.FOCUSED, None)
        ta.add_event_cb(lambda e, t=ta: self.keyboard.set_textarea(t), lv.EVENT.CLICKED, None)
        return ta

    def _save(self):
        m = MeshCoreManager.get_instance()
        lat, lon = self.lat_ta.get_text(), self.lon_ta.get_text()
        # both checked before either is saved: a new latitude next to the old longitude
        # would go out in the next advert as a wrong position
        err = m.check_setting("lat", lat) or m.check_setting("lon", lon)
        if not err:
            ok1, e1 = m.set_setting("lat", lat)
            ok2, e2 = m.set_setting("lon", lon)
            err = None if ok1 and ok2 else (e1 or e2 or "Could not save")
        notice(err or "Position saved. Advertise now shares it.")

    def _sd(self, what):
        m = MeshCoreManager.get_instance()
        if what == "identity":
            confirm("Take the identity from the SD backup?\n\nThis badge then has another key. "
                    "Everything that knows it by its current name will see a stranger.",
                    lambda: notice(self._do(m, what)[1]), yes="Do it")
            return
        ok, info = self._do(m, what)
        notice(info)

    @staticmethod
    def _do(m, what):
        if what == "export":
            ok, info = m.export_config_to_sd()
            return (ok, "Saved to %s" % info if ok else "Failed: %s" % info)
        if what == "import":
            return m.import_config_from_sd()
        ok, info = m.import_identity_from_sd()
        return (ok, "Identity taken over: %s" % info if ok else "Failed: %s" % info)


# --------------------------------------------------------------------------- #
# Add a channel, share as QR
# --------------------------------------------------------------------------- #
class AddChannelActivity(Activity):
    """Add a channel: a name, and a key you only fill in for a private one.

    The two are not independent -- they are what decides which KIND of channel you get:

      name only          -> a public "#name" channel. Nothing to exchange: the key is
                            derived from the name (sha256("#name")), so everyone who types
                            the same name lands on the same channel. This is #fri3dcamp.
      name + a key       -> a private channel. The key is a shared 128-bit secret that has
                            to be passed around out of band; the name is just a label and
                            says nothing about the key. "Generate key" makes a fresh one:
                            share the channel afterwards from its QR button.
      a link             -> a meshcore://channel/add link (from a QR code or another badge)
                            pasted in either field joins the channel it names.

    Returns {"name": ..., "key": ...} -- an empty key means "public #channel".
    """

    def __init__(self):
        super().__init__()
        self.name_ta = None
        self.key_ta = None
        self.keyboard = None

    def onCreate(self):
        screen = lv.obj()
        screen.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        screen.set_style_pad_all(8, 0)
        screen.set_style_pad_gap(4, 0)

        label(screen, "New channel", lv.font_montserrat_16)

        self.name_ta = self._field(screen, "Name", "fri3dcamp")
        self.key_ta = self._field(screen, "Key (private channels only)",
                                  "leave empty for a public #channel")

        bar = hrow(screen)
        gen = button(bar, "Generate key", self._generate, grow=1)
        add = button(bar, lv.SYMBOL.OK + " Add", self._add, grow=1)
        cancel = button(bar, "Cancel", self._cancel, grow=1)

        hint(screen, "No key = a public #channel: anyone who knows the name can join. "
                     "A key (or a meshcore:// link) makes it private.")

        self.keyboard = MposKeyboard(screen)
        self.keyboard.set_textarea(self.name_ta)

        self.setContentView(screen)

    def _field(self, parent, lbl, placeholder):
        label(parent, lbl, lv.font_montserrat_14)
        ta = lv.textarea(parent)
        ta.set_one_line(True)
        ta.set_width(lv.pct(100))
        ta.set_placeholder_text(placeholder)
        # one keyboard, retargeted at whichever field you are in
        ta.add_event_cb(lambda e, t=ta: self._focus(t), lv.EVENT.FOCUSED, None)
        ta.add_event_cb(lambda e, t=ta: self._focus(t), lv.EVENT.CLICKED, None)
        return ta

    def _focus(self, ta):
        try:
            self.keyboard.set_textarea(ta)
        except Exception as e:
            print("AddChannel: keyboard retarget failed:", repr(e))

    def _generate(self):
        key = MeshCoreManager.get_instance().create_key()
        if key:
            self.key_ta.set_text(key)
        else:
            notice("Could not generate a key")

    def _add(self):
        name = (self.name_ta.get_text() or "").strip()
        key = (self.key_ta.get_text() or "").strip()
        if not name and not key:
            self._cancel()
            return
        ok, err = MeshCoreManager.get_instance().can_add_channel(name, key)
        if not ok:
            notice(err)                 # the form stays open, with what was typed
            return
        self.setResult(True, {"name": name, "key": key})
        self.finish()

    def _cancel(self):
        self.setResult(False, {})
        self.finish()


class ShareQRActivity(Activity):
    """Render a meshcore:// URI as a QR for the MeshCore mobile app to scan.

    Intent extras: title, uri, note (all strings). Used for both contact cards
    (meshcore://contact/add?...) and channel links (meshcore://channel/add?...)."""

    def onCreate(self):
        intent = self.getIntent()
        extras = intent.extras if intent is not None else {}
        uri = (extras or {}).get("uri")
        if not uri:
            self._error("Nothing to share.")
            return
        title = (extras or {}).get("title", "Scan me")
        note = (extras or {}).get("note", "Scan in the MeshCore mobile app.")

        screen = lv.obj()
        screen.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        screen.set_flex_align(lv.FLEX_ALIGN.CENTER, lv.FLEX_ALIGN.CENTER, lv.FLEX_ALIGN.CENTER)
        screen.set_style_pad_all(DisplayMetrics.pct_of_width(3), lv.PART.MAIN)
        screen.set_style_pad_gap(8, 0)
        screen.set_scrollbar_mode(lv.SCROLLBAR_MODE.ACTIVE)
        screen.add_event_cb(lambda e: self.finish(), lv.EVENT.CLICKED, None)

        label(screen, title, lv.font_montserrat_16)

        qr_size = round(DisplayMetrics.min_dimension() * 0.6)
        qr = lv.qrcode(screen)
        qr.set_size(qr_size)
        # white quiet-zone border so the code stays scannable on any background
        qr.set_style_border_color(lv.color_white(), 0)
        qr.set_style_border_width(6, 0)
        qr.update(uri, len(uri))

        lbl = label(screen, note, lv.font_montserrat_14)
        lbl.set_style_text_align(lv.TEXT_ALIGN.CENTER, lv.PART.MAIN)

        self.setContentView(screen)

    def _error(self, text):
        screen = lv.obj()
        screen.add_event_cb(lambda e: self.finish(), lv.EVENT.CLICKED, None)
        lbl = lv.label(screen)
        lbl.set_text(text)
        lbl.center()
        self.setContentView(screen)


# --- wiring between the screens and the manager ----------------------------- #
# The manager posts notifications while the app is closed, and those should open the
# conversation they are about. It cannot import this module lazily (see mcbadge_chat.py), so
# it calls this factory instead.
def notification_intent(kind, key):
    """The Intent to open a conversation from a notification: kind is "dm" or "channel"."""
    if kind == "dm":
        return Intent(activity_class=DMChatActivity, extras={"pubkey": key})
    return Intent(activity_class=ChannelChatActivity, extras={"channel": key})


mcbadge_manager.INTENT_FACTORY = notification_intent
mcbadge_chat.QUICK_PICK_ACTIVITY = QuickPickActivity
