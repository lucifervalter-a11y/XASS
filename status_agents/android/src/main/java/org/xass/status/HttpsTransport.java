package org.xass.status;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.net.URI;
import javax.net.ssl.HttpsURLConnection;

final class HttpsTransport implements AgentSession.Transport {
    private static String string(JSONObject object, String field) {
        Object value = object.opt(field);
        return value instanceof String ? (String) value : null;
    }

    private static HttpsURLConnection connection(URI url) throws IOException {
        HttpsURLConnection con = (HttpsURLConnection) url.toURL().openConnection();
        con.setInstanceFollowRedirects(false);
        con.setUseCaches(false);
        con.setConnectTimeout(8000);
        con.setReadTimeout(8000);
        return con;
    }

    @Override public AgentSession.Capability head(URI claimUrl, AgentSession.Cancellation cancellation) throws IOException {
        HttpsURLConnection con = connection(claimUrl);
        try {
            cancellation.bindAbort(con::disconnect);
            con.setRequestMethod("HEAD");
            if (cancellation.isCancelled()) throw new IOException("Cancelled");
            return new AgentSession.Capability(con.getResponseCode(), con.getHeaderField("X-XASS-Status-Only"));
        } finally {
            cancellation.unbindAbort();
            con.disconnect();
        }
    }

    @Override public AgentSession.Reply post(AgentSession.Request request) throws IOException {
        HttpsURLConnection con = connection(request.url);
        try {
            request.cancellation.bindAbort(con::disconnect);
            con.setRequestMethod("POST");
            con.setDoOutput(true);
            con.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            if (request.key != null) con.setRequestProperty("X-API-Key", request.key);
            byte[] body = new JSONObject(request.payload).toString().getBytes(StandardCharsets.UTF_8);
            con.setFixedLengthStreamingMode(body.length);
            if (request.cancellation.isCancelled()) throw new IOException("Cancelled");
            try (OutputStream output = con.getOutputStream()) {
                if (request.cancellation.isCancelled()) throw new IOException("Cancelled");
                output.write(body);
            }
            int status = con.getResponseCode();
            if (status < 200 || status >= 300)
                return new AgentSession.Reply(status, false, false, null, null, null);
            try (InputStream input = con.getInputStream()) {
                ByteArrayOutputStream data = new ByteArrayOutputStream();
                byte[] block = new byte[1024];
                int count;
                while ((count = input.read(block)) != -1) {
                    if (data.size() + count > 65536) throw new IOException("Invalid response");
                    data.write(block, 0, count);
                }
                // Consume only the acknowledgement and, on pairing, the issued credential.
                JSONObject reply = new JSONObject(data.toString("UTF-8"));
                return new AgentSession.Reply(status, Boolean.TRUE.equals(reply.opt("ok")),
                        request.key == null && Boolean.TRUE.equals(reply.opt("status_only")),
                        request.key == null ? string(reply, "source_type") : null, string(reply, "source_name"),
                        request.key == null ? string(reply, "agent_api_key") : null);
            } catch (JSONException invalid) {
                return new AgentSession.Reply(status, false, false, null, null, null);
            }
        } finally {
            request.cancellation.unbindAbort();
            con.disconnect();
        }
    }
}
