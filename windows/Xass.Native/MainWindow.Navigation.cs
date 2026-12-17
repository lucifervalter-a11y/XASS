using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Animation;
using Microsoft.UI.Xaml.Media.Imaging;
using Xass.Native.Services;

namespace Xass.Native;

public sealed partial class MainWindow
{
    private readonly Dictionary<string,NavigationViewItem> destinations = new();
    private readonly Dictionary<string,NavigationViewItem> groups = new();

    private void OrganizeNavigation()
    {
        foreach (var item in Navigation.MenuItems.OfType<NavigationViewItem>().ToArray())
        {
            if (item.Tag is string id) destinations.Add(id,item);
        }
        // Keep the active overview attached so initial selection doesn't
        // change while the sidebar is regrouped.
        foreach (var pair in destinations)
            if (pair.Key!="overview") Navigation.MenuItems.Remove(pair.Value);

        foreach (string key in new[]{"music","exchange","archive"}) Navigation.MenuItems.Add(destinations[key]);
        void Group(string title,Symbol icon,bool footer,params string[] children)
        {
            var group=new NavigationViewItem {Content=title,Icon=new SymbolIcon(icon), SelectsOnInvoked=false};
            foreach(var key in children)
            {
                if(!destinations.TryGetValue(key,out var item)) continue;
                groups.Add(key,group);
                group.MenuItems.Add(item);
            }
            if(footer)Navigation.FooterMenuItems.Add(group);
            else Navigation.MenuItems.Add(group);
        }
        Group("Инструменты",Symbol.More,false,"device","files","curation","assistant","xass-ai","commands","journal");
        Group("Настройки",Symbol.Setting,true,"connection","appearance","settings","updates");
        if(destinations.TryGetValue("settings",out var options))options.Content="Параметры агента";
        foreach(var entry in destinations.Where(pair=>pair.Key!="overview"&&!groups.ContainsKey(pair.Key)
             &&!Navigation.MenuItems.Contains(pair.Value))) Navigation.MenuItems.Add(entry.Value);

        try
        {
            string images=Path.Combine(AppContext.BaseDirectory,"assets");
            string icon=Path.Combine(images,"xass.ico");
            if(File.Exists(icon))AppWindow.SetIcon(icon);
            string image=Path.Combine(images,"xass-icon.png");
            if(File.Exists(image))BrandMark.Source=new BitmapImage(new Uri(image));
        }
        catch(Exception) { /* Keep native window and labelled navigation usable if assets are missing. */ }
    }

    private void SelectDesktopPage(string tag)
    {
        var item = destinations.GetValueOrDefault(tag) ??
            Navigation.MenuItems.OfType<NavigationViewItem>().FirstOrDefault(n => n.Tag?.ToString() == tag);
        if (item is null) return;

        // Only a docked, open pane can reveal the group inline. In compact
        // mode expanding its parent opens a popup on top of the new page.
        bool inline = Navigation.DisplayMode == NavigationViewDisplayMode.Expanded && Navigation.IsPaneOpen;
        if (groups.TryGetValue(tag, out var group)) group.IsExpanded = inline;
        Navigation.SelectedItem = item;
        if (!inline && Navigation.IsPaneOpen) Navigation.IsPaneOpen = false;
    }
    private void AnimatePage()
    {
        if(!PageLayout.IsLoaded || !new Windows.UI.ViewManagement.UISettings().AnimationsEnabled) return;
        var fade=new DoubleAnimation { From=.74, To=1, Duration=TimeSpan.FromMilliseconds(165),
            EasingFunction=new QuadraticEase{EasingMode=EasingMode.EaseOut} };
        Storyboard.SetTarget(fade,PageLayout);
        Storyboard.SetTargetProperty(fade,"Opacity");
        var transition=new Storyboard();
        transition.Children.Add(fade);
        transition.Begin();
    }
}
