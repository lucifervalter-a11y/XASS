using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Xass.Native.Services;

namespace Xass.Native;

public sealed partial class MainWindow
{
    private readonly TextBox localFilter = new() { PlaceholderText = "Поиск на этом ПК", MaxLength = 100 };
    private readonly TextBlock libraryNote = new() { Opacity = .8, FontSize = 12, TextWrapping = TextWrapping.Wrap };
    private Button libraryRestore = null!, libraryScan = null!;
    private bool libraryScanning, libraryRestoring;
    private List<MusicQueueRow> queuedMusic = new();
    private LocalCollection? collection;
    private DateTime libraryDue;

    private UIElement LocalSearchBar()
    {
        var grid = new Grid { ColumnSpacing = 6, RowSpacing = 4 };
        grid.RowDefinitions.Add(new RowDefinition { Height=GridLength.Auto });
        grid.RowDefinitions.Add(new RowDefinition { Height=GridLength.Auto });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(1,GridUnitType.Star) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width=GridLength.Auto });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width=GridLength.Auto });
        libraryScan=MusicButton("↻",async(_,_)=>await RefreshCollectionAsync(true));
        libraryRestore=MusicButton("Из XASS",async(_,_)=>await RestoreMusicAsync());
        libraryRestore.Visibility=Visibility.Collapsed;
        ToolTipService.SetToolTip(libraryRestore, "Восстановить музыку из локальной копии XASS");
        AutomationProperties.SetName(libraryRestore,"Восстановить музыку из локальной копии XASS");
        AutomationProperties.SetName(libraryScan,"Обновить папку «Музыка»");
        AutomationProperties.SetName(localFilter, "Поиск по локальной медиатеке");
        ToolTipService.SetToolTip(libraryScan, "Обновить папку «Музыка»");
        localFilter.TextChanged+=(_,_)=>ApplyLocalFilter();
        localFilter.KeyDown+=async(_,e)=>{
            if (e.Key==Windows.System.VirtualKey.Enter) { e.Handled=true;await PlayLocalSelectionAsync(); }
        };
        Grid.SetColumn(libraryScan,1);Grid.SetColumn(libraryRestore,2);
        Grid.SetRow(libraryNote,1);Grid.SetColumnSpan(libraryNote,3);
        foreach (var e in new UIElement[]{localFilter,libraryScan,libraryRestore,libraryNote})grid.Children.Add(e);
        musicCaption=libraryNote;
        return grid;
    }

    private async Task RefreshCollectionAsync(bool force=false)
    {
        if (closed || libraryScanning || libraryRestoring || (!force && DateTime.UtcNow<libraryDue)) return;
        libraryScanning=true;libraryScan.IsEnabled=libraryRestore.IsEnabled=false;
        libraryNote.Text="Ищем музыку на этом ПК…";
        try
        {
            string root=NativeRuntimeMode.DataRoot;
            var music=NativeRuntimeMode.IsTestMode ? "" : Environment.GetFolderPath(Environment.SpecialFolder.MyMusic);
            var token=lifetime.Token;
            var found=await Task.Run(()=>LocalMusicLibrary.Discover(music,root,token),token);
            if(closed)return;
            collection=found;
            libraryDue=DateTime.UtcNow.AddMinutes(2);
            libraryRestore.Visibility=found.Backups>0?Visibility.Visible:Visibility.Collapsed;
            ApplyLocalFilter();
            if(!musicSourceChosen && found.Paths.Count>0)musicSource.SelectedIndex=0;
        }
        catch(OperationCanceledException){}
        catch(Exception){if(!closed)libraryNote.Text="Не удалось открыть «Музыку». Файлы можно добавить вручную.";}
        finally
        {
            libraryScanning=false;
            if(!closed)libraryScan.IsEnabled=libraryRestore.IsEnabled=true;
        }
    }

    private async Task RestoreMusicAsync()
    {
        if (closed || libraryScanning || collection is null || collection.Backups==0) return;
        try
        {
            if(!await DesktopConfirmAsync("Восстановить музыку с ПК?",
                $"Копий в хранилище XASS: {collection.Backups}. Они могут относиться к прежним привязкам этого профиля Windows. Проверенные треки будут скопированы в локальную медиатеку XASS. На сервер ничего не отправится.",
                "Восстановить на ПК")) return;
            libraryRestoring=true;
            var token=lifetime.Token;
            libraryScan.IsEnabled=libraryRestore.IsEnabled=false;
            libraryNote.Text="Проверяем файлы…";
            var result=await Task.Run(()=>LocalMusicLibrary.RestoreAsync(NativeRuntimeMode.DataRoot,token),token);
            if (closed) return;
            libraryRestoring=false;
            localFilter.Text="";
            await RefreshCollectionAsync(true);
            if(!closed) libraryNote.Text=$"Добавлено: {result.Added} · Не прошли проверку: {result.Skipped}. Имеющиеся файлы сохранены.";
        }
        catch(OperationCanceledException){}
        catch(Exception){if(!closed)libraryNote.Text="Не удалось восстановить все файлы. Проверьте доступ и место на диске.";}
        finally{libraryRestoring=false;if(!closed)libraryScan.IsEnabled=libraryRestore.IsEnabled=true;}
    }

    private void ApplyLocalFilter()
    {
        string? selected=(musicQueue.SelectedItem as MusicQueueRow)?.Path;
        var seen=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var list=new List<MusicQueueRow>();
        string text=localFilter.Text.Trim();
        foreach(var row in queuedMusic.Where(x=>x.Exists))
            if(seen.Add(row.Path) && row.Title.Contains(text,StringComparison.CurrentCultureIgnoreCase))list.Add(row);
        if(collection is not null)foreach(string path in collection.Paths)
        {
            if(!seen.Add(path))continue;
            string title=Path.GetFileNameWithoutExtension(path);
            if(title.Contains(text,StringComparison.CurrentCultureIgnoreCase))list.Add(new MusicQueueRow(-1,path,title,true));
        }
        musicQueue.ItemsSource=list;
        musicQueue.SelectedItem=list.Find(r=>StringComparer.OrdinalIgnoreCase.Equals(r.Path,selected))??list.FirstOrDefault();
        musicQueueEmpty.Text=text.Length>0?"Совпадений нет. Измените запрос.":
            "В папке «Музыка» нет MP3, WAV, FLAC или OGG. Выберите файл или откройте «Сервер».";
        libraryNote.Text=(collection?.Limited==true?"Показана часть папки · ":"")+
            (text.Length>0?$"Найдено: {list.Count} из {seen.Count}":$"На ПК: {seen.Count} · Без загрузки на сервер")+
            (collection?.Unavailable>0?$" · Недоступно: {collection.Unavailable}":"");
        if(musicState is not ("playing" or "paused")) StudioMusicCaption.Text=seen.Count==0?"Моя медиатека":$"На этом ПК · {seen.Count}";
        UpdateDesktopMusicControls();
    }
}
