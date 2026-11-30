package org.xass.status;

import java.io.IOException;
import java.net.URI;
import java.net.URISyntaxException;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

/** Session state is owned by the UI thread. Only exchange() runs on the I/O thread. */
final class AgentSession {
    interface Transport {
        Capability head(URI claimUrl, Cancellation cancellation) throws IOException;
        Reply post(Request request) throws IOException;
    }

    static final class Capability {
        final int status;
        final String marker;

        Capability(int status, String marker) {
            this.status = status;
            this.marker = marker;
        }
    }

    static final class Request {
        final URI url;
        final Map<String, Object> payload;
        final String key;
        final Cancellation cancellation = new Cancellation();

        Request(URI url, Map<String, Object> payload, String key) {
            this.url = url;
            this.payload = Collections.unmodifiableMap(payload);
            this.key = key;
        }

    }

    static final class Cancellation {
        private boolean cancelled;
        private Runnable abort;

        synchronized void bindAbort(Runnable callback) throws IOException {
            if (cancelled) throw new IOException("Cancelled");
            abort = callback;
        }

        synchronized void unbindAbort() { abort = null; }

        synchronized void cancel() {
            cancelled = true;
            if (abort != null) abort.run();
            abort = null;
        }

        synchronized boolean isCancelled() { return cancelled; }
    }

    static final class Reply {
        final int status;
        final boolean ok;
        final boolean statusOnly;
        final String sourceType;
        final String name;
        final String key;

        Reply(int status, boolean ok, boolean statusOnly, String sourceType, String name, String key) {
            this.status = status;
            this.ok = ok;
            this.statusOnly = statusOnly;
            this.sourceType = sourceType;
            this.name = name;
            this.key = key;
        }
    }

    private static final Reply UNSUPPORTED = new Reply(0, false, false, null, null, null);
    private final Transport transport;
    private Request pending;
    private URI origin;
    private String key;
    private String name;

    AgentSession(Transport transport) { this.transport = transport; }
    boolean paired() { return key != null; }
    boolean busy() { return pending != null; }
    String name() { return name; }

    private static URI server(String text) {
        try {
            URI uri = new URI(text.trim());
            if ("https".equalsIgnoreCase(uri.getScheme()) && uri.getHost() != null
                    && uri.getRawUserInfo() == null && uri.getRawQuery() == null
                    && uri.getRawFragment() == null && uri.getPort() != 0 && uri.getPort() <= 65535
                    && (uri.getRawPath().isEmpty() || uri.getRawPath().equals("/"))) {
                return uri;
            }
        } catch (URISyntaxException ignored) { }
        throw new IllegalArgumentException("Введите HTTPS-адрес сервера без пути, логина и параметров.");
    }

    private static boolean validName(String value) {
        if (value == null || value.trim().isEmpty() || value.length() > 128) return false;
        for (int i = 0; i < value.length(); i++) {
            if (Character.isISOControl(value.charAt(i))) return false;
        }
        return true;
    }

    private static boolean validKey(String value) {
        if (value == null || value.isEmpty() || value.length() > 256) return false;
        for (int i = 0; i < value.length(); i++) {
            if (value.charAt(i) < 33 || value.charAt(i) > 126) return false;
        }
        return true;
    }

    Request pair(String address, String code, String label, boolean consent) {
        if (!consent) throw new IllegalArgumentException("Подтвердите согласие на передачу.");
        if (busy() || paired()) throw new IllegalStateException("Сначала завершите текущее подключение.");
        URI destination = server(address);
        label = label.trim();
        code = code.trim();
        if (!validName(label)) throw new IllegalArgumentException("Укажите метку от 1 до 128 символов.");
        if (!validName(code) || code.length() < 4 || code.length() > 64)
            throw new IllegalArgumentException("Проверьте одноразовый код.");
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("pair_code", code);
        body.put("status_only", true);
        body.put("source_name", label);
        body.put("source_type", "CUSTOM");
        origin = destination;
        pending = new Request(origin.resolve("/agent/pair/claim"), body, null);
        return pending;
    }

    Request heartbeat(Integer percent, Double temperature) {
        if (!paired() || busy()) throw new IllegalStateException("Сначала подключите устройство.");
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("source_name", name);
        body.put("source_type", "CUSTOM");
        body.put("tags", Collections.singletonList("android"));
        body.put("agent_distribution", "status-only");
        Map<String, Object> metrics = new LinkedHashMap<>();
        if (percent != null && percent >= 0 && percent <= 100) metrics.put("battery_percent", percent);
        if (temperature != null && !temperature.isNaN() && !temperature.isInfinite())
            metrics.put("battery_temperature_c", temperature);
        if (!metrics.isEmpty()) body.put("metrics", metrics);
        pending = new Request(origin.resolve("/agent/heartbeat"), body, key);
        return pending;
    }

    Reply exchange(Request request) throws IOException {
        Cancellation cancellation = request.cancellation;
        if (cancellation.isCancelled()) throw new IOException("Cancelled");
        if (request.key == null) {
            Capability capability;
            try {
                capability = transport.head(request.url, cancellation);
            } catch (IOException unavailable) {
                return UNSUPPORTED;
            }
            if (cancellation.isCancelled()) throw new IOException("Cancelled");
            if (capability.status != 204 || !"1".equals(capability.marker)) return UNSUPPORTED;
        }
        return transport.post(request);
    }

    /** Returns null for an obsolete completion delivered after disconnect or a new pairing. */
    String finish(Request request, Reply reply) {
        if (pending != request) return null;
        pending = null;
        if (reply == UNSUPPORTED) {
            forget();
            return "Код не отправлен. Проверьте адрес и соединение или обновите сервер XASS: нужна поддержка ключей только для статуса.";
        }
        if (reply == null) {
            return request.key == null
                    ? "Ответ не получен. Проверьте привязку в панели владельца перед повтором."
                    : "Ответ не получен. Проверьте соединение.";
        }
        if (reply.status == 401 || reply.status == 403 || reply.status == 410) {
            forget();
            return "Доступ отклонён или отозван. Для подключения нужен новый код.";
        }
        if (reply.status < 200 || reply.status >= 300)
            return "Сервер вернул HTTP " + reply.status + ".";
        if (request.key == null) {
            if (!reply.ok || !reply.statusOnly || !"CUSTOM".equals(reply.sourceType) || !validName(reply.name) || !validKey(reply.key)) {
                forget();
                return "Сервер не подтвердил привязку ключа только для статуса. Отзовите привязку в панели владельца.";
            }
            name = reply.name;
            key = reply.key;
            return "Подключено как " + name + ".";
        }
        return reply.ok && name.equals(reply.name) ? "Статус отправлен." : "Сервер не подтвердил статус этого устройства.";
    }

    void forget() {
        if (pending != null) pending.cancellation.cancel();
        pending = null;
        key = null;
        name = null;
        origin = null;
    }
}
