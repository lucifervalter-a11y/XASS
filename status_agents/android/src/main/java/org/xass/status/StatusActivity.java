package org.xass.status;

import android.app.Activity;
import android.content.Intent;
import android.content.IntentFilter;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.graphics.Color;
import android.net.Uri;
import android.widget.Toast;
import android.widget.TextView;

import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class StatusActivity extends Activity {
    private final AgentSession session = new AgentSession(new HttpsTransport());
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private EditText server, code, label;
    private CheckBox consent, battery;
    private Button pair, send, forget;
    private TextView status;
    private final Studio ui = new Studio(this);

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        LinearLayout page = ui.page();
        ui.label(page, "XASS", 35, Color.WHITE, true);
        ui.label(page, "Этот телефон  /  Android", 14, Studio.MUTED, false);
        LinearLayout player = ui.panel(page, 0xff76223e, 0xff2e1728);
        ui.label(player, "Музыка", 26, Color.WHITE, true);
        ui.label(player, "Слушайте выбранные файлы без загрузки на сервер.", 15, 0xfff2dcea, false);
        ui.action(player, "Открыть плеер", Studio.PINK, v -> {
            if (canNavigate()) startActivity(new Intent(this, LibraryActivity.class));
        });
        LinearLayout devices = ui.panel(page, 0xff183c73, 0xff29204a);
        ui.label(devices, "Мои устройства", 24, Color.WHITE, true);
        ui.label(devices, "Полный доступ владельца — в браузере XASS. Отдельный вход, без передачи ключа статуса.", 14, 0xffe6eaff, false);
        ui.action(devices, "Обмен файлами и сообщениями  ↗", Studio.BLUE, v -> open("link"));
        ui.action(devices, "Модели ИИ  ↗", 0x33ffffff, v -> open("models"));
        ui.action(devices, "Медиатека XASS  ↗", 0x33ffffff, v -> open("music"));
        LinearLayout form = ui.panel(page, Studio.CARD, Studio.CARD);
        ui.label(form, "Статус Android", 23, Color.WHITE, true);
        text(form, "Сервер получит код, метку и тип устройства. Показатели отправляются только по вашей команде. Ключ хранится в памяти до выхода с экрана.");
        server = field(form, "HTTPS-адрес сервера", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        server.setHint("https://redvps.site");
        label = field(form, "Ваша метка устройства", InputType.TYPE_CLASS_TEXT);
        code = field(form, "Одноразовый код", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        consent = check(form, "Разрешаю подключение и отправку статуса на этот сервер");
        battery = check(form, "Добавить заряд (%) и температуру батареи (°C), если доступны");
        pair = button(form, "Подключить", view -> {
            try {
                AgentSession.Request request = session.pair(server.getText().toString(),
                        code.getText().toString(), label.getText().toString(), consent.isChecked());
                code.setText("");
                run(request);
            } catch (IllegalArgumentException | IllegalStateException invalid) {
                status.setText(invalid.getMessage());
            }
        });
        send = button(form, "Отправить статус один раз", view -> sendStatus());
        forget = button(form, "Отключить и забыть", view -> clearSession());
        text(form, "Для отзыва выданного ключа отвяжите устройство в панели владельца. "
                + "Локальное отключение удаляет ключ из этой сессии.");
        status = text(form, "Ожидает подключения.");
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        consent.setOnCheckedChangeListener((box, allowed) -> {
            if (!allowed && (session.paired() || session.busy())) clearSession();
            refresh();
        });
        refresh();
    }

    private TextView text(LinearLayout form, String value) {
        return ui.label(form, value, 14, Studio.MUTED, false);
    }

    private boolean canNavigate() {
        if (!session.paired() && !session.busy()) return true;
        Toast.makeText(this, "Сначала завершите сеанс статуса. Ключ удаляется при выходе.", Toast.LENGTH_LONG).show();
        return false;
    }

    private void open(String view) {
        if (!canNavigate()) return;
        try {
            Uri url = Uri.parse("https://redvps.site/miniapp.php?standalone=1&view=" + view);
            startActivity(new Intent(Intent.ACTION_VIEW, url).addCategory(Intent.CATEGORY_BROWSABLE));
        } catch (android.content.ActivityNotFoundException e) {
            Toast.makeText(this, "Не найден браузер для XASS", Toast.LENGTH_SHORT).show();
        }
    }

    private EditText field(LinearLayout form, String hint, int type) {
        TextView caption = text(form, hint);
        EditText input = new EditText(this);
        input.setId(View.generateViewId());
        caption.setLabelFor(input.getId());
        input.setSingleLine();
        input.setInputType(type | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        input.setSaveEnabled(false);
        if (Build.VERSION.SDK_INT >= 26)
            input.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        input.setBackground(ui.fill(0xff101015, 0xff101015, 13));
        input.setTextColor(Color.WHITE);
        input.setHintTextColor(0xff838493);
        input.setPadding(ui.dp(13),ui.dp(12),ui.dp(13),ui.dp(12));
        ui.attach(form, input, 6);
        return input;
    }

    private CheckBox check(LinearLayout form, String title) {
        CheckBox box = new CheckBox(this);
        box.setText(title);
        box.setTextColor(Color.WHITE);
        ui.attach(form, box, 8);
        return box;
    }

    private Button button(LinearLayout form, String title, View.OnClickListener action) {
        return ui.action(form, title, Studio.BLUE, action);
    }

    private void sendStatus() {
        if (!session.paired() || session.busy() || !consent.isChecked()) return;
        Integer percent = null;
        Double temperature = null;
        if (battery.isChecked()) {
            Intent state = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (state != null) {
                int level = state.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
                int scale = state.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
                if (level >= 0 && scale > 0 && level <= scale)
                    percent = Math.round(100f * level / scale);
                if (state.hasExtra(BatteryManager.EXTRA_TEMPERATURE))
                    temperature = state.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) / 10.0;
            }
        }
        run(session.heartbeat(percent, temperature));
    }

    private void run(AgentSession.Request request) {
        status.setText("Ожидание ответа…");
        refresh();
        network.execute(() -> {
            AgentSession.Reply reply;
            try { reply = session.exchange(request); }
            catch (IOException error) { reply = null; }
            final AgentSession.Reply response = reply;
            runOnUiThread(() -> {
                String message = session.finish(request, response);
                if (message == null) return;
                if (!session.paired()) {
                    consent.setChecked(false);
                    battery.setChecked(false);
                }
                status.setText(message);
                refresh();
            });
        });
    }

    private void clearSession() {
        session.forget();
        code.setText("");
        label.setText("");
        server.setText("");
        consent.setChecked(false);
        battery.setChecked(false);
        status.setText("Отключено. Для отзыва ключа используйте панель владельца.");
        refresh();
    }

    private void refresh() {
        boolean setup = !session.paired() && !session.busy();
        server.setEnabled(setup);
        code.setEnabled(setup);
        label.setEnabled(setup);
        pair.setEnabled(setup && consent.isChecked());
        send.setVisibility(session.paired() ? View.VISIBLE : View.GONE);
        send.setEnabled(session.paired() && consent.isChecked() && !session.busy());
        battery.setEnabled(!session.busy());
        forget.setVisibility(session.paired() || session.busy() ? View.VISIBLE : View.GONE);
    }

    @Override protected void onStop() {
        clearSession();
        super.onStop();
    }

    @Override protected void onDestroy() {
        network.shutdownNow();
        super.onDestroy();
    }
}
