using System.Security.Cryptography;
using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Storage.Pickers;
using Xass.Native.Services;

namespace Xass.Native;

public sealed partial class MainWindow
{
    private ExchangeSession? exchange;
    private readonly TextBox exchangeCode = new() { PlaceholderText = "XXXXX XXXXX", Header = "Код второго устройства", MaxLength = 13 };
    private readonly TextBox exchangeText = new() { PlaceholderText = "Сообщение", MaxLength = 4000 };
    private readonly TextBlock exchangeState = DLabel("", 22), exchangeHint = DLabel(""), exchangeNumber = DLabel("", 34);
    private readonly TextBlock exchangeFileName = DLabel(""), exchangeCaption = DLabel("");
    private readonly ProgressBar exchangeProgress = new() { Maximum = 1 };
    private readonly ListView exchangeLog = new() { SelectionMode = ListViewSelectionMode.None, MaxHeight = 270 };
    private FrameworkElement exchangeStart = null!, exchangeCompare = null!, exchangeLive = null!, exchangeFile = null!;
    private Button exchangeEnd = null!, exchangeTake = null!, exchangeSave = null!, exchangeOffer = null!;

    private static Border StudioCard(UIElement content) => new() {
        Style = (Style)Application.Current.Resources["XassCard"], Child = content
    };
    private Button StudioShortcut(string label, string tag) =>
        DButton(label, () => { SelectDesktopPage(tag); return Task.CompletedTask; });

    private void StudioSizeChanged(object sender, SizeChangedEventArgs args)
    {
        double width = args.NewSize.Width;
        if (width <= 0 || OverviewArtFrame is null) return;
        bool stacked = width < 670;
        Grid.SetRow(OverviewActions, stacked ? 1 : 0);
        Grid.SetColumn(OverviewActions, stacked ? 0 : 1);
        Grid.SetColumnSpan(OverviewActions, stacked ? 2 : 1);
        Grid.SetColumnSpan(OverviewHeading, stacked ? 2 : 1);
        OverviewActions.HorizontalAlignment = stacked ? HorizontalAlignment.Left : HorizontalAlignment.Right;
        StudioOverview.ColumnSpacing = stacked ? 0 : width < 880 ? 24 : 56;
        Grid.SetColumnSpan(OverviewDetails, stacked ? 2 : 1);
        Grid.SetColumn(OverviewArtFrame, stacked ? 0 : 1);
        Grid.SetColumnSpan(OverviewArtFrame, stacked ? 2 : 1);
        Grid.SetRow(OverviewArtFrame, stacked ? 1 : 0);
        OverviewArtFrame.HorizontalAlignment = stacked ? HorizontalAlignment.Center : HorizontalAlignment.Right;
        double side = stacked ? Math.Min(248, width) : Math.Min(444, Math.Floor(width * .40));
        if (OverviewArtFrame.Width != side) OverviewArtFrame.Width = OverviewArtFrame.Height = side;
        OverviewTrack.FontSize = Math.Clamp(width / 20, 28, 54);
        OverviewArtist.FontSize = stacked ? 18 : 23;
    }

    private void OpenOverviewDevice(object sender, RoutedEventArgs args) => SelectDesktopPage("device");

    private void OverviewExchangeClick(object sender, RoutedEventArgs args)
    {
        // Navigation only: no automatic pairing, file transfer or screen consent.
        OpenExchange(sender, args);
        exchangeHint.Text = sender is Button { Tag: "screen" }
            ? "Свяжите устройства, затем откройте панель показа. На втором устройстве нужно разрешить показ."
            : "Свяжите устройства, затем нажмите «Выбрать файл». Получатель подтвердит передачу.";
    }

    // One transport, one queue and one set of event handlers. Move the controls
    // between hosts without restarting playback or sending a service command.
    private void PlaceOverviewTransport(bool overview)
    {
        if (overview && OverviewTransportSlot.Child is null)
        {
            musicTransportCard.Child = null;
            OverviewTransportSlot.Child = musicTransport;
            Grid.SetRow(musicTransportControls, 0);
            Grid.SetColumn(musicTransportControls, 0);
            Grid.SetColumnSpan(musicTransportControls, 2);
            Grid.SetRow(musicTransportTimeline, 1);
            Grid.SetColumnSpan(musicTransportTimeline, 2);
            musicTransportControls.HorizontalAlignment = HorizontalAlignment.Left;
            musicTransportButtons.Spacing = 8;
            musicElapsed.FontSize = musicDuration.FontSize = 14;
        }
        else if (!overview && OverviewTransportSlot.Child is not null)
        {
            OverviewTransportSlot.Child = null;
            musicTransportCard.Child = musicTransport;
            Grid.SetRow(musicTransportTimeline, 0);
            musicTransportControls.HorizontalAlignment = HorizontalAlignment.Center;
            musicTransportButtons.Spacing = 3;
            musicElapsed.FontSize = musicDuration.FontSize = 11;
            // Restore the dock immediately if this page already has a measured
            // viewport. Its SizeChanged handler does the first layout otherwise.
            UpdateMusicLayout(new Windows.Foundation.Size(musicViewport.ActualWidth, musicViewport.ActualHeight));
        }
    }

    private void RefreshOverviewCover()
    {
        // Share the validated decoded source, never fetch a second image.
        var source = musicState is "playing" or "paused" or "ended" ? musicCover.Source : null;
        if (OverviewCover.Source != source) OverviewCover.Source = source;
        OverviewArtFallback.Visibility = source is null ? Visibility.Visible : Visibility.Collapsed;
    }

    private void RefreshOverviewPlayer()
    {
        bool track = musicState is "playing" or "paused" or "ended";
        OverviewKicker.Text = musicState switch
        {
            "playing" => "Сейчас играет",
            "paused" => "На паузе",
            "ended" => "Трек завершён",
            _ => "Музыка"
        };
        OverviewTrack.Text = track ? (string.IsNullOrWhiteSpace(musicTitle.Text) ? "Без названия" : musicTitle.Text)
            : musicState switch
            {
                "loading" => "Загрузка…",
                "unavailable" => "Плеер недоступен",
                "error" => "Ошибка воспроизведения",
                _ => "Ничего не играет"
            };
        OverviewArtist.Text = track ? musicArtist.Text : "";
        OverviewArtist.Visibility = string.IsNullOrWhiteSpace(OverviewArtist.Text) ? Visibility.Collapsed : Visibility.Visible;
        StudioMusicCaption.Visibility = OverviewLibrary.Visibility = track ? Visibility.Collapsed : Visibility.Visible;
        OverviewMusicError.Text = musicError.Text;
        OverviewMusicError.Visibility = musicError.Visibility;
        RefreshOverviewCover();
    }

    private void OpenExchange(object sender, RoutedEventArgs args) => SelectDesktopPage("exchange");
    private async Task StudioWebAsync(string view)
    {
        if (view is not ("link" or "models" or "inbox-settings")) return;
        var result = await DesktopRequestAsync("desktop_miniapp");
        if (!Uri.TryCreate(DValue(result, "url"), UriKind.Absolute, out var url) || url.Scheme != "https"
            || url.UserInfo.Length != 0 || url.AbsolutePath != "/miniapp.php")
            throw new InvalidOperationException("Проверьте HTTPS-адрес XASS в настройках подключения.");
        var target = new UriBuilder(url) { Query = "standalone=1&view=" + view, Fragment = "" };
        if (!await Windows.System.Launcher.LaunchUriAsync(target.Uri))
            throw new InvalidOperationException("Не удалось открыть приложение в браузере.");
    }

    private void BuildExchangePanel()
    {
        var page = AddDesktopPage("exchange", "Обмен", Symbol.Switch);
        exchangeState.FontWeight = exchangeNumber.FontWeight = Microsoft.UI.Text.FontWeights.SemiBold;
        exchangeNumber.IsTextSelectionEnabled = true;
        exchangeEnd = DButton("Завершить", () => { EndExchange(); return Task.CompletedTask; });
        exchangeSaved = StudioCard(DStack(
            DLabel("Знакомое устройство", 21),
            DLabel("На обоих устройствах откройте «Обмен» и нажмите «Подключиться без кода»."),
            DActions(DButton("Подключиться без кода",ReconnectExchangeAsync), DButton("Забыть устройство", ForgetExchangeAsync))));
        exchangeRemember = DButton("Запомнить устройство",RememberExchangeAsync);
        exchangeStart = StudioCard(DStack(
            DLabel("Новая пара", 21),
            DLabel("На одном устройстве создайте код, на другом введите его в «Обмене» того же аккаунта. Код действует две минуты. Код из раздела «Агенты» здесь не подходит."),
            DButton("Создать код", () => BeginExchangeAsync(null)), exchangeCode,
            DButton("Подключиться", () => BeginExchangeAsync(exchangeCode.Text))));
        exchangeCompare = DActions(
            DButton("Цифры совпадают", () => { exchange?.Confirm(); return Task.CompletedTask; }),
            DButton("Не совпадают", () => { EndExchange(); return Task.CompletedTask; }));
        page.Children.Add(StudioCard(DStack(exchangeState, exchangeHint, exchangeNumber, exchangeCompare, exchangeEnd)));
        page.Children.Add(exchangeSaved);
        page.Children.Add(exchangeStart);
        exchangeTake = DButton("Принять", () => { exchange?.AcceptFile(); return Task.CompletedTask; });
        exchangeSave = DButton("Сохранить как…", SaveExchangeAsync);
        exchangeOffer = DButton("Выбрать файл", OfferExchangeAsync);
        exchangeFile = DStack(exchangeFileName, exchangeCaption, exchangeProgress,
            DActions(exchangeTake, exchangeSave, DButton("Закрыть передачу", () => {
                exchange?.CancelFile(); return Task.CompletedTask;
            })));
        exchangeText.KeyDown += (_, e) => {
            if (e.Key == Windows.System.VirtualKey.Enter) { e.Handled = true; WriteExchange(); }
        };
        exchangeLive = StudioCard(DStack(exchangeFile, exchangeLog, exchangeText,
            DActions(DButton("Отправить", () => { WriteExchange(); return Task.CompletedTask; }), exchangeOffer,exchangeRemember)));
        page.Children.Add(exchangeLive);
        page.Children.Add(StudioCard(DStack(DLabel("Показ экрана", 21),
            stageNotice, stageHost,
            DActions(DButton("Остановить показ", () => { StopStage(true);stageNotice.Text="Показ остановлен.";return Task.CompletedTask; }),
                DButton("Открыть панель показа", () => {
                    if(exchange?.Phase=="live") _=StartStageAsync(exchange);
                    else stageNotice.Text="Сначала свяжите устройства.";
                    return Task.CompletedTask;
                }),
                DButton("В браузере ↗", () => StudioWebAsync("link"))))));
        page.Children.Add(DLabel("При выходе из раздела все сообщения и несохранённые файлы исчезнут."));
        DrawExchange();
    }

    private Task BeginExchangeAsync(string? code,byte[]? pair=null)
    {
        if (exchange is { Phase: not "finished" }) return Task.CompletedTask;
        if (closed || desktopQuitting || nativeUpdateCommitAuthorized)
            throw new InvalidOperationException("XASS завершает работу. Начните обмен после перезапуска.");
        if (!NativeRuntimeMode.AllowBackgroundServices)
            throw new InvalidOperationException("В изолированном режиме обмен недоступен.");
        var link = new ExchangeSession((op, packet) => DesktopHostRequestAsync(new {
            action = "host_link", operation = op, packet
        }));
        exchange = link;
        exchangeRemember.Visibility=pair==null?Visibility.Visible:Visibility.Collapsed;
        exchangeCode.Text = "";
        bool stageOpened=false;
        link.Changed = () => {
            if (closed || !ReferenceEquals(exchange,link))return;
            DrawExchange();
            if(link.Phase=="live" && !stageOpened) {
                stageOpened=true;
                _=StartStageAsync(link);
            }
            if(link.Phase=="finished")StopStage();
        };
        link.Screen=signal=>RelayStage(link,signal);
        link.Disconnected=()=>{
            if(exchange!=link)return;
            StopStage(true);
            stageNotice.Text="Связь прервалась. Для показа снова откройте панель.";
        };
        link.Message = (value, mine) => {
            if (closed || !ReferenceEquals(exchange, link)) return;
            if (!mine && !activeWindow) desktopTray?.NotifyExchange();
            var message = DLabel((mine ? "Вы   ·   " : "Устройство   ·   ") + value, 15);
            message.IsTextSelectionEnabled = true;
            message.MaxWidth = 640;
            exchangeLog.Items.Add(message);
            if (exchangeLog.Items.Count > 100) exchangeLog.Items.RemoveAt(0);
            exchangeLog.ScrollIntoView(message);
        };
        DrawExchange();
        _ = link.RunAsync(code,pair);
        return Task.CompletedTask;
    }

    private void EndExchange()
    {
        StopStage();
        exchange?.End();
        exchange = null;
        if (exchangeStart != null) DrawExchange();
        exchangeCode.Text = "";
    }

    private void WriteExchange()
    {
        if (exchange?.Write(exchangeText.Text) == true) exchangeText.Text = "";
    }

    private void DrawExchange()
    {
        static Visibility Show(bool ready) => ready ? Visibility.Visible : Visibility.Collapsed;
        string phase = exchange?.Phase ?? "finished";
        bool again=exchange?.Reconnecting==true;
        exchangeState.Text = phase switch {
            "waiting" when again => "Ждём знакомое устройство",
            "compare" when again => "Проверка защищённого сеанса",
            "starting" => "Подключаемся…", "waiting" => "Код подключения",
            "compare" => "Сверьте цифры", "live" => "Устройства связаны · XAIPS",
            _ => "Между вашими устройствами"
        };
        exchangeHint.Text = exchange?.Note is { Length: > 0 } note ? note : phase switch {
            "waiting" when again => "Нажмите «Подключиться без кода» на другом устройстве.",
            "waiting" => "Введите код на другом устройстве.",
            "compare" when exchange?.Accepted == true => "Дождитесь подтверждения на другом устройстве.",
            "compare" => "Подтвердите совпадение цифр на обоих экранах.",
            "live" => "Сообщения и файлы до 32 МБ. Ключи действуют до завершения обмена.",
            _ => "Сквозное шифрование · XAIPS/1"
        };
        exchangeNumber.Text = again ? "" : phase == "waiting" ? exchange!.Room.Insert(5, " ") :
            phase == "compare" ? exchange!.Verification : "";
        exchangeNumber.Visibility = Show(exchangeNumber.Text.Length > 0);
        exchangeCompare.Visibility = Show(phase == "compare" && exchange?.Accepted == false);
        exchangeEnd.Visibility = Show(phase != "finished");
        exchangeStart.Visibility = Show(phase == "finished");
        OverviewSavedPair.Visibility = exchangeSaved.Visibility = Show(phase=="finished" && !NativeRuntimeMode.IsTestMode && File.Exists(DevicePairPath));
        exchangeLive.Visibility = Show(phase == "live");
        if (phase == "finished") { exchangeText.Text = ""; exchangeLog.Items.Clear(); }
        var item = exchange?.File;
        exchangeFile.Visibility = Show(item != null);
        exchangeOffer.Visibility = Show(item == null);
        exchangeFileName.Text = item?.Name ?? "";
        if (item == null) return;
        exchangeCaption.Text = (item.Phase switch {
            "waiting" => "Ждём подтверждения", "offered" => "Входящий файл",
            "sending" => "Отправляем", "receiving" => "Получаем", "checking" => "Проверка у получателя",
            "received" => "Проверено · сохраните файл", "done" => "Доставлено и проверено", _ => ""
        }) + $"   ·   {item.Size:N0} байт";
        exchangeProgress.Value = (double)item.Position / item.Size;
        exchangeTake.Visibility = Show(item.Phase == "offered");
        exchangeSave.Visibility = Show(item.Phase == "received");
    }

    private async Task OfferExchangeAsync()
    {
        var link = exchange;
        if (link?.Phase != "live" || link.File != null) return;
        var picker = new FileOpenPicker();
        WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(this));
        picker.FileTypeFilter.Add("*");
        var file = await picker.PickSingleFileAsync();
        if (file == null || !ReferenceEquals(exchange, link)) return;
        await using var input = await file.OpenStreamForReadAsync();
        if (input.Length is < 1 or > ExchangeSession.Limit)
            throw new InvalidOperationException("Выберите непустой файл до 32 МБ.");
        byte[] bytes = new byte[checked((int)input.Length)];
        await input.ReadExactlyAsync(bytes, lifetime.Token);
        if (!ReferenceEquals(exchange, link)) { CryptographicOperations.ZeroMemory(bytes); return; }
        link.Offer(file.Name, bytes);
    }

    private async Task SaveExchangeAsync()
    {
        var link = exchange;
        if (link?.File is not { Phase: "received" } item) return;
        var picker = new FolderPicker();
        WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(this));
        picker.FileTypeFilter.Add("*");
        var folder = await picker.PickSingleFolderAsync();
        if (folder == null || !ReferenceEquals(exchange, link)) return;
        byte[] bytes = link.CopyDownload(item.Id);
        try {
            // Never replace an existing file or execute an incoming attachment.
            string ext = Path.GetExtension(item.Name).ToLowerInvariant();
            bool safe = ext is ".png" or ".jpg" or ".jpeg" or ".webp" or ".gif" or ".pdf" or ".txt" or ".mp3"
                or ".mp4" or ".zip" or ".flac" or ".m4a" or ".wav" or ".mov" or ".docx" or ".xlsx" or ".heic";
            string name = safe ? item.Name : item.Name + ".bin";
            var file = await folder.CreateFileAsync(name, Windows.Storage.CreationCollisionOption.GenerateUniqueName);
            await Windows.Storage.FileIO.WriteBytesAsync(file, bytes);
            if (link.File?.Id == item.Id) link.CancelFile();
            DesktopNotice("Сохранено: " + file.Name + (safe ? "" : " · добавлено безопасное расширение .bin"));
        } finally { CryptographicOperations.ZeroMemory(bytes); }
    }
}
