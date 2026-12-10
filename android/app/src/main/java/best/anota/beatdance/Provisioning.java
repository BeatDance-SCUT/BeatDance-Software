package best.anota.beatdance;

import android.Manifest;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.wifi.WifiNetworkSpecifier;
import android.os.Build;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.function.BiConsumer;

final class Provisioning {
    static final int PERMISSION_REQUEST = 15;
    private final StudioActivity activity;
    private final ConnectivityManager connectivity;
    private ConnectivityManager.NetworkCallback pending;
    private Runnable afterPermission;
    private BiConsumer<Boolean, String> permissionReply;

    Provisioning(StudioActivity activity) {
        this.activity = activity;
        connectivity = activity.getSystemService(ConnectivityManager.class);
    }

    void connect(String ap, String code, String ssid, String password, BiConsumer<Boolean, String> reply) {
        if (!ap.startsWith("BeatDance-") || ssid.isEmpty() || ssid.getBytes(StandardCharsets.UTF_8).length > 32
            || code.length() < 8 || code.length() > 63 || password.length() > 63
            || (!password.isEmpty() && password.length() < 8)) {
            reply.accept(false, "请检查热点名称和密码。WPA2 密码须为 8–63 个字符。");
            return;
        }
        String permission = Build.VERSION.SDK_INT >= 33 ? Manifest.permission.NEARBY_WIFI_DEVICES : Manifest.permission.ACCESS_FINE_LOCATION;
        if (activity.checkSelfPermission(permission) != PackageManager.PERMISSION_GRANTED) {
            afterPermission = () -> requestNetwork(ap, code, ssid, password, reply);
            permissionReply = reply;
            activity.requestPermissions(new String[]{permission}, PERMISSION_REQUEST);
            return;
        }
        requestNetwork(ap, code, ssid, password, reply);
    }

    void permissionResult(boolean granted) {
        Runnable next = afterPermission;
        var reply = permissionReply;
        afterPermission = null;
        permissionReply = null;
        if (next == null) return;
        if (granted) next.run();
        else reply.accept(false, "请允许附近设备权限（旧版 Android 为位置权限），以连接腕带热点。");
    }

    private void requestNetwork(String ap, String code, String ssid, String password, BiConsumer<Boolean, String> reply) {
        close();
        try {
            WifiNetworkSpecifier specifier = new WifiNetworkSpecifier.Builder().setSsid(ap).setWpa2Passphrase(code).build();
            NetworkRequest request = new NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).setNetworkSpecifier(specifier).build();
            pending = new ConnectivityManager.NetworkCallback() {
                @Override public void onAvailable(Network network) {
                    new Thread(() -> send(this, network, ssid, password, reply), "wristband-provisioning").start();
                }
                @Override public void onUnavailable() {
                    finish(this, reply, false, "无法加入腕带热点。请检查配网模式和密码。");
                }
            };
            connectivity.requestNetwork(request, pending, 35_000);
        } catch (Exception error) {
            close();
            reply.accept(false, error.getMessage());
        }
    }

    private void send(ConnectivityManager.NetworkCallback callback, Network network, String ssid, String password,
                      BiConsumer<Boolean, String> reply) {
        try {
            HttpURLConnection connection = (HttpURLConnection) network.openConnection(new URL("http://192.168.4.1/provision"));
            try {
                connection.setInstanceFollowRedirects(false);
                connection.setRequestMethod("POST");
                connection.setConnectTimeout(5000);
                connection.setReadTimeout(7000);
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", "application/x-www-form-urlencoded");
                byte[] body = ("ssid=" + URLEncoder.encode(ssid, "UTF-8") + "&password=" + URLEncoder.encode(password, "UTF-8"))
                    .getBytes(StandardCharsets.UTF_8);
                connection.setFixedLengthStreamingMode(body.length);
                try (var output = connection.getOutputStream()) { output.write(body); }
                if (connection.getResponseCode() != 200) throw new IllegalStateException("腕带拒绝该配置，请检查网络名称和密码长度。");
            } finally { connection.disconnect(); }
            finish(callback, reply, true, "配置已写入。如果使用本机热点，请现在打开热点，再选择「连接腕带」。");
        } catch (Exception error) {
            finish(callback, reply, false, "配网失败，请保持腕带热点开启并重试。");
        }
    }

    private void finish(ConnectivityManager.NetworkCallback callback, BiConsumer<Boolean, String> reply,
                        boolean success, String message) {
        activity.runOnUiThread(() -> {
            if (callback != pending) return;
            close();
            reply.accept(success, message);
        });
    }

    void close() {
        afterPermission = null;
        permissionReply = null;
        if (pending == null) return;
        try { connectivity.unregisterNetworkCallback(pending); }
        catch (IllegalArgumentException ignored) { }
        pending = null;
    }
}
