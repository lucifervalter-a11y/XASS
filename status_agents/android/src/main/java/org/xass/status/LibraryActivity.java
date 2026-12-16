package org.xass.status;

import android.app.Activity;
import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.media.AudioAttributes;
import android.media.AudioManager;
import android.media.MediaMetadataRetriever;
import android.media.MediaPlayer;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.provider.OpenableColumns;
import android.view.View;
import android.widget.Button;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Foreground player. Only document-provider URIs the user explicitly selected. */
public final class LibraryActivity extends Activity {
    private static final int PICK = 42, MAX_TRACKS = 100;
    private final Studio ui = new Studio(this);
    private final ArrayList<Uri> tracks = new ArrayList<>();
    private final ArrayList<Button> rows = new ArrayList<>();
    private final ExecutorService metadata = Executors.newSingleThreadExecutor();
    private final Handler timer = new Handler(android.os.Looper.getMainLooper());
    private MediaPlayer player;
    private AudioManager audio;
    private TextView title, artist, time, note;
    private Button play, previous, next;
    private SeekBar seek;
    private ImageView artwork;
    private LinearLayout queue;
    private boolean ready, dragging, foreground, focused;
    private int index, generation;
    private final AudioManager.OnAudioFocusChangeListener focus = change -> {
        if (change < 0) pause();
    };

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        audio = (AudioManager)getSystemService(Context.AUDIO_SERVICE);
        setVolumeControlStream(AudioManager.STREAM_MUSIC);
        LinearLayout page = ui.page();
        ui.label(page, "Музыка", 34, Color.WHITE, true);
        ui.action(page, "Выбрать аудиофайлы", Studio.PINK, v -> choose());
        LinearLayout panel = ui.panel(page, 0xff532239, 0xff20212a);
        artwork = new ImageView(this);
        artwork.setScaleType(ImageView.ScaleType.CENTER_CROP);
        artwork.setBackground(ui.fill(0xff17171e, 0xff17171e, 18));
        artwork.setClipToOutline(true);
        LinearLayout.LayoutParams art = new LinearLayout.LayoutParams(ui.dp(180), ui.dp(180));
        art.gravity = android.view.Gravity.CENTER; art.bottomMargin = ui.dp(12);
        panel.addView(artwork, art);
        artwork.setImageResource(R.drawable.xass_icon);
        title = ui.label(panel, "Моя очередь", 22, Color.WHITE, true);
        title.setMaxLines(3);
        artist = ui.label(panel, "Выберите до 100 треков", 15, 0xffdbcbd6, false);
        artist.setMaxLines(2);
        seek = new SeekBar(this);
        seek.setEnabled(false);
        seek.setProgressTintList(android.content.res.ColorStateList.valueOf(Color.WHITE));
        seek.setThumbTintList(android.content.res.ColorStateList.valueOf(Color.WHITE));
        seek.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            public void onStartTrackingTouch(SeekBar s) { dragging = true; }
            public void onProgressChanged(SeekBar s, int progress, boolean user) {
                if (user && ready) clock(progress);
            }
            public void onStopTrackingTouch(SeekBar s) {
                if (player != null && ready) player.seekTo(s.getProgress());
                dragging = false;
            }
        });
        ui.attach(panel, seek, 12);
        time = ui.label(panel, "0:00   /   0:00", 13, Studio.MUTED, false);
        LinearLayout buttons = new LinearLayout(this);
        ui.attach(panel, buttons, 8);
        previous = control(buttons, "◀◀", "Предыдущий трек", v -> open(index - 1));
        play = control(buttons, "▶", "Слушать", v -> {
            if (ready && player != null && player.isPlaying()) pause();
            else start();
        });
        next = control(buttons, "▶▶", "Следующий трек", v -> open(index + 1));
        note = ui.label(panel, "Звук регулируется кнопками телефона.", 14, Studio.MUTED, false);
        queue = new LinearLayout(this); queue.setOrientation(LinearLayout.VERTICAL);
        ui.attach(page, queue, 10);
        ui.label(page, "Файлы остаются на этом устройстве. Воспроизведение ставится на паузу в фоне.", 14, Studio.MUTED, false);
        updateButtons();
    }

    private Button control(LinearLayout row, String name, String desc, View.OnClickListener action) {
        Button btn = ui.action(row, name, 0x20ffffff, action);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, -2, 1);
        params.setMargins(ui.dp(2),0,ui.dp(2),0);
        btn.setLayoutParams(params);
        btn.setContentDescription(desc);
        return btn;
    }

    private void choose() {
        Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT).setType("audio/*")
                .addCategory(Intent.CATEGORY_OPENABLE).putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        try { startActivityForResult(pick, PICK); }
        catch (android.content.ActivityNotFoundException ex) { note.setText("Установите системное приложение «Файлы»."); }
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != PICK || result != RESULT_OK || data == null) return;
        ArrayList<Uri> selected = new ArrayList<>();
        ClipData selection = data.getClipData();
        int count = selection == null ? 1 : selection.getItemCount();
        for (int i = 0; i < Math.min(MAX_TRACKS, count); i++) {
            Uri uri = selection == null ? data.getData() : selection.getItemAt(i).getUri();
            if (uri != null && "content".equals(uri.getScheme()) && !selected.contains(uri)) selected.add(uri);
        }
        if (selected.isEmpty()) { note.setText("Аудиофайлы не выбраны."); return; }
        release();
        int batch = ++generation;
        tracks.clear(); tracks.addAll(selected);
        rows.clear(); queue.removeAllViews();
        ui.label(queue, count > MAX_TRACKS ? "Очередь · первые 100" : "Очередь · " + tracks.size(), 21, Color.WHITE, true);
        for (int pos = 0; pos < tracks.size(); pos++) {
            int row = pos;
            Uri uri = tracks.get(pos);
            Button button = ui.action(queue, "Трек " + (row + 1), Studio.CARD, v -> open(row));
            button.setMaxLines(2);
            rows.add(button);
            metadata.execute(() -> {
                if (Thread.currentThread().isInterrupted()) return;
                String name = fileName(uri);
                runOnUiThread(() -> {
                    if (generation == batch && name != null) button.setText(name);
                });
            });
        }
        open(0);
    }

    private String fileName(Uri uri) {
        try (Cursor cursor = getContentResolver().query(uri, new String[] {OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            return cursor != null && cursor.moveToFirst() ? cursor.getString(0) : null;
        } catch (RuntimeException invalid) { return null; }
    }

    private void open(int pos) {
        if (pos < 0 || pos >= tracks.size()) return;
        release();
        index = pos;
        final Uri uri = tracks.get(pos);
        final MediaPlayer selected = new MediaPlayer();
        player = selected;
        title.setText(rows.get(pos).getText());
        artist.setText("На этом устройстве");
        note.setText("Открываем аудио…");
        artwork.setImageResource(R.drawable.xass_icon);
        for (int i = 0; i < rows.size(); i++) rows.get(i).setTextColor(i == pos ? 0xffff7398 : Color.WHITE);
        updateButtons();
        selected.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build());
        selected.setOnErrorListener((mp, code, info) -> {
            if (mp == player) unavailable();
            return true;
        });
        selected.setOnPreparedListener(mp -> {
            if (mp != player) return;
            ready = true;
            seek.setMax(Math.max(1, mp.getDuration()));
            seek.setProgress(0);
            seek.setEnabled(mp.getDuration() > 0);
            clock(0);
            note.setText((pos + 1) + " из " + tracks.size());
            updateButtons();
            if (foreground) start();
        });
        selected.setOnCompletionListener(mp -> {
            if (mp != player || !ready) return;
            if (index + 1 < tracks.size() && foreground) open(index + 1);
            else {
                pause();
                mp.seekTo(0); seek.setProgress(0); clock(0);
                note.setText("Очередь завершена");
            }
        });
        try {
            selected.setDataSource(this, uri);
            selected.prepareAsync();
        } catch (Exception ex) { unavailable(); return; }
        metadata.execute(() -> readMetadata(selected, uri, pos));
    }

    private void readMetadata(MediaPlayer owner, Uri uri, int pos) {
        MediaMetadataRetriever tags = new MediaMetadataRetriever();
        try {
            tags.setDataSource(this, uri);
            String name = tags.extractMetadata(MediaMetadataRetriever.METADATA_KEY_TITLE);
            String fallback = fileName(uri);
            String performer = tags.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ARTIST);
            byte[] bytes = tags.getEmbeddedPicture();
            Bitmap cover = thumbnail(bytes);
            runOnUiThread(() -> {
                if (owner != player) return;
                if (name != null && !name.trim().isEmpty()) {
                    title.setText(name);
                    rows.get(pos).setText(name);
                } else if (fallback != null) title.setText(fallback);
                if (performer != null && !performer.trim().isEmpty()) artist.setText(performer);
                if (cover != null) artwork.setImageBitmap(cover);
            });
        } catch (RuntimeException invalid) { /* filename is still usable */ }
        finally { try { tags.release(); } catch (Exception ignored) {} }
    }

    private static Bitmap thumbnail(byte[] bytes) {
        if (bytes == null || bytes.length > 12 * 1024 * 1024) return null;
        BitmapFactory.Options opts = new BitmapFactory.Options();
        opts.inJustDecodeBounds = true;
        BitmapFactory.decodeByteArray(bytes, 0, bytes.length, opts);
        if (opts.outWidth <= 0 || opts.outHeight <= 0 || opts.outWidth > 20000 || opts.outHeight > 20000) return null;
        opts.inSampleSize = 1;
        while (Math.max(opts.outWidth, opts.outHeight) / opts.inSampleSize > 768) opts.inSampleSize *= 2;
        opts.inJustDecodeBounds = false;
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.length, opts);
    }

    private void unavailable() {
        release();
        note.setText("Не удалось открыть трек. Выберите другую запись.");
        updateButtons();
    }
    private void updateButtons() {
        previous.setEnabled(index > 0);
        next.setEnabled(index + 1 < tracks.size());
        play.setEnabled(ready);
    }

    private void start() {
        if (!foreground || !ready || player == null) return;
        if (!focused) focused = audio.requestAudioFocus(focus, AudioManager.STREAM_MUSIC,
                AudioManager.AUDIOFOCUS_GAIN) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED;
        if (!focused) { note.setText("Звук занят другим приложением."); return; }
        player.start();
        note.setText((index + 1) + " из " + tracks.size());
        play.setText("Ⅱ"); play.setContentDescription("Пауза");
        timer.removeCallbacks(pulse);
        timer.post(pulse);
    }

    private final Runnable pulse = new Runnable() {
        @Override public void run() {
            if (player == null || !ready || !player.isPlaying()) return;
            if (!dragging) {
                int now = player.getCurrentPosition();
                seek.setProgress(now);
                clock(now);
            }
            timer.postDelayed(this, 300);
        }
    };

    private void clock(int current) { time.setText(format(current) + "    /    " + format(seek.getMax())); }
    private String format(int ms) {
        return String.format(Locale.ROOT, "%d:%02d", ms / 60000, ms / 1000 % 60);
    }
    private void pause() {
        timer.removeCallbacks(pulse);
        if (player != null && ready && player.isPlaying()) player.pause();
        if (play != null) { play.setText("▶"); play.setContentDescription("Слушать"); }
        if (focused) { focused = false; audio.abandonAudioFocus(focus); }
    }
    private void release() {
        pause();
        if (player != null) player.release();
        player = null;
        ready = false;
        dragging = false;
        seek.setEnabled(false);
    }
    @Override protected void onStart() { super.onStart(); foreground = true; }
    @Override protected void onStop() { foreground = false; pause(); super.onStop(); }
    @Override protected void onDestroy() {
        generation++;
        release();
        metadata.shutdownNow();
        super.onDestroy();
    }
}
