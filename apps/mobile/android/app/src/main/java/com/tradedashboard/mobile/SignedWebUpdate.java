package com.tradedashboard.mobile;

import android.app.AlertDialog;
import android.content.Context;
import android.util.Base64;
import com.getcapacitor.plugin.WebView;
import java.io.File;
import java.io.FileOutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.MessageDigest;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.util.Locale;
import java.util.zip.ZipInputStream;
import org.json.JSONObject;

final class SignedWebUpdate {
    private static final String ROOT = "/releases/android/web/" + BuildConfig.VERSION_CODE + "/";
    private final MainActivity activity;
    private long stagedRevision;
    private File staged;

    SignedWebUpdate(MainActivity activity) { this.activity = activity; }

    void start() {
        if (BuildConfig.OTA_PUBLIC_KEY.isEmpty()) return;
        new Thread(() -> {
            try {
                byte[] manifest = get("latest.json", 16_384);
                byte[] signature = get("latest.json.sig", 256);
                var verifier = Signature.getInstance("SHA256withECDSA");
                var spec = new X509EncodedKeySpec(Base64.decode(BuildConfig.OTA_PUBLIC_KEY, Base64.DEFAULT));
                verifier.initVerify(KeyFactory.getInstance("EC").generatePublic(spec));
                verifier.update(manifest);
                if (!verifier.verify(signature)) return;
                var update = new JSONObject(new String(manifest, StandardCharsets.UTF_8));
                long revision = update.getLong("revision");
                if (revision <= Math.max(BuildConfig.OTA_BASE_REVISION, activity.getPreferences(Context.MODE_PRIVATE).getLong("ota-revision", 0))
                    || update.getInt("nativeVersion") != BuildConfig.VERSION_CODE) return;
                byte[] archive = get("bundle-" + revision + ".zip", 32_000_000);
                byte[] expected = Base64.decode(update.getString("sha256"), Base64.DEFAULT);
                if (!MessageDigest.isEqual(expected, MessageDigest.getInstance("SHA-256").digest(archive))) return;
                var dir = new File(activity.getNoBackupFilesDir(), "web-" + revision + "-" + java.util.UUID.randomUUID());
                if (!dir.mkdir()) return;
                extract(dir, archive);
                if (!new File(dir, "index.html").isFile()) return;
                activity.runOnUiThread(() -> {
                    if (activity.isFinishing()) return;
                    new AlertDialog.Builder(activity).setMessage("新版界面已就绪。现在重新加载？")
                        .setNegativeButton("稍后", null).setPositiveButton("更新", (dialog, which) -> {
                            staged = dir;
                            stagedRevision = revision;
                            activity.getBridge().setServerBasePath(dir.getAbsolutePath());
                        }).show();
                });
            } catch (Exception ignored) {
                // The installed bundle remains active if fetching or verification fails.
            }
        }, "signed-web-update").start();
    }

    void confirm() {
        if (staged == null || !staged.getAbsolutePath().equals(activity.getBridge().getServerBasePath())) return;
        activity.getSharedPreferences(WebView.WEBVIEW_PREFS_NAME, Context.MODE_PRIVATE).edit()
            .putString(WebView.CAP_SERVER_PATH, staged.getAbsolutePath()).apply();
        activity.getPreferences(Context.MODE_PRIVATE).edit().putLong("ota-revision", stagedRevision).apply();
        staged = null;
    }

    private byte[] get(String name, int maxBytes) throws Exception {
        var connection = (HttpURLConnection) new URI(BuildConfig.GATEWAY + ROOT + name).toURL().openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(6000);
        connection.setReadTimeout(10000);
        try {
            if (connection.getResponseCode() != 200) throw new IllegalStateException();
            try (var input = connection.getInputStream(); var output = new java.io.ByteArrayOutputStream()) {
                var buffer = new byte[8192];
                for (int count; (count = input.read(buffer)) != -1;) {
                    if (output.size() + count > maxBytes) throw new IllegalArgumentException();
                    output.write(buffer, 0, count);
                }
                return output.toByteArray();
            }
        } finally { connection.disconnect(); }
    }

    private void extract(File dir, byte[] archive) throws Exception {
        long total = 0;
        int items = 0;
        String prefix = dir.getCanonicalPath() + File.separator;
        try (var zip = new ZipInputStream(new java.io.ByteArrayInputStream(archive))) {
            for (var entry = zip.getNextEntry(); entry != null; entry = zip.getNextEntry()) {
                if (++items > 2500) throw new IllegalArgumentException();
                var destination = new File(dir, entry.getName()).getCanonicalFile();
                if (!destination.getPath().startsWith(prefix)) throw new IllegalArgumentException();
                if (entry.isDirectory()) { destination.mkdirs(); continue; }
                String name = destination.getName().toLowerCase(Locale.ROOT);
                if (!name.matches(".+\\.(html|js|css|json|svg|png|ico|jpg|jpeg|webp|woff2|webmanifest|wasm|txt)"))
                    throw new IllegalArgumentException();
                destination.getParentFile().mkdirs();
                try (var output = new FileOutputStream(destination)) {
                    var buffer = new byte[8192];
                    for (int count; (count = zip.read(buffer)) != -1;) {
                        total += count;
                        if (total > 70_000_000) throw new IllegalArgumentException();
                        output.write(buffer, 0, count);
                    }
                }
            }
        }
    }
}
