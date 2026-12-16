using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace Xass.Native.Services;

/// One foreground client. Invoke on the UI context; never retain files on disk.
public sealed class ExchangeSession
{
    public record Attachment(string Id, string Name, int Size, string Digest, string Phase, int Position = 0);
    public const int Limit = 32 * 1024 * 1024;
    private const int Chunk = 49152;
    private readonly XaipsCipher cipher = new();
    private readonly Queue<(uint Sequence, string Box, string Kind)> packets = new();
    private readonly Func<string, object, Task<JsonElement>> request;
    private readonly CancellationTokenSource stop = new();
    private string ticket = "";
    private bool remoteAccepted, acknowledged;
    private byte[]? pair;
    public bool Reconnecting => pair != null;
    public byte[] PairForLocalStorage() => Phase == "live" && pair == null
        ? cipher.LocalPair() : throw new InvalidOperationException("Сначала подтвердите код на обоих устройствах.");
    private uint ack;
    private byte[]? data;
    public string Room { get; private set; } = "";
    public string Verification => cipher.Verification;
    public string Phase { get; private set; } = "starting";
    public string Note { get; private set; } = "";
    public Attachment? File { get; private set; }
    public bool Accepted { get; private set; }
    public Action? Changed;
    public Action<string, bool>? Message;
    public Action<JsonElement>? Screen;
    public Action? Disconnected;
    public bool CanRequestScreen { get; private set; }

    public ExchangeSession(Func<string, object, Task<JsonElement>> transport) => request = transport;

    private static void Check(JsonElement reply)
    {
        int status = reply.GetProperty("status").GetInt32();
        if (status == 200) return;
        if (status >= 500) throw new IOException();
        throw new InvalidOperationException(status switch {
            401 or 403 => "Привяжите этот ПК к учётной записи владельца через HTTPS.",
            404 => "Обновите сервер XASS для обмена между устройствами.",
            410 => "Сеанс завершён или код устарел. Создайте новый код.",
            429 => "Слишком много сеансов. Подождите две минуты.",
            _ => "Сервер отклонил запрос. Проверьте код и версию XASS."
        });
    }

    private void Pair(JsonElement result, bool creator)
    {
        string peer = result.TryGetProperty("key", out var key) ? key.GetString() ?? "" : "";
        if (cipher.Peer.Length > 0) {
            if (cipher.Peer != peer) throw new InvalidDataException();
        } else if (peer.Length > 0) {
            cipher.Pair(Room, peer, creator);
            Phase = "compare";
            if (pair!=null)
            {
                Push("verified", new {type="verified", proof=cipher.Prove(pair), screen="rtc1"});
                Accepted=true;
            }
            Changed?.Invoke();
        }
    }
    private void Ready()
    {
        if (!acknowledged || !remoteAccepted) return;
        Phase = "live";
        Changed?.Invoke();
    }
    private void Push(string kind, object value)
    {
        if (packets.Count >= 16) throw new InvalidDataException();
        var (seq, box) = cipher.Seal(value);
        packets.Enqueue((seq, box, kind));
    }

    public async Task RunAsync(string? input, byte[]? remembered=null)
    {
        try {
            if(input!=null && remembered!=null) throw new InvalidDataException();
            pair=remembered?.ToArray();
            bool creator = input == null;
            string code = (input ?? "").Trim().Replace(" ", "").Replace("-", "").ToUpperInvariant();
            if (!creator && !Regex.IsMatch(code, @"\A[2-9A-HJ-NP-Z]{10}\z"))
                throw new InvalidOperationException("Введите 10 символов с другого устройства.");
            var result = pair!=null ? await request("rendezvous",new {key=cipher.Key,hint=XaipsCipher.Rendezvous(pair)})
                : creator ? await request("create", new { key = cipher.Key })
                : await request("join", new { key = cipher.Key, room = code });
            Check(result);
            if(pair!=null)creator=!result.TryGetProperty("key",out _);
            Room = result.GetProperty("room").GetString() ?? "";
            ticket = result.GetProperty("ticket").GetString() ?? "";
            if (Room.Length != 10 || ticket.Length != 43 || (input!=null && Room != code)) throw new InvalidDataException();
            if (stop.IsCancellationRequested) { await LeaveAsync(); return; }
            Phase = "waiting";
            Pair(result, creator);
            Changed?.Invoke();
            await PumpAsync(creator);
        } catch (OperationCanceledException) when (stop.IsCancellationRequested) {
        } catch (InvalidOperationException failure) {
            End(failure.Message);
        } catch (Exception) {
            End("Сеанс остановлен. Проверьте сеть и сверку устройств.");
        }
    }

    private async Task PumpAsync(bool creator)
    {
        int failures = 0;
        while (!stop.IsCancellationRequested)
        {
            bool sending = packets.TryPeek(out var head);
            JsonElement reply;
            try
            {
                reply = await request("exchange", new { room = Room, ticket, cursor = cipher.Received,
                    seq = sending ? head.Sequence : 0, box = sending ? head.Box : "" });
                if (stop.IsCancellationRequested) return;
                Check(reply);
            }
            catch (Exception ex) when (ex is IOException or TimeoutException)
            {
                if (stop.IsCancellationRequested || ++failures > 5) throw;
                Disconnected?.Invoke();
                Note = "Нет связи. Повторяем подключение…"; Changed?.Invoke();
                await Task.Delay(Math.Min(8000, 500 << failures), stop.Token);
                continue;
            }
            if (failures != 0) { failures = 0; Note = ""; Changed?.Invoke(); }
            Pair(reply, creator);
            uint receipt = reply.GetProperty("ack").GetUInt32();
            if (receipt != ack)
            {
                if (!sending || receipt != head.Sequence || receipt != ack + 1) throw new InvalidDataException();
                packets.Dequeue(); ack = receipt;
                if (head.Kind == "verified") { acknowledged = true; Ready(); }
            }
            var incoming = reply.GetProperty("packets");
            if (incoming.GetArrayLength() > 4) throw new InvalidDataException();
            foreach (var packet in incoming.EnumerateArray())
                Handle(cipher.Open(packet.GetProperty("seq").GetUInt32(), packet.GetProperty("box").GetString() ?? ""));
            if (File?.Phase == "sending" && packets.Count == 0) NextPart();
            int delay = incoming.GetArrayLength() > 0 ? 0 : packets.Count > 0 ?
                (sending && receipt != head.Sequence ? 100 : 0) : Phase == "live" ? 525 : 1050;
            if (delay > 0) await Task.Delay(delay, stop.Token);
            else await Task.Yield();
        }
    }

    public void Confirm()
    {
        if (Phase != "compare" || Accepted) return;
        Push("verified", new { type = "verified", screen="rtc1" });
        Accepted = true;
        Changed?.Invoke();
    }

    public bool Write(string input)
    {
        string value = input.Trim();
        if (Phase != "live" || value.Length is < 1 or > 4000 || packets.Count >= 10) return false;
        Push("text", new { type = "text", value });
        Message?.Invoke(value, true);
        return true;
    }

    private static string SafeName(string name)
    {
        name = Regex.Replace(name, @"[\p{C}\\/:*?""<>|]", "_").Trim(' ', '.');
        if (name.Length > 140) name = name[^140..];
        if (Regex.IsMatch(name, @"^(aux|prn|con|nul|com\d|lpt\d)(\.|$)", RegexOptions.IgnoreCase)) name = "_" + name;
        return name.Length > 0 ? name : "Файл";
    }

    public void Offer(string name, byte[] bytes)
    {
        if (Phase != "live" || File != null || bytes.Length is < 1 or > Limit || packets.Count >= 10)
            throw new InvalidOperationException("Выберите непустой файл до 32 МБ после завершения предыдущей передачи.");
        var id = XaipsCipher.Encode(RandomNumberGenerator.GetBytes(16));
        var hash = XaipsCipher.Encode(SHA256.HashData(bytes));
        name = SafeName(name);
        Push("file-offer", new { type = "file-offer", id, name, size = bytes.Length, hash });
        data = bytes;
        File = new(id, name, bytes.Length, hash, "waiting");
        Changed?.Invoke();
    }

    public void AcceptFile()
    {
        if (File is not { Phase: "offered" } item) return;
        Push("file-accept", new { type = "file-accept", id = item.Id });
        data = new byte[item.Size];
        File = item with { Phase = "receiving" };
        Changed?.Invoke();
    }

    public void CancelFile(bool notify = true)
    {
        if (File is not { } item) return;
        if (notify && item.Phase is not ("done" or "received"))
            Push("file-cancel", new { type = "file-cancel", id = item.Id });
        if (data != null) CryptographicOperations.ZeroMemory(data);
        data = null; File = null;
        Changed?.Invoke();
    }

    public byte[] CopyDownload(string id) =>
        File is { Phase: "received" } item && item.Id == id && data != null
            ? data.ToArray() : throw new InvalidOperationException("Передача уже завершена.");

    private void NextPart()
    {
        if (File == null || data == null) throw new InvalidDataException();
        int offset = File.Position;
        int end = Math.Min(offset + Chunk, File.Size);
        Push("file-part", new { type = "file-part", id = File.Id, offset, data = XaipsCipher.Encode(data[offset..end]) });
        File = File with { Position = end, Phase = end == File.Size ? "checking" : "sending" };
        Changed?.Invoke();
    }

    internal static bool ValidSignal(JsonElement message)
    {
        if (message.ValueKind != JsonValueKind.Object || !message.TryGetProperty("type", out var kind)
            || kind.ValueKind != JsonValueKind.String || !message.TryGetProperty("id",out var field)
            || field.ValueKind != JsonValueKind.String || !Regex.IsMatch(field.GetString()??"", @"\A[A-Za-z0-9_-]{22}\z")) return false;
        var type=kind.GetString();
        int fields=message.EnumerateObject().Count();
        if (type is "screen-invite" or "screen-watch" or "screen-end" or "screen-request") return fields==2;
        if (type is not ("screen-offer" or "screen-answer") || fields!=3 ||
            !message.TryGetProperty("sdp",out var value) || value.ValueKind!=JsonValueKind.String) return false;
        var sdp=value.GetString()??"";
        return sdp.Length is > 0 and <=24000 && Regex.Matches(sdp,@"(?m)^m=").Count==1 &&
            Regex.IsMatch(sdp,@"(?m)^m=video ") && sdp.All(c=>c is '\r' or '\n' or '\t' or >= ' ' and <= '~');
    }

    public bool Signal(JsonElement packet)
    {
        if (Phase!="live" || packets.Count>=15 || !ValidSignal(packet)) return false;
        if (packet.GetProperty("type").GetString()=="screen-request" && !CanRequestScreen) return false;
        Push("screen",packet);
        return true;
    }

    private void Handle(JsonElement message)
    {
        string type = message.GetProperty("type").GetString() ?? "";
        if (type == "verified" && !remoteAccepted)
        {
            bool hasProof = message.TryGetProperty("proof",out var proof);
            if ((pair is null) == hasProof || (pair!=null && !cipher.Authenticated(pair,proof.GetString()??"")))
                throw new InvalidOperationException("Устройство не подтверждено. Повторите привязку по новому коду.");
            CanRequestScreen=message.TryGetProperty("screen",out var capability) && capability.GetString()=="rtc1";
            remoteAccepted = true; Ready(); return;
        }
        if (Phase != "live") throw new InvalidDataException();
        if (type == "text") {
            string value = message.GetProperty("value").GetString() ?? "";
            if (value.Length > 4000) throw new InvalidDataException();
            Message?.Invoke(value, false);
            return;
        }
        string id = message.GetProperty("id").GetString() ?? "";
        if (!Regex.IsMatch(id, @"\A[A-Za-z0-9_-]{22}\z")) throw new InvalidDataException();
        if (type.StartsWith("screen-",StringComparison.Ordinal)) {
            if(!ValidSignal(message)) throw new InvalidDataException();
            if(Screen!=null)Screen(message);
            else if(type is "screen-invite" or "screen-request") Push("screen-end", new {type="screen-end",id});
            return;
        }
        if (type == "file-offer") {
            int size = message.GetProperty("size").GetInt32();
            string hash = message.GetProperty("hash").GetString() ?? "";
            string name = message.GetProperty("name").GetString() ?? "";
            if (File != null || size is < 1 or > Limit || hash.Length != 43 || name.Length > 200)
                Push("file-cancel", new { type = "file-cancel", id });
            else {
                File = new(id, SafeName(name), size, hash, "offered");
                Changed?.Invoke();
            }
            return;
        }
        if (File?.Id != id) return;
        switch (type)
        {
            case "file-cancel": CancelFile(false); return;
            case "file-accept" when File.Phase == "waiting": File = File with { Phase = "sending" }; break;
            case "file-done" when File.Phase == "checking" && message.GetProperty("hash").GetString() == File.Digest:
                File = File with { Phase = "done" };
                if (data != null) CryptographicOperations.ZeroMemory(data);
                data = null; break;
            case "file-part" when File.Phase == "receiving" && data != null:
                if (message.GetProperty("offset").GetInt32() != File.Position) throw new InvalidDataException();
                var part = XaipsCipher.Decode(message.GetProperty("data").GetString() ?? "");
                if (part.Length != Math.Min(Chunk, File.Size - File.Position)) throw new InvalidDataException();
                part.CopyTo(data, File.Position);
                File = File with { Position = File.Position + part.Length };
                if (File.Position == File.Size) {
                    if (File.Digest != XaipsCipher.Encode(SHA256.HashData(data))) throw new InvalidDataException();
                    File = File with { Phase = "received" };
                    Push("file-done", new { type = "file-done", id, hash = File.Digest });
                }
                break;
            default: throw new InvalidDataException();
        }
        Changed?.Invoke();
    }
    private async Task LeaveAsync()
    {
        if (ticket.Length == 0) return;
        var credentials = new { room = Room, ticket };
        ticket = ""; Room = "";
        try { await request("leave", credentials); } catch { /* idle expiry */ }
    }
    public void End(string note = "Сеанс завершён")
    {
        if (stop.IsCancellationRequested) return;
        stop.Cancel();
        Phase = "finished"; Note = note;
        cipher.Dispose(); CancelFile(false); packets.Clear();
        if(pair!=null)CryptographicOperations.ZeroMemory(pair);
        pair=null;
        _ = LeaveAsync();
        Changed?.Invoke();
    }
}
