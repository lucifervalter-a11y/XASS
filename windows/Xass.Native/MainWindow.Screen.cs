using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.Web.WebView2.Core;
using System.Text.Json;
using Xass.Native.Services;

namespace Xass.Native;

public sealed partial class MainWindow
{
    // One embedded, packaged WebRTC surface. The UI only sees validated
    // signalling for this foreground link; no shell API, file or server token.
    private const string StageOrigin = "https://stage.xass.invalid/index.html";
    private WebView2? stageView;
    private readonly Grid stageHost = new() { Visibility=Visibility.Collapsed };
    private readonly TextBlock stageNotice = DLabel("Устройства должны быть в одной сети. Начните сеанс для показа.",14);
    private readonly Queue<JsonElement> stagePending=new();
    private bool stageReady, stageStarting, stageFailed;
    private string? stageId;

    private void StageSize(bool large)
    {
        if(stageView!=null)stageView.Height=large?Math.Clamp(RootGrid.ActualHeight*.54,250,600):118;
    }

    private void StopStage(bool notify=false)
    {
        var view=stageView;
        stageView=null;
        if(notify && stageId!=null && exchange?.Phase=="live")
        {
            try { exchange.Signal(JsonSerializer.SerializeToElement(new { type="screen-end", id=stageId })); }
            catch(Exception) { /* local capture always ends regardless of network */ }
        }
        stageId=null;
        stagePending.Clear();
        stageReady=stageStarting=false;
        stageHost.Visibility=Visibility.Collapsed;
        if(view!=null)
        {
            stageHost.Children.Remove(view);
            view.Close();
        }
    }

    private void RelayStage(ExchangeSession link, JsonElement signal)
    {
        if (closed || exchange!=link || link.Phase!="live")return;
        string? kind=signal.GetProperty("type").GetString();
        string? id=signal.GetProperty("id").GetString();
        if (stageFailed || desktopPage!="exchange" || !AppWindow.IsVisible)
        {
            if(kind is "screen-invite" or "screen-request")
                link.Signal(JsonSerializer.SerializeToElement(new { type="screen-end",id }));
            return;
        }
        if(kind=="screen-invite" && stageId is null)stageId=id;
        if(kind=="screen-end" && id==stageId)stageId=null;
        if(stageReady && stageView?.CoreWebView2 is { } web)
        {
            web.PostWebMessageAsJson(signal.GetRawText());
            return;
        }
        if(stagePending.Count<6)stagePending.Enqueue(signal.Clone());
        if(!stageStarting)_=StartStageAsync(link);
    }

    private async Task StartStageAsync(ExchangeSession link)
    {
        if(stageStarting || stageView!=null || closed || link.Phase!="live" || exchange!=link)return;
        stageStarting=true;stageFailed=false;
        WebView2? view=null;
        try
        {
            string root=Path.Combine(AppContext.BaseDirectory,"Screen");
            if(!new[]{"index.html","stage.js","miniapp-screen.js","miniapp-xaips.js"}.All(f=>File.Exists(Path.Combine(root,f))))
                throw new IOException();
            view=stageView=new WebView2{HorizontalAlignment=HorizontalAlignment.Stretch,Height=118};
            stageHost.Visibility=Visibility.Visible;
            stageHost.Children.Add(view);
            var userData=Path.Combine(NativeRuntimeMode.PreferencesRoot,"VideoStage");
            var env=await CoreWebView2Environment.CreateWithOptionsAsync(null,userData,null);
            if(stageView!=view || exchange!=link || closed)return;
            await view.EnsureCoreWebView2Async(env);
            if(stageView!=view || exchange!=link || closed)return;
            var web=view.CoreWebView2;
            web.Settings.AreHostObjectsAllowed=false;
            web.Settings.AreDefaultContextMenusEnabled=false;
            web.Settings.AreDevToolsEnabled=false;
            web.Settings.IsStatusBarEnabled=false;
            web.Settings.IsWebMessageEnabled=true;
            web.SetVirtualHostNameToFolderMapping("stage.xass.invalid",root,CoreWebView2HostResourceAccessKind.Deny);
            web.NavigationStarting+=(_,args)=>{if(args.Uri!=StageOrigin)args.Cancel=true;};
            web.NewWindowRequested+=(_,args)=>args.Handled=true;
            web.PermissionRequested+=(_,args)=>args.State=CoreWebView2PermissionState.Deny;
            web.DownloadStarting+=(_,args)=>args.Cancel=true;
            web.WebMessageReceived+=(_,args)=>{
                if (args.Source!=StageOrigin || view!=stageView || closed || exchange!=link || link.Phase!="live")return;
                try
                {
                    if(args.WebMessageAsJson.Length>49000)throw new InvalidDataException();
                    using var parsed=JsonDocument.Parse(args.WebMessageAsJson);
                    var root=parsed.RootElement;
                    if(root.TryGetProperty("view",out var flag)){
                        switch(flag.GetString())
                        {
                            case "ready":
                                stageStarting=false;stageReady=true;
                                stageNotice.Text="Только видео. Выберите окно для показа или запросите просмотр.";
                                while(stagePending.TryDequeue(out var pending))web.PostWebMessageAsJson(pending.GetRawText());
                                break;
                            case "expanded":StageSize(true); break;
                            case "idle":StageSize(false); break;
                        }
                    }
                    else if(root.TryGetProperty("signal",out var signal)){
                        if(!link.Signal(signal))throw new InvalidOperationException();
                        var kind=signal.GetProperty("type").GetString();
                        var id=signal.GetProperty("id").GetString();
                        if(kind=="screen-invite")stageId=id;
                        else if(kind=="screen-end" && id==stageId)stageId=null;
                    }
                }
                catch(Exception){DispatcherQueue.TryEnqueue(()=>{if(view==stageView)StageError();});}
            };
            web.ProcessFailed+=(_,_)=>DispatcherQueue.TryEnqueue(()=>{if(view==stageView)StageError();});
            web.Navigate(StageOrigin);
            await Task.Delay(TimeSpan.FromSeconds(25),lifetime.Token);
            if(view==stageView && !stageReady && !closed)StageError();
        }
        catch(Exception){if(!closed && stageView==view)StageError();}
    }

    private void StageError()
    {
        StopStage(true);
        stageFailed=true;
        stageNotice.Text="Показ недоступен. Проверьте обновления XASS и Microsoft Edge WebView2 или откройте веб-сеанс на обоих устройствах.";
    }
}
