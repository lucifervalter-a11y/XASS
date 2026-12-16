#!/usr/bin/env python3
"""XASS desktop for Linux. No background service, browser automation or key files."""
import http.client
import json
import ssl
import threading
from pathlib import Path
from urllib.parse import urlsplit


class Notice(Exception):
    pass


def origin(value):
    raw = value.strip()
    try:
        parts = urlsplit(raw)
        if (parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/")
                or parts.port == 0 or parts.netloc.endswith(":") or parts.username is not None
                or any(c in raw for c in ("?", "#", "\\", "%")) or any(ord(c) < 33 for c in raw)):
            raise ValueError
        parts.hostname.encode("idna")
        return "https://" + parts.netloc
    except (ValueError, UnicodeError):
        raise Notice("Нужен адрес HTTPS без пути, параметров и логина.") from None


def battery_percent(root=Path("/sys/class/power_supply")):
    for path in sorted(root.glob("BAT*/capacity")):
        try:
            with path.open(encoding="ascii") as source:
                n = int(source.read(8))
            if 0 <= n <= 100:
                return n
        except (OSError, ValueError):
            continue
    return None


def https(host, path, body=None, key=None):
    address = urlsplit(origin(host))
    client = http.client.HTTPSConnection(address.hostname, address.port or 443,
                                         timeout=8, context=ssl.create_default_context())
    try:
        headers = {"Accept": "application/json", "Cache-Control": "no-store"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key:
            headers["X-API-Key"] = key
        client.request("HEAD" if body is None else "POST", path,
                       body=json.dumps(body).encode() if body is not None else None, headers=headers)
        result = client.getresponse()
        if body is None:
            return result.status, result.getheader("X-XASS-Status-Only")
        if result.status != 200:
            return result.status, {}
        data = result.read(65537)
        if len(data) > 65536:
            raise Notice("Ответ слишком большой.")
        parsed = json.loads(data)
        if not isinstance(parsed, dict):
            raise Notice("Неизвестный ответ сервера.")
        return result.status, parsed
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise Notice("Нет подтверждения от сервера. Проверьте адрес, сеть и состояние привязки.") from None
    finally:
        client.close()


class Session:
    def __init__(self, request=https):
        self.request = request
        self.cancelled = threading.Event()
        self.key = None
        self.name = None
        self.server = None

    def forget(self):
        self.cancelled.set()
        self.key = self.name = self.server = None

    def pair(self, address, label, code, consent):
        if not consent or self.key or self.cancelled.is_set():
            raise Notice("Сначала разрешите привязку.")
        server = origin(address)
        label = label.strip()
        code = code.strip()
        if not (1 <= len(label) <= 128 and label.isprintable() and 4 <= len(code) <= 64 and code.isprintable()):
            raise Notice("Проверьте метку и одноразовый код.")
        url = "/agent/pair/claim"
        if self.request(server, url) != (204, "1") or self.cancelled.is_set():
            raise Notice("Сервер не подтвердил безопасную привязку. Код не отправлен.")
        status, reply = self.request(server, url, {
            "source_name": label, "source_type": "CUSTOM", "status_only": True, "pair_code": code,
        })
        name, key = reply.get("source_name"), reply.get("agent_api_key")
        if (status != 200 or reply.get("ok") is not True or reply.get("status_only") is not True
                or reply.get("source_type") != "CUSTOM" or not isinstance(name, str)
                or not 1 <= len(name) <= 128 or not name.isprintable() or not isinstance(key, str)
                or not 1 <= len(key) <= 256 or not all(33 <= ord(c) <= 126 for c in key)):
            raise Notice("Привязка не подтверждена. Проверьте устройства в XASS.")
        if not self.cancelled.is_set():
            self.server, self.name, self.key = server, name, key
            if self.cancelled.is_set():
                self.forget()
        return "Подключено: " + name

    def send(self, battery=False):
        name, server, key = self.name, self.server, self.key
        if not key or self.cancelled.is_set():
            raise Notice("Сначала привяжите этот компьютер.")
        body = {"source_name": name, "source_type": "CUSTOM", "agent_distribution": "status-only", "tags": ["linux"]}
        value = battery_percent() if battery else None
        if value is not None:
            body["metrics"] = {"battery_percent": value}
        if self.cancelled.is_set():
            raise Notice("Отключено.")
        status, reply = self.request(server, "/agent/heartbeat", body, key)
        if status in {401, 403, 410}:
            self.forget()
            raise Notice("Привязка отозвана. Нужен новый код.")
        if status != 200 or reply.get("ok") is not True or reply.get("source_name") != name:
            raise Notice("Нет подтверждения статуса. Обновите сервер XASS.")
        return "Статус отправлен" + (f" · {value}%" if value is not None else "")


def main():
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, Gio, GLib, Gtk

    def card(style="panel", horizontal=False):
        direction = Gtk.Orientation.HORIZONTAL if horizontal else Gtk.Orientation.VERTICAL
        layout = Gtk.Box(orientation=direction, spacing=12)
        if style:
            layout.add_css_class(style)
        return layout

    def label(title, style="sub"):
        text = Gtk.Label(label=title, xalign=0, wrap=True, selectable=False)
        text.add_css_class(style)
        return text

    def button(title, action, style=""):
        btn = Gtk.Button(label=title)
        if style:
            btn.add_css_class(style)
        btn.connect("clicked", lambda *_: action())
        return btn

    class Studio(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="site.redvps.XassStudio")
            self.session = Session()
            self.busy = False
            self.window = None
            self.files = []
            self.position = 0
            self.stream = None

        def do_activate(self):
            if self.window:
                self.window.present()
                return
            css = Gtk.CssProvider()
            css.load_from_data(b"""
                window { background: #0c0c10; color: #fafaff; }
                .page { padding: 26px; }
                .panel, .album, .connect { padding: 22px; border-radius: 22px; background: #1c1c23; }
                .album { background: linear-gradient(130deg,#60213b,#33182c); }
                .connect { background: linear-gradient(130deg,#203f82,#312350); }
                .hero { font-size: 32px; font-weight: 700; }
                .title { font-size: 21px; font-weight: 600; }
                .sub { font-size: 14px; color: #c4c5d3; }
                entry, passwordentry { min-height: 36px; border-radius: 11px; }
                button { min-height: 32px; border-radius: 18px; padding: 4px 14px; }
                button.primary { color: white; background: #3764cf; border: 0; text-shadow: none; }
                button.primary:hover { background: #4172ee; }
                button:disabled { opacity: 0.60; }
            """)
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                       Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.window = Gtk.ApplicationWindow(application=self, title="XASS")
            self.window.set_default_size(710, 820)
            self.window.connect("close-request", self.close)
            scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            self.window.set_child(scroll)
            page = card("page")
            scroll.set_child(page)
            page.append(label("XASS", "hero"))
            page.append(label("На этом компьютере   /   Linux"))
            album = card("album")
            album.append(label("Музыка", "title"))
            self.now = label("Откройте аудиофайлы с этого компьютера.")
            album.append(self.now)
            self.controls = Gtk.MediaControls()
            album.append(self.controls)
            actions = card("", True)
            self.prev = button("Назад", lambda: self.play(self.position - 1))
            self.next = button("Далее", lambda: self.play(self.position + 1))
            self.prev.set_sensitive(False)
            self.next.set_sensitive(False)
            for entry in (button("Выбрать файлы", self.pick), self.prev, self.next):
                actions.append(entry)
            album.append(actions)
            page.append(album)
            connect = card("connect")
            connect.append(label("Рабочее пространство", "title"))
            connect.append(label("Откроется браузер с отдельным входом владельца, без ключа этого устройства."))
            page.append(connect)
            self.server = Gtk.Entry(placeholder_text="HTTPS-адрес XASS", text="https://redvps.site")
            connect.append(self.server)
            links = card("", True)
            for title, destination in (("Обмен ↗", "link"), ("Музыка ↗", "music"), ("Модели ИИ ↗", "models")):
                links.append(button(title, lambda view=destination: self.open(view)))
            connect.append(links)
            self.device(page)
            self.window.present()

        def device(self, page):
            panel = card()
            page.append(panel)
            panel.append(label("Статус компьютера", "title"))
            self.name = Gtk.Entry(placeholder_text="Название устройства", max_length=128)
            self.code = Gtk.PasswordEntry(placeholder_text="Одноразовый код")
            self.consent = Gtk.CheckButton(label="Разрешаю привязку к указанному серверу")
            self.include = Gtk.CheckButton(label="Добавлять уровень заряда батареи")
            self.consent.connect("toggled", self.toggle)
            self.send = button("Отправить статус один раз", self.send_status, "primary")
            self.connect_pc = button("Подключить", self.pair, "primary")
            self.forget = button("Отключить и забыть", self.clear)
            self.message = label("Статус не отправляется автоматически. Ключ хранится только до выхода.")
            for entry in (self.name, self.code, self.consent, self.include, self.connect_pc,
                          self.send, self.forget, self.message):
                panel.append(entry)
            self.refresh()

        def open(self, view):
            try:
                url = origin(self.server.get_text()) + "/miniapp.php?standalone=1&view=" + view
                Gio.AppInfo.launch_default_for_uri(url, None)
            except (Notice, GLib.Error):
                self.message.set_text("Проверьте HTTPS-адрес XASS и браузер по умолчанию.")

        def pick(self):
            dialog = Gtk.FileChooserNative.new("Выберите аудио", self.window, Gtk.FileChooserAction.OPEN,
                                              "Открыть", "Отмена")
            dialog.set_select_multiple(True)
            audio = Gtk.FileFilter()
            audio.set_name("Аудиофайлы")
            audio.add_mime_type("audio/*")
            dialog.add_filter(audio)
            dialog.connect("response", self.picked)
            self.picker = dialog
            dialog.show()

        def picked(self, dialog, response):
            if response == Gtk.ResponseType.ACCEPT:
                selection = dialog.get_files()
                files = [selection.get_item(i) for i in range(min(selection.get_n_items(), 250))]
                files = [file for file in files if file.is_native()]
                if files:
                    self.files = files
                    self.play(0)
            dialog.destroy()
            self.picker = None

        def play(self, position):
            if not 0 <= position < len(self.files):
                return
            if self.stream:
                self.stream.pause()
            self.position = position
            source = self.files[position]
            self.now.set_text(f"{position + 1} из {len(self.files)}   ·   {source.get_basename()}")
            self.prev.set_sensitive(position > 0)
            self.next.set_sensitive(position + 1 < len(self.files))
            self.stream = Gtk.MediaFile.new_for_file(source)
            self.controls.set_media_stream(self.stream)
            self.stream.connect("notify::ended", self.ended)
            self.stream.connect("notify::error", self.play_error)
            self.stream.play()
            self.play_error(self.stream)

        def ended(self, source, *_):
            if source == self.stream and source.get_ended():
                self.play(self.position + 1)

        def play_error(self, source, *_):
            if source == self.stream and source.get_error():
                self.now.set_text("Не удалось воспроизвести файл. Проверьте кодеки GStreamer.")

        def toggle(self, *_):
            if not self.consent.get_active() and (self.busy or self.session.key):
                self.clear()
            else:
                self.refresh()

        def refresh(self):
            paired = bool(self.session.key)
            for entry in (self.name, self.server, self.code):
                entry.set_sensitive(not paired and not self.busy)
            self.connect_pc.set_visible(not paired)
            self.connect_pc.set_sensitive(not self.busy and self.consent.get_active())
            self.send.set_visible(paired)
            self.send.set_sensitive(not self.busy and self.consent.get_active())
            self.forget.set_visible(paired or self.busy)
            self.include.set_sensitive(not self.busy)

        def pair(self):
            params = (self.server.get_text(), self.name.get_text(), self.code.get_text(), self.consent.get_active())
            self.code.set_text("")
            self.run_call(self.session.pair, *params)

        def send_status(self):
            if self.consent.get_active():
                self.run_call(self.session.send, self.include.get_active())

        def run_call(self, action, *args):
            if self.busy:
                return
            active = self.session
            self.busy = True
            self.message.set_text("Ожидаем ответ…")
            self.refresh()

            def execute():
                try:
                    result = action(*args)
                except Notice as error:
                    result = str(error)
                except Exception:
                    result = "Не удалось выполнить запрос. Проверьте доступность XASS."
                GLib.idle_add(self.finish, active, result)

            threading.Thread(target=execute, daemon=True).start()

        def finish(self, active, result):
            if active is self.session and self.window:
                self.busy = False
                if active.cancelled.is_set():
                    self.clear()
                self.message.set_text(result)
                self.refresh()
            return False

        def clear(self):
            self.session.forget()
            self.busy = False
            self.session = Session()
            self.code.set_text("")
            self.name.set_text("")
            self.consent.set_active(False)
            self.include.set_active(False)
            self.message.set_text("Отключено. Для отзыва ключа удалите привязку в панели владельца.")
            self.refresh()

        def close(self, *_):
            self.session.forget()
            if self.stream:
                self.stream.pause()
                self.stream = None
            self.window = None
            return False

    return Studio().run(None)


if __name__ == "__main__":
    raise SystemExit(main())
