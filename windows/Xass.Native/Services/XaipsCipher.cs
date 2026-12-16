using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace Xass.Native.Services;

public sealed class XaipsCipher : IDisposable
{
    private ECDiffieHellman? secret;
    private byte[]? transmit, receive, remembered;
    private string context = "", outbound = "", inbound = "";
    private uint sent;
    public uint Received { get; private set; }
    public string Key { get; }
    public string Verification { get; private set; } = "";
    public string Peer { get; private set; } = "";
    private const string Prefix = "XASS/XAIPS/1";

    public static string Encode(byte[] bytes) => Convert.ToBase64String(bytes).TrimEnd('=').Replace('+','-').Replace('/','_');
    public static byte[] Decode(string value)
    {
        var src = value.Replace('-', '+').Replace('_', '/');
        var bytes = Convert.FromBase64String(src.PadRight((src.Length + 3) / 4 * 4, '='));
        if (value.Length == 0 || Encode(bytes) != value) throw new InvalidDataException();
        return bytes;
    }

    public XaipsCipher() : this(ECDiffieHellman.Create(ECCurve.NamedCurves.nistP256)) { }
    internal XaipsCipher(ECDiffieHellman identity)
    {
        secret = identity;
        var point = identity.ExportParameters(false).Q;
        Key = Encode([4, ..point.X!, ..point.Y!]);
    }

    public void Pair(string room, string peer, bool creator)
    {
        if (secret == null || peer == Key || peer.Length != 87 || room.Length != 10 ||
            room.Any(c => !"23456789ABCDEFGHJKLMNPQRSTUVWXYZ".Contains(c))) throw new InvalidDataException();
        byte[] raw = Decode(peer);
        if (raw.Length != 65 || raw[0] != 4) throw new InvalidDataException();
        using var remote = ECDiffieHellman.Create(new ECParameters {
            Curve = ECCurve.NamedCurves.nistP256, Q = new ECPoint { X = raw[1..33], Y = raw[33..] }
        });
        var shared = secret.DeriveRawSecretAgreement(remote.PublicKey);
        secret.Dispose(); secret = null;
        try
        {
            Peer = peer;
            context = $"{Prefix}|{room}|" + (creator ? $"{Key}|{peer}" : $"{peer}|{Key}");
            byte[] salt = SHA256.HashData(Encoding.UTF8.GetBytes(context));
            byte[] Expand(string label, int size = 32) => HKDF.DeriveKey(HashAlgorithmName.SHA256,
                shared, size, salt, Encoding.UTF8.GetBytes(Prefix + "/" + label));
            outbound = creator ? "A>B" : "B>A";
            inbound = creator ? "B>A" : "A>B";
            transmit = Expand("data/" + outbound);
            receive = Expand("data/" + inbound);
            remembered = Expand("local-pair-v1");
            uint digits = BinaryPrimitives.ReadUInt32BigEndian(Expand("compare", 4)) % 100000000;
            Verification = digits.ToString("D8", System.Globalization.CultureInfo.InvariantCulture).Insert(4, " ");
        }
        finally { CryptographicOperations.ZeroMemory(shared); }
    }

    internal byte[] LocalPair() => remembered?.ToArray() ?? throw new InvalidOperationException();
    public static string Rendezvous(byte[] pair)
    {
        if (pair.Length != 32) throw new InvalidDataException();
        return Encode(HMACSHA256.HashData(pair,Encoding.UTF8.GetBytes(Prefix+"/meeting-v1")));
    }
    internal string Prove(byte[] pair, bool remote=false)
    {
        if (pair.Length!=32 || remembered==null) throw new InvalidDataException();
        var binding=Encoding.UTF8.GetBytes($"{context}|resume-v1|{(remote?inbound:outbound)}");
        return Encode(HMACSHA256.HashData(pair,binding));
    }
    internal bool Authenticated(byte[] pair,string proof)
        => proof.Length==43 && CryptographicOperations.FixedTimeEquals(
            Encoding.ASCII.GetBytes(Prove(pair,true)),Encoding.ASCII.GetBytes(proof));

    private static byte[] Nonce(uint seq)
    {
        var data = new byte[12];
        BinaryPrimitives.WriteUInt32BigEndian(data.AsSpan(8), seq);
        return data;
    }
    private byte[] Aad(string direction, uint seq) => Encoding.UTF8.GetBytes(FormattableString.Invariant($"{context}|{direction}|{seq}"));
    public (uint Sequence, string Box) Seal(object message)
    {
        var plain = JsonSerializer.SerializeToUtf8Bytes(message);
        try
        {
            if (plain.Length > 71424 || transmit == null || sent == uint.MaxValue) throw new InvalidDataException();
            using var aes = new AesGcm(transmit, 16);
            var bytes = new byte[plain.Length + 16];
            sent++;
            aes.Encrypt(Nonce(sent), plain, bytes.AsSpan(0, plain.Length), bytes.AsSpan(plain.Length), Aad(outbound, sent));
            return (sent, Encode(bytes));
        }
        finally { CryptographicOperations.ZeroMemory(plain); }
    }
    public JsonElement Open(uint seq, string box)
    {
        if (receive == null || seq == 0 || seq != Received + 1 || box.Length > 98304) throw new InvalidDataException();
        var bytes = Decode(box);
        if (bytes.Length <= 16) throw new InvalidDataException();
        using var aes = new AesGcm(receive, 16);
        var plain = new byte[bytes.Length - 16];
        try
        {
            aes.Decrypt(Nonce(seq), bytes.AsSpan(0, plain.Length), bytes.AsSpan(plain.Length), plain, Aad(inbound, seq));
            var result = JsonSerializer.Deserialize<JsonElement>(plain);
            Received = seq;
            return result;
        }
        finally { CryptographicOperations.ZeroMemory(plain); }
    }
    public void Dispose()
    {
        secret?.Dispose(); secret = null;
        if (transmit != null) CryptographicOperations.ZeroMemory(transmit);
        if (receive != null) CryptographicOperations.ZeroMemory(receive);
        if (remembered != null) CryptographicOperations.ZeroMemory(remembered);
        remembered = transmit = receive = null;
    }
}
