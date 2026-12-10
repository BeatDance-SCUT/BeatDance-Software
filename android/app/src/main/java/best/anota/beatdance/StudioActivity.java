package best.anota.beatdance;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.Presentation;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.hardware.display.DisplayManager;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Message;
import android.util.Base64;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.TextView;
import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONObject;

public final class StudioActivity extends Activity {
    private static final List<String> CLOUD_ACTIONS = Arrays.asList(
        "status", "login", "register", "recover", "logout", "sync", "recordings", "download");
    private final ExecutorService background = Executors.newSingleThreadExecutor();
    private final Map<String, Export> exports = new ConcurrentHashMap<>();
    private FrameLayout windowContent;
    private WebView web;
    private String origin;
    private ValueCallback<Uri[]> picker;
    private Export saving;
    private boolean training;
    private WifiManager.MulticastLock multicast;
    private Provisioning provisioning;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true);
        }
        provisioning = new Provisioning(this);
        web = createWebView(true);
        windowContent = new FrameLayout(this);
        windowContent.addView(web, new FrameLayout.LayoutParams(-1, -1));
        if (Build.VERSION.SDK_INT >= 30) getWindow().setDecorFitsSystemWindows(false);
        else getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LAYOUT_STABLE
            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        windowContent.setOnApplyWindowInsetsListener((view, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                var space = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                view.setPadding(space.left, space.top, space.right, space.bottom);
            } else {
                view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return WindowInsets.CONSUMED;
        });
        setContentView(windowContent);
        updateAppearance(false);
        multicast = getApplicationContext().getSystemService(WifiManager.class).createMulticastLock("BeatDance-discovery");
        multicast.setReferenceCounted(false);
        multicast.acquire();
        background.execute(() -> {
            try {
                JSONObject info = StudioRuntime.start(this);
                runOnUiThread(() -> {
                    if (isDestroyed()) return;
                    origin = info.optString("origin");
                    CookieManager.getInstance().setCookie(origin, "bd_mobile=" + info.optString("key")
                        + "; Path=/; HttpOnly; SameSite=Strict", success -> {
                            if (success) web.loadUrl(origin);
                            else alert("本机资料库初始化失败。");
                        });
                });
            } catch (Exception error) { runOnUiThread(() -> alert("启动失败：" + error.getMessage())); }
        });
        SyncJob.schedule(this);
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 14);
        }
    }

    private WebView createWebView(boolean primary) {
        WebView view = new WebView(this);
        view.getSettings().setJavaScriptEnabled(true);
        view.getSettings().setDomStorageEnabled(true);
        view.getSettings().setAllowFileAccess(false);
        view.getSettings().setAllowContentAccess(primary);
        view.getSettings().setSupportMultipleWindows(primary);
        view.getSettings().setMediaPlaybackRequiresUserGesture(false);
        if (primary) view.addJavascriptInterface(new Bridge(), "BeatDanceAndroid");
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView target, WebResourceRequest request) {
                Uri url = request.getUrl();
                return origin == null || !origin.equals(url.getScheme() + "://" + url.getAuthority());
            }
        });
        view.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView target, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (picker != null) picker.onReceiveValue(null);
                picker = callback;
                try {
                    startActivityForResult(params.createIntent(), 10);
                    return true;
                } catch (Exception error) {
                    picker.onReceiveValue(null);
                    picker = null;
                    return true;
                }
            }

            @Override public boolean onCreateWindow(WebView target, boolean dialog, boolean gesture, Message result) {
                if (!primary || !gesture) return false;
                WebView stage = createWebView(false);
                var displays = getSystemService(DisplayManager.class).getDisplays(DisplayManager.DISPLAY_CATEGORY_PRESENTATION);
                if (displays.length > 0) {
                    Presentation presentation = new Presentation(StudioActivity.this, displays[0]);
                    presentation.setContentView(stage);
                    presentation.setOnDismissListener(ignored -> stage.destroy());
                    presentation.show();
                } else {
                    new AlertDialog.Builder(StudioActivity.this).setTitle("训练投屏").setView(stage)
                        .setPositiveButton("关闭", null).setOnDismissListener(ignored -> stage.destroy()).show();
                }
                ((WebView.WebViewTransport) result.obj).setWebView(stage);
                result.sendToTarget();
                return true;
            }
        });
        return view;
    }

    private void toolReply(String id, JSONObject reply) {
        runOnUiThread(() -> {
            if (!isDestroyed() && origin != null && web.getUrl() != null && web.getUrl().startsWith(origin + "/")) {
                String detail = "{id:" + JSONObject.quote(id) + ",reply:" + reply + "}";
                web.evaluateJavascript("window.dispatchEvent(new CustomEvent('beatdance-mobile-reply',{detail:"
                    + detail + "}));", null);
            }
        });
    }

    private JSONObject result(String key, String message) {
        JSONObject value = new JSONObject();
        try {
            value.put(key, message == null || message.isEmpty() ? "操作暂不可用，请重试。" : message);
        } catch (org.json.JSONException error) { throw new IllegalStateException(error); }
        return value;
    }

    private void updateAppearance(boolean dark) {
        windowContent.setBackgroundColor(dark ? 0xff222227 : 0xfffffefa);
        if (Build.VERSION.SDK_INT >= 30) {
            var controller = getWindow().getInsetsController();
            if (controller != null) {
                int light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                controller.setSystemBarsAppearance(dark ? 0 : light, light);
            }
        } else {
            View decor = getWindow().getDecorView();
            int light = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
            int flags = decor.getSystemUiVisibility();
            decor.setSystemUiVisibility(dark ? flags & ~light : flags | light);
        }
    }

    void alert(String message) {
        if (!isFinishing() && !isDestroyed()) {
            TextView content = new TextView(this);
            content.setPadding(40, 25, 40, 10);
            content.setTextIsSelectable(true);
            content.setText(message);
            new AlertDialog.Builder(this).setView(content).setPositiveButton("确定", null).show();
        }
    }

    private record Export(File file, String name, String mime) {}

    private final class Bridge {
        @JavascriptInterface public void cloudRequest(String id, String action, String payload) {
            if (!CLOUD_ACTIONS.contains(action) || payload.length() > 4096) {
                toolReply(id, result("error", "云同步请求无效。"));
                return;
            }
            background.execute(() -> {
                try {
                    JSONObject response = StudioRuntime.sync(StudioActivity.this, action, new JSONObject(payload));
                    if (action.equals("login") || action.equals("register") || action.equals("recover")) {
                        SyncJob.schedule(StudioActivity.this);
                    }
                    toolReply(id, response);
                } catch (Exception error) {
                    String message = error.getMessage();
                    toolReply(id, result("error", message == null ? null : message.replaceFirst("^ValueError: ", "")));
                }
            });
        }

        @JavascriptInterface public void pairRequest(String id, String ap, String code, String ssid, String password) {
            runOnUiThread(() -> provisioning.connect(ap, code, ssid, password,
                (success, message) -> toolReply(id, result(success ? "status" : "error", message))));
        }

        @JavascriptInterface public void appearance(boolean dark) {
            runOnUiThread(() -> updateAppearance(dark));
        }

        @JavascriptInterface public void training(String client, boolean active, boolean muted, double volume) {
            runOnUiThread(() -> {
                if (!active) {
                    if (training) SyncJob.schedule(StudioActivity.this);
                    training = false;
                    return;
                }
                TrainingService.setControls(muted, (float) Math.max(0, Math.min(1, volume)));
                if (training || !hasWindowFocus()) return;
                Intent intent = new Intent(StudioActivity.this, TrainingService.class).putExtra("client", client);
                startForegroundService(intent);
                training = true;
            });
        }

        @JavascriptInterface public String startExport(String name, String mime) throws Exception {
            String id = UUID.randomUUID().toString();
            File file = File.createTempFile("export-", ".tmp", getCacheDir());
            String safe = name.replaceAll("[\\\\/\\p{Cntrl}]", "_");
            exports.put(id, new Export(file, safe, mime.trim().isEmpty() ? "application/octet-stream" : mime));
            return id;
        }

        @JavascriptInterface public void writeExport(String id, String chunk) throws Exception {
            Export entry = exports.get(id);
            if (entry == null || chunk.length() > 262144 || entry.file().length() > 350_000_000L) throw new IllegalArgumentException("导出文件无效。");
            try (FileOutputStream output = new FileOutputStream(entry.file(), true)) {
                output.write(Base64.decode(chunk, Base64.DEFAULT));
            }
        }

        @JavascriptInterface public void finishExport(String id) {
            runOnUiThread(() -> {
                Export entry = exports.remove(id);
                if (entry == null) return;
                if (saving != null) {
                    entry.file().delete();
                    alert("请先完成正在进行的保存操作。");
                    return;
                }
                saving = entry;
                startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType(entry.mime()).putExtra(Intent.EXTRA_TITLE, entry.name()), 11);
            });
        }
    }

    @Override public void onRequestPermissionsResult(int request, String[] permissions, int[] grants) {
        super.onRequestPermissionsResult(request, permissions, grants);
        if (request == Provisioning.PERMISSION_REQUEST) {
            provisioning.permissionResult(grants.length > 0 && grants[0] == PackageManager.PERMISSION_GRANTED);
        }
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == 10 && picker != null) {
            picker.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data));
            picker = null;
        }
        if (request == 11 && saving != null) {
            Export entry = saving;
            saving = null;
            background.execute(() -> {
                try {
                    if (result == RESULT_OK && data != null) {
                        try (OutputStream output = getContentResolver().openOutputStream(data.getData())) {
                            if (output == null) throw new IllegalStateException("无法写入目标文件。");
                            Files.copy(entry.file().toPath(), output);
                        }
                    }
                } catch (Exception error) { runOnUiThread(() -> alert(error.getMessage())); }
                finally { entry.file().delete(); }
            });
        }
    }

    @Override public void onBackPressed() {
        web.evaluateJavascript(
            "(() => { const panel = document.querySelector('dialog.mobile-tools[open]');"
                + " if (!panel) return false; panel.close(); return true; })()", dismissed -> {
                    if (!"true".equals(dismissed)) {
                        if (web.canGoBack()) web.goBack();
                        else super.onBackPressed();
                    }
                });
    }

    @Override protected void onDestroy() {
        provisioning.close();
        if (multicast.isHeld()) multicast.release();
        web.destroy();
        background.shutdown();
        for (Export entry : exports.values()) entry.file().delete();
        super.onDestroy();
    }
}
