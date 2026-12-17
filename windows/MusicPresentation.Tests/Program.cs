using Xass.Native.Services;

int checks = 0;
void Require(bool condition, string label) { checks++; if (!condition) throw new InvalidOperationException(label); }
// Default window at 125% with and without the isolation/connection warning.
foreach (double height in new[] { 410d, 460d })
{
    var window = MusicViewport.Measure(785, height);
    Require(window.Split && window.InlineControls, "default window keeps the catalogue beside artwork");
    Require(window.Cover + window.FrameInset + 94 + 82 < height, "cover fits above metadata and controls");
}
foreach (var (w,h) in new[] { (340,475),(460,510),(515,426),(690,460),(700,350),(1000,701),(1800,1020) })
{
    var mode = MusicViewport.Measure(w,h);
    double dock = mode.InlineControls ? 82 : 130;
    double metadata = mode.Split || !mode.ShowHero ? 0 : Math.Max(86, mode.Cover + mode.FrameInset);
    Require(h - dock - metadata >= 240, $"room for header, tabs and scrollable queue at {w}x{h}");
    Require(mode.Cover + mode.FrameInset < w * .42, "artwork never covers controls");
}
Require(MusicViewport.PreferCatalog(false,0,1,""),"server music is visible on first use");
Require(!MusicViewport.PreferCatalog(true,0,1,""),"late server result cannot override source choice");
Require(!MusicViewport.PreferCatalog(false,2,1,""),"opening local files wins the catalogue race");
Require(!MusicViewport.PreferCatalog(false,0,0,""),"no switch for an empty library");
Require(!MusicViewport.PreferCatalog(false,0,1,"custom"),"search refresh leaves source alone");
foreach(var bytes in new[] { Array.Empty<byte>(), new byte[3], new byte[256*256*4+4], new byte[] {1,2,3,0} })
    Require(CoverPalette.FromBgra(bytes) is null,"empty, malformed, oversized or transparent pixels produce no palette");
var palette = CoverPalette.FromBgra(new byte[] { 20,40,240,255, 22,42,242,255, 230,160,20,255, 0,255,0,20 });
Require(palette == new CoverPalette(0xF12915,0x14A0E6),"dominant opaque BGRA average plus distinct secondary");
Require(CoverPalette.FromBgra(new byte[] {10,20,30,255}) == new CoverPalette(0x1E140A,0x1E140A),"single-color artwork fallback");
Require(CoverPalette.Blend(0xFFFFFF,0x000000,-1)==0,"negative strength clamped");
Require(CoverPalette.Blend(0xFFFFFF,0x000000,2)==0xFFFFFF,"excess strength clamped");
Require(CoverPalette.Blend(0xFF0000,0x0000FF,.5)==0x800080,"channel blend");
var history = new MusicSessionHistory(); var now = DateTimeOffset.Parse("2026-10-07T20:00:00Z");
foreach(var state in new[] {"idle","loading","paused","ended","error","unavailable"})
    Require(!history.Observe(state,"a","Track","Artist",now),"only observed playback enters history");
Require(!history.Observe("playing","","Track","Artist",now),"requires identity");
Require(!history.Observe("playing","a"," ","Artist",now),"requires actual title");
Require(history.Observe("playing","a","Track","Artist",now),"first playback");
Require(!history.Observe("playing","a","Track","Artist",now.AddSeconds(2)),"poll deduplication");
history.Observe("paused","a","Track","Artist",now);
Require(!history.Observe("playing","a","Track","Artist",now),"pause/resume does not inflate history");
Require(history.Observe("playing","b","Second","",now),"different track");
Require(history.Entries[0].Title=="Second" && history.Entries[1].Artist=="Artist","newest first, actual metadata retained");
Require(!history.Entries[0].Display.Contains("·"),"missing artist is not fabricated");
Require(history.Observe("playing","a","Track","Artist",now),"returning to an earlier track is recorded");
for(int i=0;i<60;i++) history.Observe("playing","track-"+i,"Title "+i,"",now.AddMinutes(i));
Require(history.Entries.Count==50 && history.Entries[0].Title=="Title 59" && history.Entries[^1].Title=="Title 10","bounded real session history");
Require(new MusicSessionHistory().Entries.Count==0,"history is not fabricated or persisted across sessions");
var named = new MusicQueueRow(-1, "private/location/original.mp3", "original", true);
int renamed = 0;
named.PropertyChanged += (_, e) => { if (e.PropertyName == "Display") renamed++; };
named.SetLabels("Тихий свет (Live)", "Группа Север");
Require(named.Display=="Тихий свет (Live) · Группа Север" && renamed==1, "local labels render once");
Require(named.Matches("севЕР") && named.Matches("LIVE") && named.Matches("Original"), "artist, title and file search");
Require(!named.Matches("private"), "folder names are not part of music search");
named.SetLabels("Тихий свет (Live)", "Группа Север");
Require(renamed==1, "do not replace list rows while scrolling");
named.SetLabels(null, "");
Require(named.Display=="original" && !named.Matches("Север") && renamed==2, "tagless fallback");
if (args.Contains("--local-counts"))
{
    var mine=LocalMusicLibrary.Discover(Environment.GetFolderPath(Environment.SpecialFolder.MyMusic),
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"XASS"), CancellationToken.None);
    Console.WriteLine($"Local only: {mine.Paths.Count} tracks, {mine.Backups} XASS copies, {mine.Unavailable} unsupported");
    return;
}
var probe=Directory.CreateTempSubdirectory("xass-music-scan-");
try
{
    var music=probe.CreateSubdirectory("music");
    var data=probe.CreateSubdirectory("XASS");
    var archive=data.CreateSubdirectory("archive");
    var replica=data.CreateSubdirectory("music-store").CreateSubdirectory(new string('e',64));
    byte[] valid="ID3 verified music header"u8.ToArray();
    File.WriteAllBytes(Path.Combine(archive.FullName,"excluded.mp3"),valid);
    File.WriteAllBytes(Path.Combine(music.FullName,"bad.mp3"),new byte[16]);
    for(int i=1;i<=53;i++)File.WriteAllBytes(Path.Combine(music.FullName,i+".MP3"),valid);
    var digest=Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(valid)).ToLowerInvariant();
    string bin=Path.Combine(replica.FullName,digest+".bin");
    File.WriteAllBytes(bin,valid);
    File.WriteAllBytes(Path.Combine(replica.FullName,new string('d',64)+".bin"),valid);
    var first=LocalMusicLibrary.Discover(music.FullName,data.FullName,CancellationToken.None);
    Require(first.Paths.Count==53 && first.Paths.All(f=>!f.Contains("excluded")),"only music, no 40 track truncation");
    Require(first.Backups==2 && first.Unavailable==1,"inventory without automatic copy");
    var restored=await LocalMusicLibrary.RestoreAsync(data.FullName,CancellationToken.None);
    Require(restored.Added==1 && restored.Skipped==1,"only complete checked replicas");
    var again=await LocalMusicLibrary.RestoreAsync(data.FullName,CancellationToken.None);
    Require(again.Added==0 && File.Exists(bin),"restore idempotent and source preserved");
    var second=LocalMusicLibrary.Discover(music.FullName,data.FullName,CancellationToken.None);
    Require(second.Paths.Count==54,"restored file is playable");
    Require(!Directory.EnumerateFiles(data.FullName,"*.part",SearchOption.AllDirectories).Any(),"no abandoned temporary files");
    using var cancel=new CancellationTokenSource();
    cancel.Cancel();
    try {LocalMusicLibrary.Discover(music.FullName,data.FullName,cancel.Token);Require(false,"discovery should cancel");}
    catch(OperationCanceledException){Require(true,"discovery stopped");}
}
finally
{
    if(probe.Name.StartsWith("xass-music-scan-") && probe.Parent?.FullName==Path.TrimEndingDirectorySeparator(Path.GetTempPath()))
        probe.Delete(true);
}
Console.WriteLine($"Music presentation tests passed: {checks} assertions.");
