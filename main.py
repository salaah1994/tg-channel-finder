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

# --- Telethon (واجهة تلكرام) ---
try:
    from telethon import TelegramClient, functions, types, errors
    from telethon.sessions import StringSession
    TELETHON_OK = True
except Exception:
    TELETHON_OK = False

# --- تشكيل النص العربي للعرض (اختياري) ---
try:
    import arabic_reshaper
    from bidi.algorithm import get_display

    def ar(t):
        try:
            return get_display(arabic_reshaper.reshape(t))
        except Exception:
            return t
except Exception:
    def ar(t):
        return t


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

    def resume(self, a, h):
        return self._submit(self._resume(a, h))

    def start(self, a, h, p):
        return self._submit(self._start(a, h, p))

    def code(self, c):
        return self._submit(self._code(c))

    def password(self, p):
        return self._submit(self._password(p))

    def search(self, kw, depth, progress):
        return self._submit(self.engine.search(kw, depth, progress))


# =====================  الواجهة  =====================
class ChannelButton(Button):
    link = StringProperty("")


Factory.register("ChannelButton", cls=ChannelButton)

KV = """
ScreenManager:
    LoginScreen:
    SearchScreen:

<LoginScreen@Screen>:
    name: 'login'
    BoxLayout:
        orientation: 'vertical'
        padding: 16
        spacing: 8
        Label:
            text: 'Telegram Channel Finder'
            bold: True
            size_hint_y: None
            height: 44
        TextInput:
            id: api_id
            hint_text: 'api_id (number)'
            multiline: False
            size_hint_y: None
            height: 46
        TextInput:
            id: api_hash
            hint_text: 'api_hash'
            multiline: False
            size_hint_y: None
            height: 46
        TextInput:
            id: phone
            hint_text: 'phone  e.g. +9647xxxxxxxxx'
            multiline: False
            size_hint_y: None
            height: 46
        Button:
            text: '1) Send code'
            size_hint_y: None
            height: 50
            on_release: app.send_code()
        TextInput:
            id: code
            hint_text: 'code from Telegram'
            multiline: False
            size_hint_y: None
            height: 46
        TextInput:
            id: password
            hint_text: 'password (only if you use 2FA)'
            password: True
            multiline: False
            size_hint_y: None
            height: 46
        Button:
            text: '2) Login'
            size_hint_y: None
            height: 50
            on_release: app.login()
        Label:
            id: status
            text: ''
            size_hint_y: None
            height: 70

<SearchScreen@Screen>:
    name: 'search'
    BoxLayout:
        orientation: 'vertical'
        padding: 12
        spacing: 6
        BoxLayout:
            size_hint_y: None
            height: 50
            spacing: 6
            TextInput:
                id: kw
                hint_text: 'keyword'
                multiline: False
            Spinner:
                id: depth
                text: 'normal'
                values: ['quick', 'normal', 'deep']
                size_hint_x: None
                width: 110
            Button:
                text: 'Search'
                size_hint_x: None
                width: 90
                on_release: app.do_search()
        Label:
            id: sstatus
            text: 'Ready'
            size_hint_y: None
            height: 28
        RecycleView:
            id: rv
            viewclass: 'ChannelButton'
            RecycleBoxLayout:
                default_size: None, 48
                default_size_hint: 1, None
                size_hint_y: None
                height: self.minimum_height
                orientation: 'vertical'

<ChannelButton>:
    halign: 'left'
    valign: 'middle'
    text_size: self.width - 20, None
    padding: 10, 4
    on_release: app.open_link(self.link)
"""


class ChannelFinderApp(App):
    def build(self):
        self.title = "TG Channel Finder"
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
        if cfg.get("api_id") and cfg.get("api_hash") and os.path.exists(self.session_file):
            self._set_status("resuming saved session...")

            def worker():
                try:
                    res = self.backend.resume(int(cfg["api_id"]), cfg["api_hash"])
                    if res == "authorized":
                        self._set_sstatus("Ready (signed in)")
                        self._goto_search()
                    else:
                        self._set_status("Please sign in.")
                except Exception as e:
                    self._set_status("resume failed: %s" % e)
            threading.Thread(target=worker, daemon=True).start()

    # ---- تسجيل الدخول ----
    def send_code(self):
        if not self.backend:
            self._set_status("Telethon missing.")
            return
        ids = self._ids('login')
        try:
            api_id = int(ids.api_id.text.strip())
        except ValueError:
            self._set_status("api_id must be a number.")
            return
        api_hash = ids.api_hash.text.strip()
        phone = ids.phone.text.strip()
        if not api_hash or not phone:
            self._set_status("Fill api_hash and phone.")
            return
        self._save_config({"api_id": api_id, "api_hash": api_hash, "phone": phone})
        self._set_status("sending code...")

        def worker():
            try:
                res = self.backend.start(api_id, api_hash, phone)
                if res == "authorized":
                    self._set_sstatus("Ready (signed in)")
                    self._goto_search()
                else:
                    self._set_status("Code sent. Enter the code, then press Login.")
            except Exception as e:
                self._set_status("error: %s" % e)
        threading.Thread(target=worker, daemon=True).start()

    def login(self):
        if not self.backend:
            return
        ids = self._ids('login')
        code = ids.code.text.strip()
        pw = ids.password.text.strip()

        def worker():
            try:
                if self.await_password:
                    res = self.backend.password(pw)
                else:
                    res = self.backend.code(code)
                    if res == "password_needed":
                        self.await_password = True
                        self._set_status("2FA detected. Enter password, then press Login again.")
                        return
                if res == "authorized":
                    self._set_sstatus("Ready (signed in)")
                    self._goto_search()
            except Exception as e:
                self._set_status("login error: %s" % e)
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
                data = [{"text": "%s  @%s" % (ar(r["title"]), r["username"]), "link": r["link"]}
                        for r in results]
                Clock.schedule_once(lambda dt: setattr(ids.rv, 'data', data))
                self._set_sstatus("done - results: %d (tap to open)" % len(results))
            except Exception as e:
                self._set_sstatus("search error: %s" % e)
        threading.Thread(target=worker, daemon=True).start()

    def open_link(self, link):
        if link:
            open_url(link)


if __name__ == "__main__":
    ChannelFinderApp().run()
