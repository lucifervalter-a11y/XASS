using Xass.Native.Services;
using System.Security.Cryptography;
using System.Text.Json;
using System.Net.Http.Json;

const string code = "ABCDE23456";
void Must(bool x) { if (!x) throw new Exception("XAIPS vector mismatch"); }
ECDiffieHellman TestKey(byte n)
{
    var secret = new byte[32]; secret[31] = n;
    return ECDiffieHellman.Create(new ECParameters { Curve = ECCurve.NamedCurves.nistP256, D = secret });
}
using var first = new XaipsCipher(TestKey(1));
using var second = new XaipsCipher(TestKey(2));
first.Pair(code, second.Key, true);
second.Pair(code, first.Key, false);
Must(first.Verification == "8126 6807" && first.Verification == second.Verification);
var local=first.LocalPair();
Must(local.SequenceEqual(second.LocalPair()));
Must(XaipsCipher.Rendezvous(local).Length==43);
Must(second.Authenticated(local,first.Prove(local)));
Must(!first.Authenticated(local,first.Prove(local)));
Must(!second.Authenticated(new byte[32],first.Prove(local)));
using(var different=new XaipsCipher(TestKey(2)))
{
    different.Pair("ABCDE23457",first.Key,false);
    Must(!different.Authenticated(local,first.Prove(local)));
}
var packet = first.Seal(new { type = "verified" });
Must(packet.Box == "jKYcmKPWOYojhlG3ZvPOs68YubX_KcRipJgwUaDziZj4o7E");
try { first.Open(1, packet.Box); Must(false); } catch (CryptographicException) { }
Must(second.Open(1, packet.Box).GetProperty("type").GetString() == "verified");
try { second.Open(1, packet.Box); Must(false); } catch (InvalidDataException) { }
var reply = second.Seal(new { type = "text", value = "Привет!" });
Must(first.Open(reply.Sequence, reply.Box).GetProperty("value").GetString() == "Привет!");
Console.WriteLine("XAIPS/1 fixed vector, reflection, replay and reverse reply OK");

if (args.Length != 1) return;
int port = int.Parse(args[0]);
using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false }) {
    BaseAddress = new Uri($"http://127.0.0.1:{port}/api/mini/link/")
};
async Task<JsonElement> Request(string operation, object packet)
{
    using var response = await http.PostAsJsonAsync(operation, packet);
    response.EnsureSuccessStatusCode();
    var obj = await response.Content.ReadFromJsonAsync<Dictionary<string, JsonElement>>() ?? throw new Exception();
    obj["status"] = JsonSerializer.SerializeToElement(200);
    return JsonSerializer.SerializeToElement(obj);
}
var active = new ExchangeSession(Request);
byte[]? saved = null;
bool gaveCode = false, gotText = false, gotFile = false, done = false;
var content = Enumerable.Range(0, 149823).Select(i => (byte)(i % 239)).ToArray();
active.Changed = () => {
    if(active.Phase=="live")saved??=active.PairForLocalStorage();
    if (active.Phase == "waiting" && !gaveCode) {
        gaveCode = true;
        Console.WriteLine("ROOM " + active.Room);
    }
    if (active.Phase == "compare" && !active.Accepted) {
        Console.WriteLine("SAS " + active.Verification);
        Must(Console.ReadLine() == active.Verification);
        active.Confirm();
    }
    if (active.File?.Phase == "offered") active.AcceptFile();
    if (active.File?.Phase == "received") {
        Must(active.CopyDownload(active.File.Id).SequenceEqual(content));
        gotFile = true;
        active.CancelFile();
        active.Offer("reply.bin", content.ToArray());
    }
    if (active.File?.Phase == "done" && !done) {
        done = true;
        Must(active.Write("Готово"));
    }
};
active.Message = (msg, outgoing) => { if (!outgoing && msg == "Проверка") gotText = true; };
await active.RunAsync(null).WaitAsync(TimeSpan.FromSeconds(35));
Must(gaveCode && gotText && gotFile && done);
Console.WriteLine("XAIPS/1 independent clients and both file directions OK");
Must(saved!=null);
var again = new ExchangeSession(Request);
bool rejoined=false;
again.Message=(msg,mine)=>{
    if(!mine && msg=="Без кода") {rejoined=true;Must(again.Write("Известная пара"));}
};
Console.WriteLine("PAIR");
await again.RunAsync(null,saved).WaitAsync(TimeSpan.FromSeconds(15));
Must(rejoined);
Console.WriteLine("Remembered two-device session with fresh keys OK");
