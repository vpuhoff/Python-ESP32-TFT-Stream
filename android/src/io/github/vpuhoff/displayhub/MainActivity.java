package io.github.vpuhoff.displayhub;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.View;
import android.view.WindowManager;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.TextView;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.nio.charset.StandardCharsets;
import java.util.Locale;

/** Единственный экран: картинка с компьютера, а пока её нет - что происходит и что сделать. */
public final class MainActivity extends Activity {
    private static final String PREF_KEY = "key";
    private static final String PREF_ADDRESS = "address";
    private static final int MENU_TIME = 5000;
    /** Сколько не гасить экран без картинки: компьютер мог просто перезагружаться. */
    private static final int KEEP_AWAKE_TIME = 10 * 60 * 1000;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable hideMenu = () -> showMenu(false);
    private final Runnable allowSleep =
            () -> getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

    private SharedPreferences preferences;
    private WifiManager.WifiLock wifiLock;
    private VideoView video;
    private FrameView frames;  // поверх видео
    private View panel;
    private View menu;
    private TextView title;
    private TextView code;
    private TextView note;
    private TextView computerName;
    private HubConnection connection;
    private int width;
    private int height;
    private boolean started;
    private boolean streaming;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        preferences = getPreferences(MODE_PRIVATE);
        setContentView(R.layout.main);
        frames = new FrameView(this, this::screenSizeChanged);
        ((FrameLayout) findViewById(R.id.root)).addView(frames, 0);
        video = new VideoView(this);
        ((FrameLayout) findViewById(R.id.root)).addView(video, 0);
        panel = findViewById(R.id.panel);
        menu = findViewById(R.id.menu);
        title = (TextView) findViewById(R.id.title);
        code = (TextView) findViewById(R.id.code);
        note = (TextView) findViewById(R.id.note);
        computerName = (TextView) findViewById(R.id.computer);
        findViewById(R.id.address).setOnClickListener(v -> askAddress());
        findViewById(R.id.menu_address).setOnClickListener(v -> askAddress());
        frames.setOnClickListener(v -> {
            if (streaming) {
                showMenu(menu.getVisibility() != View.VISIBLE);
            }
        });
        WifiManager wifi = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wifi != null) {
            wifiLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "DisplayHub");
            wifiLock.setReferenceCounted(false);
        }
        applyFullScreen();
        showSearching();
    }

    @Override
    protected void onStart() {
        super.onStart();
        started = true;
        keepAwake();
        if (wifiLock != null) {
            wifiLock.acquire();
        }
        connect();
    }

    @Override
    protected void onStop() {
        super.onStop();
        started = false;
        disconnect();
        if (wifiLock != null) {
            wifiLock.release();
        }
        handler.removeCallbacksAndMessages(null);
    }

    @Override
    public void onWindowFocusChanged(boolean focused) {
        super.onWindowFocusChanged(focused);
        if (focused) {
            applyFullScreen();
        }
    }

    private void screenSizeChanged(int newWidth, int newHeight) {
        width = newWidth;
        height = newHeight;
        if (connection != null) {
            connection.resize(newWidth, newHeight);
        } else {
            connect();
        }
    }

    // --- Связь ---

    private void connect() {
        if (connection != null || !started || width == 0) {
            return;
        }
        final HubConnection[] current = new HubConnection[1];
        current[0] = new HubConnection(key(), deviceName(), preferences.getString(PREF_ADDRESS, ""), width, height,
                new HubConnection.Listener() {
                    private final VideoView.Listener videoListener = new VideoView.Listener() {
                        @Override
                        public void onDecoder(String description) {
                            current[0].videoDecoder(description);
                        }

                        @Override
                        public void onShown() {
                            current[0].frameShown();
                        }

                        @Override
                        public void onPicture() {
                            frames.clear();
                        }

                        @Override
                        public void onFailed(String reason) {
                            current[0].videoFailed(reason);
                        }
                    };

                    @Override
                    public void onSearching() {
                        post(MainActivity.this::showSearching);
                    }

                    @Override
                    public void onStatus(String status, String computer) {
                        if (!"streaming".equals(status)) {
                            video.stop();
                        }
                        post(() -> showStatus(status, computer));
                    }

                    @Override
                    public void onFrame(byte[] jpeg, int length) {
                        frames.show(jpeg, length, current[0]::frameShown);
                    }

                    @Override
                    public void onVideoStart(int width, int height) {
                        video.start(width, height, videoListener);
                    }

                    @Override
                    public void onVideoFrame(byte[] data, int length) {
                        video.show(data, length, videoListener);
                    }

                    private void post(Runnable action) {
                        handler.post(() -> {
                            if (connection == current[0]) {  // от прошлого подключения уже ничего не ждём
                                action.run();
                            }
                        });
                    }
                });
        connection = current[0];
        connection.start();
    }

    private void disconnect() {
        if (connection != null) {
            connection.stop();
            connection = null;
        }
        video.stop();
        setStreaming(false);
    }

    /** Пропуск этого телефона, создаётся один раз. */
    private String key() {
        String key = preferences.getString(PREF_KEY, null);
        if (key == null) {
            byte[] random = new byte[32];
            new SecureRandom().nextBytes(random);
            StringBuilder builder = new StringBuilder();
            for (byte value : random) {
                builder.append(String.format(Locale.ROOT, "%02x", value));
            }
            key = builder.toString();
            preferences.edit().putString(PREF_KEY, key).apply();
        }
        return key;
    }

    /** Те же четыре цифры, что pairing_code() в phone_server.py. */
    static String pairingCode(String key) {
        try {
            byte[] hash = MessageDigest.getInstance("SHA-256").digest(("code:" + key).getBytes(StandardCharsets.UTF_8));
            long value = (hash[0] & 0xFFL) << 24 | (hash[1] & 0xFFL) << 16 | (hash[2] & 0xFFL) << 8 | (hash[3] & 0xFFL);
            return String.format(Locale.ROOT, "%04d", value % 10000);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String deviceName() {
        String model = Build.MODEL;
        String maker = Build.MANUFACTURER;
        if (model.toLowerCase(Locale.ROOT).startsWith(maker.toLowerCase(Locale.ROOT))) {
            return model;
        }
        return maker.substring(0, Math.min(1, maker.length())).toUpperCase(Locale.ROOT)
                + maker.substring(Math.min(1, maker.length())) + " " + model;
    }

    // --- Экран ---

    private void showSearching() {
        setStreaming(false);
        String address = preferences.getString(PREF_ADDRESS, "");
        if (address.isEmpty()) {
            showPanel(getString(R.string.searching), null, getString(R.string.searching_note));
        } else {
            showPanel(getString(R.string.connecting, address), null, getString(R.string.connecting_note));
        }
    }

    private void showStatus(String status, String computer) {
        computerName.setText(computer);
        setStreaming("streaming".equals(status));
        switch (status) {
            case "streaming":
                panel.setVisibility(View.GONE);
                break;
            case "pending":
                showPanel(getString(R.string.pending, computer), pairingCode(key()), getString(R.string.pending_note));
                break;
            case "stopped":
                showPanel(getString(R.string.stopped), null, getString(R.string.stopped_note, computer));
                break;
            case "rejected":
                showPanel(getString(R.string.rejected), null, getString(R.string.rejected_note, computer));
                break;
            case "outdated":
                showPanel(getString(R.string.outdated), null, getString(R.string.outdated_note));
                break;
            default:
                showPanel(getString(R.string.waiting), null, getString(R.string.waiting_note, computer));
        }
    }

    private void showPanel(String titleText, String codeText, String noteText) {
        title.setText(titleText);
        code.setText(codeText);
        code.setVisibility(codeText == null ? View.GONE : View.VISIBLE);
        note.setText(noteText);
        panel.setVisibility(View.VISIBLE);
    }

    private void setStreaming(boolean value) {
        if (streaming == value) {
            return;
        }
        streaming = value;
        keepAwake();
        applyFullScreen();
        if (!value) {
            frames.clear();
            showMenu(false);
        }
    }

    private void keepAwake() {
        handler.removeCallbacks(allowSleep);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (!streaming) {
            handler.postDelayed(allowSleep, KEEP_AWAKE_TIME);
        }
    }

    private void showMenu(boolean visible) {
        handler.removeCallbacks(hideMenu);
        menu.setVisibility(visible ? View.VISIBLE : View.GONE);
        if (visible) {
            handler.postDelayed(hideMenu, MENU_TIME);
        }
    }

    private void askAddress() {
        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setSingleLine(true);
        input.setHint("192.168.1.10");
        input.setText(preferences.getString(PREF_ADDRESS, ""));
        input.setSelection(input.length());
        FrameLayout box = new FrameLayout(this);
        int padding = Math.round(20 * getResources().getDisplayMetrics().density);
        box.setPadding(padding, 0, padding, 0);
        box.addView(input);
        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle(R.string.address_title)
                .setMessage(R.string.address_note)
                .setView(box)
                .setPositiveButton(R.string.connect, null)
                .setNeutralButton(R.string.search_automatically, (d, which) -> useAddress(""))
                .setNegativeButton(android.R.string.cancel, null)
                .create();
        dialog.show();
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String address = input.getText().toString().trim();
            if (address.isEmpty() || HubConnection.isValidAddress(address)) {
                dialog.dismiss();
                useAddress(address);
            } else {
                input.setError(getString(R.string.address_error));
            }
        });
    }

    private void useAddress(String address) {
        preferences.edit().putString(PREF_ADDRESS, address).apply();
        disconnect();
        showSearching();
        connect();
    }

    @SuppressWarnings("deprecation")  // замена появилась только в Android 11
    private void applyFullScreen() {
        // Картинка всегда занимает весь экран, чтобы её размер не менялся, когда панели системы исчезают
        int flags = View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;
        if (streaming) {
            flags |= View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_FULLSCREEN
                    | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION;
        }
        getWindow().getDecorView().setSystemUiVisibility(flags);
    }
}
