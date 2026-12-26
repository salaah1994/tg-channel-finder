# -*- coding: utf-8 -*-
"""
باحث قنوات تلكرام — تطبيق أندرويد (Kivy + Telethon)
---------------------------------------------------
يسجّل دخولك بحسابك، ويبحث عن القنوات بأكبر عدد ممكن من النتائج
باستخدام واجهة تلكرام الرسمية فقط (fan-out + بحث عام)، بلا أي فهارس خارجية.
"""

import os
import json
import threading
import asyncio

from kivy.app import App
from kivy.lang import Builder
from kivy.clock import Clock
from kivy.factory import Factory
from kivy.properties import StringProperty
from kivy.uix.button import Button
from kivy.uix.widget import Widget
from kivy.core.window import Window
from kivy.graphics import Color, Rectangle

# --- Telethon (واجهة تلكرام) ---
try:
    from telethon import TelegramClient, functions, types, errors
    from telethon.sessions import StringSession
    TELETHON_OK = True
except Exception:
    TELETHON_OK = False


def open_url(url):
    """يفتح رابط القناة: عبر نظام أندرويد إن أمكن، وإلا المتصفح."""
    try:
        from jnius import autoclass
        Intent = autoclass('android.content.Intent')
        Uri = autoclass('android.net.Uri')
        PythonActivity = autoclass('org.kivy.android.PythonActivity')
        intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        intent.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        PythonActivity.mActivity.startActivity(intent)
        return
    except Exception:
        pass
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception:
        pass


# =====================  محرّك البحث  =====================
ARABIC_LETTERS = "ابتثجحخدذرزسشصضطظعغفقكلمنهوي"
LATIN_LETTERS = "abcdefghijklmnopqrstuvwxyz"
DIGITS = "0123456789"


def build_queries(keyword, depth):
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    queries = [keyword]
    if depth == "quick":
        suffixes, prefixes = LATIN_LETTERS, ""
    elif depth == "deep":
        suffixes, prefixes = LATIN_LETTERS + ARABIC_LETTERS + DIGITS, LATIN_LETTERS + ARABIC_LETTERS
    else:
        suffixes, prefixes = LATIN_LETTERS + ARABIC_LETTERS, ""
    for ch in suffixes:
        queries.append(keyword + ch)
    for ch in prefixes:
        queries.append(ch + keyword)
    seen, out = set(), []
    for q in queries:
        if q not in seen:
            seen.add(q)
            out.append(q)
    return out


class SearchEngine:
    def __init__(self, client):
        self.client = client

    def _add_chat(self, chat, bucket):
        if not isinstance(chat, types.Channel):
            return
        uname = getattr(chat, "username", None)
        if not uname:
            more = getattr(chat, "usernames", None)
            if more:
                try:
                    uname = more[0].username
                except Exception:
                    uname = None
        if not uname:
            return
        cid = chat.id
        if cid in bucket:
            return
        bucket[cid] = {
            "title": chat.title or uname,
            "username": uname,
            "is_group": bool(getattr(chat, "megagroup", False)),
            "link": "https://t.me/%s" % uname,
        }

    async def _contacts_search(self, q, bucket):
        res = await self.client(functions.contacts.SearchRequest(q=q, limit=100))
        for chat in getattr(res, "chats", []):
            self._add_chat(chat, bucket)

    async def _global_search(self, keyword, bucket, pages=3):
        offset_rate = 0
        offset_peer = types.InputPeerEmpty()
        offset_id = 0
        for _ in range(pages):
            try:
                res = await self.client(functions.messages.SearchGlobalRequest(
                    q=keyword, filter=types.InputMessagesFilterEmpty(),
                    min_date=None, max_date=None, offset_rate=offset_rate,
                    offset_peer=offset_peer, offset_id=offset_id, limit=100))
            except errors.FloodWaitError:
                raise
            except TypeError:
                try:
                    res = await self.client(functions.messages.SearchGlobalRequest(
                        q=keyword, filter=types.InputMessagesFilterEmpty(),
                        offset_rate=offset_rate, offset_peer=offset_peer,
                        offset_id=offset_id, limit=100))
                except Exception:
                    return
            except Exception:
                return
            for chat in getattr(res, "chats", []):
                self._add_chat(chat, bucket)
            msgs = getattr(res, "messages", [])
            if not msgs:
                break
            offset_rate = getattr(res, "next_rate", offset_rate) or offset_rate
            last = msgs[-1]
            offset_id = getattr(last, "id", 0)
            try:
                offset_peer = await self.client.get_input_entity(last.peer_id)
            except Exception:
                break
            await asyncio.sleep(1.0)

    async def search(self, keyword, depth, progress, sleep=0.7):
        bucket = {}
        queries = build_queries(keyword, depth)
        total = len(queries)
        for i, q in enumerate(queries, 1):
            try:
                await self._contacts_search(q, bucket)
            except errors.FloodWaitError as e:
                progress("Flood wait %ss - stopped to protect account" % e.seconds, i, total, len(bucket))
                break
            except Exception:
                pass
            progress("searching: %s" % q, i, total, len(bucket))
            await asyncio.sleep(sleep)
        try:
            await self._global_search(keyword, bucket)
        except Exception:
            pass
        results = list(bucket.values())
        results.sort(key=lambda r: (r["is_group"], r["title"].lower()))
        return results


# =====================  الخلفية (Telethon على خيط منفصل)  =====================
class Backend:
    def __init__(self, session_file):
        self.session_file = session_file
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self._run, daemon=True).start()
        self.client = None
        self.engine = None
        self.phone = None

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result()

    def _load_string(self):
        try:
            with open(self.session_file, encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return ""

    def _save_string(self):
        try:
            with open(self.session_file, "w", encoding="utf-8") as f:
                f.write(self.client.session.save())
        except Exception:
            pass

    async def _ensure(self, api_id, api_hash):
        if self.client is None:
            self.client = TelegramClient(StringSession(self._load_string()), api_id, api_hash)
            await self.client.connect()

    async def _resume(self, api_id, api_hash):
        await self._ensure(api_id, api_hash)
        if await self.client.is_user_authorized():
            self.engine = SearchEngine(self.client)
            return "authorized"
        return "need_login"

    async def _start(self, api_id, api_hash, phone):
        await self._ensure(api_id, api_hash)
        if await self.client.is_user_authorized():
            self.engine = SearchEngine(self.client)
            return "authorized"
        self.phone = phone
        await self.client.send_code_request(phone)
        return "code_sent"

    async def _code(self, code):
        try:
            await self.client.sign_in(self.phone, code)
        except errors.SessionPasswordNeededError:
            return "password_needed"
        self._save_string()
        self.engine = SearchEngine(self.client)
        return "authorized"

    async def _password(self, pw):
        await self.client.sign_in(password=pw)
        self._save_string()
        self.engine = SearchEngine(self.client)
        return "authorized"

    async def _qr(self, api_id, api_hash, on_url):
        await self._ensure(api_id, api_hash)
        if await self.client.is_user_authorized():
            self.engine = SearchEngine(self.client)
            return "authorized"
        qr = await self.client.qr_login()
        on_url(qr.url)
        waited = 0
        while waited < 240:
            # ننتظر قليلاً لعلّ المسح يُقبَل
            try:
                await qr.wait(8)
                break  # wait() رجع = تم الدخول
            except errors.SessionPasswordNeededError:
                return "password_needed"
            except asyncio.TimeoutError:
                pass
            except Exception:
                pass
            # الأهم: المسح قد يكون فعّل مفتاحنا مباشرة حتى لو لم يصل تحديث
            try:
                if await self.client.is_user_authorized():
                    break
            except Exception:
                pass
            waited += 8
            # نجدّد الرمز كي لا تنتهي صلاحيته
            try:
                await qr.recreate()
                on_url(qr.url)
            except Exception:
                try:
                    if await self.client.is_user_authorized():
                        break
                except Exception:
                    pass
        try:
            authed = await self.client.is_user_authorized()
        except Exception:
            authed = False
        if not authed:
            return "qr_timeout"
        self._save_string()
        self.engine = SearchEngine(self.client)
        return "authorized"

    def resume(self, a, h):
        return self._submit(self._resume(a, h))

    def start(self, a, h, p):
        return self._submit(self._start(a, h, p))

    def code(self, c):
        return self._submit(self._code(c))

    def password(self, p):
        return self._submit(self._password(p))

    def qr_login(self, a, h, on_url):
        return self._submit(self._qr(a, h, on_url))

    def search(self, kw, depth, progress):
        return self._submit(self.engine.search(kw, depth, progress))


# =====================  الواجهة  =====================
class ChannelButton(Button):
    link = StringProperty("")


Factory.register("ChannelButton", cls=ChannelButton)


class QRWidget(Widget):
    """يرسم مصفوفة رمز QR مباشرة على القماش (بلا صور/مكتبات رسم ثقيلة)."""
    _matrix = None

    def set_matrix(self, matrix):
        self._matrix = matrix
        self.bind(pos=self._redraw, size=self._redraw)
        self._redraw()

    def _redraw(self, *args):
        self.canvas.clear()
        m = self._matrix
        if not m:
            return
        n = len(m)
        if n == 0:
            return
        side = min(self.width, self.height)
        if side <= 0:
            return
        cell = side / float(n)
        ox = self.x + (self.width - side) / 2.0
        oy = self.y + (self.height - side) / 2.0
        with self.canvas:
            Color(1, 1, 1, 1)
            Rectangle(pos=(ox, oy), size=(side, side))
            Color(0, 0, 0, 1)
            for r, row in enumerate(m):
                for c, val in enumerate(row):
                    if val:
                        # الصف 0 في الأعلى، ومحور y في Kivy من الأسفل
                        Rectangle(pos=(ox + c * cell, oy + (n - 1 - r) * cell),
                                  size=(cell + 0.6, cell + 0.6))


Factory.register("QRWidget", cls=QRWidget)

KV = """
ScreenManager:
    LoginScreen:
    SearchScreen:

<LoginScreen@Screen>:
    name: 'login'
    ScrollView:
        do_scroll_x: False
        BoxLayout:
            orientation: 'vertical'
            padding: dp(20)
            spacing: dp(14)
            size_hint_y: None
            height: self.minimum_height
            Label:
                text: 'TG Channel Finder'
                bold: True
                font_size: dp(26)
                color: 1, 1, 1, 1
                size_hint_y: None
                height: dp(60)
            Label:
                text: 'Sign in with your own Telegram account'
                font_size: dp(14)
                color: .55, .75, 1, 1
                size_hint_y: None
                height: dp(26)
            Label:
                text: 'Get api_id and api_hash from my.telegram.org'
                font_size: dp(12)
                color: .6, .6, .66, 1
                size_hint_y: None
                height: dp(24)
            TextInput:
                id: api_id
                hint_text: 'api_id  (numbers only)'
                input_filter: 'int'
                multiline: False
                font_size: dp(18)
                padding: [dp(12), dp(14)]
                size_hint_y: None
                height: dp(54)
            TextInput:
                id: api_hash
                hint_text: 'api_hash'
                multiline: False
                font_size: dp(18)
                padding: [dp(12), dp(14)]
                size_hint_y: None
                height: dp(54)
            TextInput:
                id: phone
                hint_text: 'phone  e.g. +9647xxxxxxxx'
                multiline: False
                font_size: dp(18)
                padding: [dp(12), dp(14)]
                size_hint_y: None
                height: dp(54)
            Button:
                text: 'STEP 1   -   Send code'
                font_size: dp(17)
                bold: True
                background_normal: ''
                background_color: .18, .5, .86, 1
                size_hint_y: None
                height: dp(56)
                on_release: app.send_code()
            TextInput:
                id: code
                hint_text: 'Login code (from your Telegram app)'
                multiline: False
                font_size: dp(18)
                padding: [dp(12), dp(14)]
                size_hint_y: None
                height: dp(54)
            TextInput:
                id: password
                hint_text: 'Password (only if you enabled 2-step)'
                password: True
                multiline: False
                font_size: dp(18)
                padding: [dp(12), dp(14)]
                size_hint_y: None
                height: dp(54)
            Button:
                text: 'STEP 2   -   Login'
                font_size: dp(17)
                bold: True
                background_normal: ''
                background_color: .13, .7, .42, 1
                size_hint_y: None
                height: dp(56)
                on_release: app.login()
            Label:
                text: '-   OR   -'
                font_size: dp(14)
                color: .6, .6, .66, 1
                size_hint_y: None
                height: dp(30)
            Label:
                text: 'Easiest: scan QR from your Telegram app (no code needed)'
                font_size: dp(12)
                color: .72, .55, 1, 1
                size_hint_y: None
                height: dp(24)
            Button:
                text: 'Login with QR   (recommended)'
                font_size: dp(16)
                bold: True
                background_normal: ''
                background_color: .55, .3, .8, 1
                size_hint_y: None
                height: dp(56)
                on_release: app.qr_login()
            QRWidget:
                id: qr
                size_hint_y: None
                height: dp(250)
            Label:
                id: status
                text: ''
                font_size: dp(14)
                color: 1, .82, .3, 1
                size_hint_y: None
                text_size: self.width, None
                height: max(dp(40), self.texture_size[1] + dp(12))
                halign: 'center'
                valign: 'top'

<SearchScreen@Screen>:
    name: 'search'
    BoxLayout:
        orientation: 'vertical'
        padding: dp(12)
        spacing: dp(8)
        BoxLayout:
            size_hint_y: None
            height: dp(56)
            spacing: dp(6)
            TextInput:
                id: kw
                hint_text: 'keyword'
                multiline: False
                font_size: dp(18)
                padding: [dp(10), dp(14)]
            Spinner:
                id: depth
                text: 'normal'
                values: ['quick', 'normal', 'deep']
                size_hint_x: None
                width: dp(100)
                font_size: dp(15)
            Button:
                text: 'Search'
                size_hint_x: None
                width: dp(92)
                font_size: dp(16)
                bold: True
                background_normal: ''
                background_color: .18, .5, .86, 1
                on_release: app.do_search()
        Label:
            id: sstatus
            text: 'Ready'
            font_size: dp(13)
            color: 1, 1, 1, 1
            size_hint_y: None
            height: dp(32)
            text_size: self.width, None
            halign: 'left'
            valign: 'middle'
        RecycleView:
            id: rv
            viewclass: 'ChannelButton'
            RecycleBoxLayout:
                default_size: None, dp(54)
                default_size_hint: 1, None
                size_hint_y: None
                height: self.minimum_height
                orientation: 'vertical'
                spacing: dp(4)

<ChannelButton>:
    halign: 'left'
    valign: 'middle'
    text_size: self.width - dp(24), None
    font_size: dp(15)
    padding: [dp(12), dp(6)]
    background_normal: ''
    background_color: .16, .17, .22, 1
    on_release: app.open_link(self.link)
"""


class ChannelFinderApp(App):
    def build(self):
        self.title = "TG Channel Finder"
        Window.clearcolor = (0.07, 0.08, 0.11, 1)
        self.await_password = False
        self.session_file = os.path.join(self.user_data_dir, "session.txt")
        self.config_file = os.path.join(self.user_data_dir, "config.json")
        self.backend = Backend(self.session_file) if TELETHON_OK else None
        self.root = Builder.load_string(KV)
        Clock.schedule_once(self._after_start, 0.3)
        return self.root

    # ---- أدوات ----
    def _ids(self, screen):
        return self.root.get_screen(screen).ids

    def _set_status(self, text):
        Clock.schedule_once(lambda dt: setattr(self._ids('login').status, 'text', text))

    def _set_sstatus(self, text):
        Clock.schedule_once(lambda dt: setattr(self._ids('search').sstatus, 'text', text))

    def _goto_search(self):
        Clock.schedule_once(lambda dt: setattr(self.root, 'current', 'search'))

    def _fmt_err(self, e):
        """رسائل خطأ واضحة بدل النص التقني الخام."""
        name = type(e).__name__
        secs = getattr(e, 'seconds', None)
        table = {
            'FloodWaitError': "Too many attempts. Wait %s seconds, then try once." % (secs if secs is not None else '?'),
            'SendCodeUnavailableError': "All code-send methods were used up. Wait a few minutes, then press Send code ONCE (do not press it repeatedly).",
            'PhoneCodeInvalidError': "Wrong code. Open your Telegram app, copy the exact login code, and re-enter it.",
            'PhoneCodeExpiredError': "The code expired. Press 'Send code' again to get a new one.",
            'PhoneCodeEmptyError': "Enter the login code first.",
            'PhoneNumberInvalidError': "Invalid phone number. Use full format, e.g. +9647xxxxxxxx",
            'PhoneNumberBannedError': "This phone number is banned by Telegram.",
            'ApiIdInvalidError': "Invalid api_id or api_hash. Re-check them on my.telegram.org",
            'PasswordHashInvalidError': "Wrong 2-step password. Try again.",
        }
        return table.get(name, "Error: %s" % e)

    def _load_config(self):
        try:
            with open(self.config_file, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_config(self, d):
        try:
            with open(self.config_file, "w", encoding="utf-8") as f:
                json.dump(d, f)
        except Exception:
            pass

    def _after_start(self, dt):
        if not TELETHON_OK:
            self._set_status("Telethon not available in this build.")
            return
        cfg = self._load_config()
        ids = self._ids('login')
        ids.api_id.text = str(cfg.get("api_id", ""))
        ids.api_hash.text = str(cfg.get("api_hash", ""))
        ids.phone.text = str(cfg.get("phone", ""))
        # محاولة استئناف جلسة محفوظة
        if cfg.get("api_id") and cfg.get("api_hash") and os.path.exists(self.session_file):
            self._set_status("Resuming saved session...")

            def worker():
                try:
                    res = self.backend.resume(int(cfg["api_id"]), cfg["api_hash"])
                    if res == "authorized":
                        self._set_sstatus("Ready (signed in)")
                        self._goto_search()
                    else:
                        self._set_status("Please sign in below.")
                except Exception as e:
                    self._set_status(self._fmt_err(e))
            threading.Thread(target=worker, daemon=True).start()

    # ---- تسجيل الدخول ----
    def send_code(self):
        if not self.backend:
            self._set_status("Telethon missing in this build.")
            return
        ids = self._ids('login')
        try:
            api_id = int(ids.api_id.text.strip())
        except ValueError:
            self._set_status("api_id must be numbers only.")
            return
        api_hash = ids.api_hash.text.strip()
        phone = ids.phone.text.strip()
        if not api_hash or not phone:
            self._set_status("Fill api_hash and phone first.")
            return
        self.await_password = False
        self._save_config({"api_id": api_id, "api_hash": api_hash, "phone": phone})
        self._set_status("Sending code...")

        def worker():
            try:
                res = self.backend.start(api_id, api_hash, phone)
                if res == "authorized":
                    self._set_sstatus("Ready (signed in)")
                    self._goto_search()
                else:
                    self._set_status("Code sent. Open your Telegram app -> 'Telegram' chat, copy the code, type it below, then press Login. Do NOT press Send code again.")
            except Exception as e:
                self._set_status(self._fmt_err(e))
        threading.Thread(target=worker, daemon=True).start()

    def login(self):
        if not self.backend:
            return
        ids = self._ids('login')
        code = ids.code.text.strip()
        pw = ids.password.text.strip()
        if not self.await_password and not code:
            self._set_status("Enter the login code first (press Send code if you don't have it).")
            return
        self._set_status("Signing in...")

        def worker():
            try:
                if self.await_password:
                    res = self.backend.password(pw)
                else:
                    res = self.backend.code(code)
                    if res == "password_needed":
                        self.await_password = True
                        self._set_status("2-step verification detected. Type your password above, then press Login again.")
                        return
                if res == "authorized":
                    self._set_sstatus("Ready (signed in)")
                    self._goto_search()
            except Exception as e:
                self._set_status(self._fmt_err(e))
        threading.Thread(target=worker, daemon=True).start()

    # ---- تسجيل الدخول بـ QR ----
    def qr_login(self):
        if not self.backend:
            self._set_status("Telethon missing in this build.")
            return
        ids = self._ids('login')
        try:
            api_id = int(ids.api_id.text.strip())
        except ValueError:
            self._set_status("api_id must be numbers only.")
            return
        api_hash = ids.api_hash.text.strip()
        if not api_hash:
            self._set_status("Fill api_id and api_hash first (from my.telegram.org).")
            return
        self.await_password = False
        self._save_config({"api_id": api_id, "api_hash": api_hash,
                           "phone": ids.phone.text.strip()})
        self._set_status("Generating QR... Keep VPN ON. In Telegram: Settings -> Devices -> Link Desktop Device -> scan this code.")

        def on_url(url):
            try:
                import qrcode
                q = qrcode.QRCode(border=2)
                q.add_data(url)
                q.make(fit=True)
                m = q.get_matrix()
            except Exception as e:
                self._set_status("QR error: %s" % e)
                return
            Clock.schedule_once(lambda dt: self._ids('login').qr.set_matrix(m))

        def worker():
            try:
                res = self.backend.qr_login(api_id, api_hash, on_url)
                if res == "authorized":
                    self._set_sstatus("Ready (signed in)")
                    self._goto_search()
                elif res == "password_needed":
                    self.await_password = True
                    self._set_status("2-step password needed. Type it in the Password field above, then press 'STEP 2 - Login'.")
                elif res == "qr_timeout":
                    self._set_status("QR expired before scan. Press 'Login with QR' again.")
            except Exception as e:
                self._set_status(self._fmt_err(e))
        threading.Thread(target=worker, daemon=True).start()

    # ---- البحث ----
    def do_search(self):
        ids = self._ids('search')
        kw = ids.kw.text.strip()
        if not kw:
            return
        depth = ids.depth.text
        ids.rv.data = []
        self._set_sstatus("searching...")

        def progress(msg, i, total, count):
            self._set_sstatus("%s  (%d/%d) - found: %d" % (msg, i, total, count))

        def worker():
            try:
                results = self.backend.search(kw, depth, progress)
                data = [{"text": "%s   @%s" % (r["title"], r["username"]), "link": r["link"]}
                        for r in results]
                Clock.schedule_once(lambda dt: setattr(ids.rv, 'data', data))
                self._set_sstatus("done - results: %d (tap to open)" % len(results))
            except Exception as e:
                self._set_sstatus(self._fmt_err(e))
        threading.Thread(target=worker, daemon=True).start()

    def open_link(self, link):
        if link:
            open_url(link)


if __name__ == "__main__":
    ChannelFinderApp().run()
