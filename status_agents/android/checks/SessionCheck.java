package org.xass.status;

import java.io.IOException;
import java.net.URI;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.Map;

public final class SessionCheck {
    private static final class FakeTransport implements AgentSession.Transport {
        AgentSession.Reply reply;
        AgentSession.Request last;
        int calls;
        int probes;
        AgentSession.Capability capability = new AgentSession.Capability(204, "1");
        Runnable onProbe;
        @Override public AgentSession.Capability head(URI url, AgentSession.Cancellation cancellation) {
            probes++;
            check(url.toString().equals("https://server.invalid:8443/agent/pair/claim"));
            if (onProbe != null) onProbe.run();
            return capability;
        }
        @Override public AgentSession.Reply post(AgentSession.Request request) {
            calls++;
            last = request;
            return reply;
        }
    }

    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }
    private static void rejected(Runnable operation) {
        try { operation.run(); }
        catch (IllegalArgumentException | IllegalStateException expected) { return; }
        throw new AssertionError("Operation was permitted");
    }

    private static String complete(AgentSession session, AgentSession.Request request) throws IOException {
        return session.finish(request, session.exchange(request));
    }

    public static void main(String[] args) throws Exception {
        FakeTransport fake = new FakeTransport();
        AgentSession session = new AgentSession(fake);
        String origin = "https://server.invalid:8443";
        String label = "Тестовый телефон";
        rejected(() -> session.heartbeat(null, null));
        rejected(() -> session.pair(origin, "DEMO", label, false));
        for (String bad : Arrays.asList("http://server.invalid", "https://user@server.invalid",
                origin + "/api", origin + "?key=test", origin + "#fragment", "https://server.invalid:0"))
            rejected(() -> session.pair(bad, "DEMO", label, true));
        rejected(() -> session.pair(origin, "DEMO", " ", true));
        check(fake.calls == 0 && fake.probes == 0);
        for (AgentSession.Capability unsupported : Arrays.asList(
                new AgentSession.Capability(405, null), new AgentSession.Capability(204, null),
                new AgentSession.Capability(302, "1"), new AgentSession.Capability(200, "1"),
                new AgentSession.Capability(204, "0"))) {
            fake.capability = unsupported;
            String message = complete(session, session.pair(origin, "DEMO", label, true));
            check(message.contains("обновите сервер") && !session.paired() && fake.calls == 0);
        }
        check(fake.probes == 5);
        fake.capability = new AgentSession.Capability(204, "1");
        fake.onProbe = session::forget;
        AgentSession.Request cancelledDuringProbe = session.pair(origin, "DEMO", label, true);
        try { session.exchange(cancelledDuringProbe); throw new AssertionError(); }
        catch (IOException cancelled) { check(fake.calls == 0 && fake.probes == 6); }
        check(session.finish(cancelledDuringProbe, null) == null);
        fake.onProbe = null;
        AgentSession.Request stale = session.pair(origin, "DEMO", label, true);
        boolean[] aborted = {false};
        stale.cancellation.bindAbort(() -> aborted[0] = true);
        session.forget();
        check(aborted[0]);
        try { session.exchange(stale); throw new AssertionError(); }
        catch (IOException expected) { check(fake.calls == 0); }

        AgentSession.Request pair = session.pair(origin + "/", "DEMO", label, true);
        check(session.finish(stale, new AgentSession.Reply(200, true, true, "CUSTOM", "obsolete", "fake-obsolete")) == null);
        check(!session.paired() && session.busy());
        fake.reply = new AgentSession.Reply(200, true, true, "CUSTOM", "server-assigned", "fake-key");
        complete(session, pair);
        check(fake.probes == 7 && fake.calls == 1);
        check(fake.last.key == null && fake.last.url.toString().equals(origin + "/agent/pair/claim"));
        check(fake.last.payload.keySet().equals(new HashSet<>(Arrays.asList("pair_code", "source_name", "source_type", "status_only"))));
        check(fake.last.payload.get("pair_code").equals("DEMO") && fake.last.payload.get("source_name").equals(label));
        check(Boolean.TRUE.equals(fake.last.payload.get("status_only")));
        check(fake.last.payload.get("source_type").equals("CUSTOM") && session.name().equals("server-assigned"));

        AgentSession.Request pulse = session.heartbeat(null, null);
        rejected(() -> session.heartbeat(null, null));
        fake.reply = new AgentSession.Reply(200, true, false, null, "server-assigned", null);
        check(complete(session, pulse).equals("Статус отправлен."));
        check(fake.probes == 7);
        check(pulse.key.equals("fake-key") && pulse.url.toString().equals(origin + "/agent/heartbeat"));
        check(pulse.payload.keySet().equals(new HashSet<>(Arrays.asList("source_name", "source_type", "tags", "agent_distribution"))));
        check(pulse.payload.get("source_name").equals("server-assigned"));
        check(pulse.payload.get("source_type").equals("CUSTOM"));
        check(pulse.payload.get("tags").equals(Collections.singletonList("android")));
        check(pulse.payload.get("agent_distribution").equals("status-only"));

        for (AgentSession.Reply wrong : Arrays.asList(
                new AgentSession.Reply(200, false, false, null, null, null), // {}
                new AgentSession.Reply(200, false, false, null, "server-assigned", null),
                new AgentSession.Reply(200, true, false, null, "another-device", null))) {
            fake.reply = wrong;
            check(!complete(session, session.heartbeat(null, null)).equals("Статус отправлен."));
            check(session.paired());
        }
        pulse = session.heartbeat(68, 23.5);
        Map<?, ?> metrics = (Map<?, ?>) pulse.payload.get("metrics");
        check(metrics.size() == 2 && metrics.get("battery_percent").equals(68)
                && metrics.get("battery_temperature_c").equals(23.5));
        complete(session, pulse);
        pulse = session.heartbeat(-1, Double.NaN);
        check(!pulse.payload.containsKey("metrics"));
        session.forget();
        check(session.finish(pulse, fake.reply) == null && !session.paired());

        for (int code : Arrays.asList(401, 403, 410)) {
            fake.reply = new AgentSession.Reply(200, true, true, "CUSTOM", "test", "fake-key");
            complete(session, session.pair(origin, "DEMO", label, true));
            fake.reply = new AgentSession.Reply(code, false, false, null, null, null);
            complete(session, session.heartbeat(null, null));
            check(!session.paired() && !session.busy() && session.name() == null);
            rejected(() -> session.heartbeat(null, null));
            rejected(() -> session.pair(origin, "DEMO", label, false));
        }
        for (String invalid : Arrays.asList(null, "", " ", "bad\r\nname")) {
            fake.reply = new AgentSession.Reply(200, true, true, "CUSTOM", invalid, "fake-key");
            complete(session, session.pair(origin, "DEMO", label, true));
            check(!session.paired());
        }
        for (AgentSession.Reply wrong : Arrays.asList(
                new AgentSession.Reply(200, false, true, "CUSTOM", "test", "fake-key"),
                new AgentSession.Reply(200, true, false, "CUSTOM", "test", "fake-key"),
                new AgentSession.Reply(200, true, true, "PC_AGENT", "test", "fake-key"),
                new AgentSession.Reply(200, true, true, "CUSTOM", "test", "bad\nkey"))) {
            fake.reply = wrong;
            complete(session, session.pair(origin, "DEMO", label, true));
            check(!session.paired());
        }
        fake.reply = new AgentSession.Reply(302, false, false, null, null, null);
        complete(session, session.pair(origin, "DEMO", label, true));
        check(!session.paired());
        System.out.println("PASS: credential-free capability probe, zero POST on old server or cancellation, pairing, consent, request shapes, cancellation, stale responses, revocation.");
    }
}
