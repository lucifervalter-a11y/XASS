using System.Security.Cryptography;
using System.Text;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Security.Cryptography;
using Windows.Security.Cryptography.DataProtection;
using Xass.Native.Services;

namespace Xass.Native;

public sealed partial class MainWindow
{
    private Button exchangeRemember = null!;
    private FrameworkElement exchangeSaved = null!;
    private string DevicePairPath
    {
        get
        {
            var data=string.IsNullOrWhiteSpace(client.DataPath)?NativeRuntimeMode.DataRoot:client.DataPath;
            string scope=Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(Path.GetFullPath(data).ToUpperInvariant())));
            return Path.Combine(NativeRuntimeMode.PreferencesRoot,"known-device-"+scope[..20]+".protected");
        }
    }

    private async Task RememberExchangeAsync()
    {
        var link=exchange;
        if(link?.Phase!="live" || link.Reconnecting) return;
        if(!await DesktopConfirmAsync("Запомнить это устройство?",
            "Эта пара заменит предыдущую в текущем профиле Windows. Сохраните её и на втором устройстве. Для показа экрана по-прежнему понадобится разрешение.",
            "Запомнить"))return;
        if(link!=exchange || link.Phase!="live")return;
        byte[] raw=link.PairForLocalStorage();
        try
        {
            var protector=new DataProtectionProvider("LOCAL=user");
            var buffer=await protector.ProtectAsync(CryptographicBuffer.CreateFromByteArray(raw));
            if(link!=exchange || link.Phase!="live")return;
            CryptographicBuffer.CopyToByteArray(buffer,out byte[] encrypted);
            Directory.CreateDirectory(NativeRuntimeMode.PreferencesRoot);
            string file=DevicePairPath;
            var stage=file+"."+Guid.NewGuid().ToString("N");
            try
            {
                using(var output=new FileStream(stage, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {output.Write(encrypted);output.Flush(true);}
                File.Move(stage,file,true);
            }
            finally{if(File.Exists(stage))File.Delete(stage);}
            exchangeRemember.Visibility=Visibility.Collapsed;
            exchangeHint.Text="Сохранено на ПК. Нажмите «Запомнить» на втором устройстве.";
        }
        finally{CryptographicOperations.ZeroMemory(raw);}
    }

    private async Task ReconnectExchangeAsync()
    {
        string file=DevicePairPath;
        var info=new FileInfo(file);
        if(!info.Exists || info.Length is < 32 or > 4096 || (info.Attributes & FileAttributes.ReparsePoint)!=0)
            throw new InvalidOperationException("Сохранённая пара недоступна. Введите новый код.");
        var input=CryptographicBuffer.CreateFromByteArray(File.ReadAllBytes(file));
        var clear=await new DataProtectionProvider().UnprotectAsync(input);
        CryptographicBuffer.CopyToByteArray(clear,out byte[] raw);
        try
        {
            if(raw.Length!=32 || closed || desktopPage!="exchange" || DevicePairPath!=file)return;
            await BeginExchangeAsync(null,raw);
        }
        finally{CryptographicOperations.ZeroMemory(raw);}
    }

    private async Task ForgetExchangeAsync()
    {
        if(!await DesktopConfirmAsync("Забыть устройство?", "При следующем подключении нужна будет сверка по новому коду.","Забыть"))return;
        File.Delete(DevicePairPath);
        EndExchange();
    }
}
