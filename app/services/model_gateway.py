"""Provider-specific text chat. No generic proxy, URL input or automatic pulls."""
import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

import httpx


MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}(?::[A-Za-z0-9._-]{1,48})?")
MAX_BYTES = 2 * 1024 * 1024
PLATFORMS = {"ollama": "Ollama", "hermes": "Hermes"}


class ProviderError(Exception):
    def __init__(self, note, status=503):
        self.note = note
        self.status = status
        super().__init__(note)


def local_models(payload):
    models = payload.get("models")
    if not isinstance(models, list):
        raise ProviderError("Ollama вернула неизвестный формат каталога.")
    names = []
    for data in models:
        if not isinstance(data, dict):
            continue
        name = data.get("name")
        if not isinstance(name, str) or not MODEL_ID.fullmatch(name) or "cloud" in name.lower():
            continue
        if ".." in name or "//" in name or data.get("remote_host") or data.get("remote_model"):
            continue
        if name not in names:
            names.append(name)
    return sorted(names)[:100]


class Gateway:
    def __init__(self, settings, transport=None):
        self.settings = settings
        self.transport = transport
        self.inflight = set()

    @asynccontextmanager
    async def slot(self, owner):
        if owner in self.inflight or len(self.inflight) >= 4:
            raise ProviderError("Дождитесь ответа на предыдущий запрос.", 429)
        self.inflight.add(owner)
        try:
            yield
        finally:
            self.inflight.discard(owner)

    def config(self, provider):
        s = self.settings
        if provider == "ollama" and s.xass_ollama_enabled:
            return s.xass_ollama_port, {}
        if provider == "hermes" and s.xass_hermes_chat_enabled:
            key = s.xass_hermes_chat_key.strip()
            path = getattr(s, "xass_hermes_chat_key_file", "")
            if path:
                try:
                    secret = Path(path)
                    if key or not secret.is_absolute() or secret.is_symlink() or not secret.is_file():
                        raise ValueError
                    with secret.open("rb") as source:
                        key = source.read(258).decode("ascii").rstrip("\r\n")
                    if not re.fullmatch(r"[a-f0-9]{64}", key):
                        raise ValueError
                except (OSError, ValueError):
                    raise ProviderError("Проверьте закрытый файл ключа Hermes на сервере XASS.") from None
            if not key or not key.isascii() or not key.isprintable():
                raise ProviderError("На сервере XASS не настроен ключ Hermes API Server.")
            if s.xass_ollama_enabled and s.xass_hermes_chat_port == s.xass_ollama_port:
                raise ProviderError("Укажите отдельные порты для Hermes и Ollama.")
            return s.xass_hermes_chat_port, {"Authorization": "Bearer " + key}
        raise ProviderError("Провайдер отключён на сервере XASS.")

    async def fetch(self, provider, path, body=None):
        port, headers = self.config(provider)
        name = PLATFORMS[provider]
        limit = 85 if body else 4
        transport = self.transport
        if provider == "hermes" and (path_uds := getattr(self.settings, "xass_hermes_chat_socket", "")):
            endpoint = Path(path_uds)
            if (not endpoint.is_absolute() or endpoint.is_symlink() or endpoint.name != "chat.sock"
                    or not endpoint.is_socket()):
                raise ProviderError("Локальная служба Hermes на NAS недоступна. Прямое соединение отключено.")
            transport = httpx.AsyncHTTPTransport(uds=path_uds, retries=0, trust_env=False)
        try:
            async with asyncio.timeout(limit):
                async with httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{port}", headers=headers,
                    trust_env=False, follow_redirects=False, transport=transport,
                    timeout=httpx.Timeout(limit, connect=2.0),
                ) as client:
                    async with client.stream("POST" if body else "GET", path, json=body) as r:
                        if r.status_code != 200:
                            if provider == "hermes" and r.status_code == 503:
                                raise ProviderError("Hermes: VPN XASS недоступен. Прямое подключение отключено.")
                            if provider == "hermes" and r.status_code == 424:
                                raise ProviderError("Hermes: вход к провайдеру не подтверждён. Проверьте профиль на NAS.")
                            if r.status_code in {401, 403}:
                                raise ProviderError(f"{name}: проверьте доступ на сервере.")
                            raise ProviderError(f"{name} не принял запрос (HTTP {r.status_code}).")
                        buffer = bytearray()
                        async for part in r.aiter_bytes(chunk_size=65536):
                            if len(part) + len(buffer) > MAX_BYTES:
                                raise ProviderError(f"{name}: ответ слишком большой.")
                            buffer.extend(part)
                        result = json.loads(buffer)
                        if not isinstance(result, dict):
                            raise ValueError
                        return result
        except (httpx.TimeoutException, TimeoutError):
            raise ProviderError(f"{name} не ответил вовремя. Повторите вручную.") from None
        except (httpx.HTTPError, ValueError, RecursionError):
            raise ProviderError(f"Нет связи с {name}. Проверьте сервис на сервере XASS.") from None

    async def models(self, provider):
        if provider == "ollama":
            return local_models(await self.fetch("ollama", "/api/tags"))
        if provider != "hermes":
            raise ProviderError("Неизвестный провайдер.", 400)
        # Check again for every message, not just when opening the model picker.
        # This is an interlock, not a sandbox: the separate profile must also have
        # no MCP servers, skills, hooks, integrations or access to the XASS volume.
        capabilities = await self.fetch("hermes", "/v1/toolsets")
        rows = capabilities.get("data")
        if (capabilities.get("platform") != "api_server" or not isinstance(rows, list) or not rows
                or not all(isinstance(row, dict) and isinstance(row.get("name"), str)
                           and row["name"] and row.get("enabled") is False for row in rows)):
            raise ProviderError("Нужен отдельный профиль Hermes без инструментов. Текст не отправлен.")
        raw = await self.fetch("hermes", "/v1/models")
        entries = raw.get("data")
        if not isinstance(entries, list):
            raise ProviderError("Проверьте версию Hermes API Server.")
        return sorted({m["id"] for m in entries if isinstance(m, dict)
                       and isinstance(m.get("id"), str) and MODEL_ID.fullmatch(m["id"])})[:100]

    async def describe(self, provider):
        enabled = (self.settings.xass_ollama_enabled if provider == "ollama"
                   else self.settings.xass_hermes_chat_enabled)
        row = dict(id=provider, title=PLATFORMS[provider], models=[], enabled=enabled)
        try:
            row["models"] = await self.models(provider)
            row["note"] = "" if row["models"] else "Нет доступных моделей."
        except ProviderError as error:
            row["note"] = error.note
        return row

    async def chat(self, provider, model, messages):
        if model not in await self.models(provider):
            raise ProviderError("Модель недоступна. Обновите список и выберите другую.", 409)
        body = {"messages": messages, "model": model, "stream": False}
        if provider == "ollama":
            body["options"] = {"num_predict": 2048}
            result = await self.fetch("ollama", "/api/chat", body)
            message = result.get("message")
        else:
            result = await self.fetch("hermes", "/v1/chat/completions", body)
            choices = result.get("choices")
            first = choices[0] if isinstance(choices, list) and choices else None
            message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip() or len(content) > 16000:
            raise ProviderError("Модель не вернула текст подходящей длины.", 502)
        return content.strip()
