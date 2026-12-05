package com.tradedashboard.mobile;

import android.app.Activity;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.AtomicFile;
import android.util.Base64;
import androidx.webkit.JavaScriptReplyProxy;
import org.json.JSONObject;
import java.io.File;
import java.io.FileNotFoundException;
import java.io.FileOutputStream;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.Arrays;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

final class NativeLLM {
    private static final int LIMIT = 2_000_000;
    private static final Set<String> RESERVED = new java.util.HashSet<>(Arrays.asList(
        "host", "cookie", "connection", "content-length", "transfer-encoding", "origin", "referer"));
    private final Activity app;
    private final ExecutorService vault = Executors.newSingleThreadExecutor();
    private final ExecutorService requests = Executors.newFixedThreadPool(6);
    private final ScheduledExecutorService timer = Executors.newSingleThreadScheduledExecutor();
    private final ConcurrentHashMap<String, Transfer> active = new ConcurrentHashMap<>();

    private static final class Transfer {
        volatile HttpURLConnection connection;
        volatile boolean cancelled;
        void cancel() {
            cancelled = true;
            if (connection != null) connection.disconnect();
        }
    }

    NativeLLM(Activity app) { this.app = app; }

    void receive(String raw, JavaScriptReplyProxy reply) {
        if (raw == null || raw.length() > LIMIT + 100_000) return;
        try {
            var body = new JSONObject(raw);
            String id = body.getString("id");
            if (!id.matches("[a-f0-9-]{36}")) return;
            switch (body.getString("operation")) {
                case "vault":
                    vault.execute(() -> vault(body, reply, id));
                    break;
                case "request":
                    var transfer = new Transfer();
                    if (active.size() >= 16 || active.putIfAbsent(id, transfer) != null) send(reply, id, "error", "Device request limit reached");
                    else requests.execute(() -> request(body, reply, id, transfer));
                    break;
                case "cancel":
                    Transfer current = active.get(id);
                    if (current != null) current.cancel();
                    break;
                default:
                    send(reply, id, "error", "Unknown device request");
            }
        } catch (Exception ignored) {}
    }

    private void send(JavaScriptReplyProxy reply, String id, Object... fields) {
        try {
            var json = new JSONObject().put("id", id);
            for (int i = 0; i < fields.length; i += 2) json.put((String) fields[i], fields[i + 1]);
            app.runOnUiThread(() -> reply.postMessage(json.toString()));
        } catch (Exception ignored) {}
    }

    private SecretKey vaultKey() throws Exception {
        var keys = KeyStore.getInstance("AndroidKeyStore");
        keys.load(null);
        String alias = "trade-ai-vault";
        if (keys.containsAlias(alias)) return (SecretKey) keys.getKey(alias, null);
        var key = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        key.init(new KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
            .setKeySize(256).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build());
        return key.generateKey();
    }

    private void vault(JSONObject message, JavaScriptReplyProxy reply, String id) {
        try {
            String owner = message.getString("owner");
            if (!owner.matches("[a-f0-9]{32}|aurora-admin")) throw new IllegalArgumentException();
            var file = new AtomicFile(new File(app.getNoBackupFilesDir(), "llm-" + owner + ".sealed"));
            var cipher = Cipher.getInstance("AES/GCM/NoPadding");
            byte[] identity = owner.getBytes(StandardCharsets.UTF_8);
            if (message.has("payload")) {
                byte[] payload = message.getString("payload").getBytes(StandardCharsets.UTF_8);
                if (payload.length > LIMIT) throw new IllegalArgumentException();
                cipher.init(Cipher.ENCRYPT_MODE, vaultKey());
                cipher.updateAAD(identity);
                byte[] nonce = cipher.getIV();
                byte[] bytes = cipher.doFinal(payload);
                FileOutputStream out = file.startWrite();
                try { out.write(nonce); out.write(bytes); file.finishWrite(out); }
                catch (Exception failure) { file.failWrite(out); throw failure; }
                send(reply, id, "done", true);
            } else {
                byte[] bytes = file.readFully();
                cipher.init(Cipher.DECRYPT_MODE, vaultKey(), new GCMParameterSpec(128, bytes, 0, 12));
                cipher.updateAAD(identity);
                String payload = new String(cipher.doFinal(bytes, 12, bytes.length - 12), StandardCharsets.UTF_8);
                send(reply, id, "done", true, "vault", payload);
            }
        } catch (FileNotFoundException absent) {
            if (message.has("payload")) send(reply, id, "error", "Keystore is unavailable");
            else send(reply, id, "done", true);
        } catch (Exception failure) {
            send(reply, id, "error", "Keystore is unavailable");
        }
    }

    private void request(JSONObject message, JavaScriptReplyProxy reply, String id, Transfer transfer) {
        int timeout = Math.max(2000, Math.min(90000, message.optInt("timeout", 30000)));
        var deadline = timer.schedule(transfer::cancel, timeout, TimeUnit.MILLISECONDS);
        try {
            URI uri = new URI(message.getString("url"));
            String method = message.getString("method");
            String host = uri.getHost();
            boolean loopback = "localhost".equals(host) || "127.0.0.1".equals(host) || "[::1]".equals(host);
            if (host == null || uri.getRawUserInfo() != null || uri.getRawFragment() != null ||
                !("https".equals(uri.getScheme()) || loopback && "http".equals(uri.getScheme())) ||
                !("GET".equals(method) || "POST".equals(method))) throw new IllegalArgumentException();
            var connection = (HttpURLConnection) uri.toURL().openConnection(java.net.Proxy.NO_PROXY);
            transfer.connection = connection;
            if (transfer.cancelled) throw new SocketTimeoutException();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(timeout);
            connection.setReadTimeout(timeout);
            connection.setUseCaches(false);
            connection.setRequestMethod(method);
            var headers = message.getJSONObject("headers");
            var names = headers.keys();
            while (names.hasNext()) {
                String name = names.next();
                String canonical = name.toLowerCase(java.util.Locale.ROOT);
                if (RESERVED.contains(canonical) || canonical.startsWith("proxy-")) throw new IllegalArgumentException();
                connection.setRequestProperty(name, headers.getString(name));
            }
            if ("POST".equals(method)) {
                byte[] body = message.getString("body").getBytes(StandardCharsets.UTF_8);
                if (body.length > LIMIT) throw new IllegalArgumentException();
                connection.setDoOutput(true);
                try (var output = connection.getOutputStream()) { output.write(body); }
            }
            int status = connection.getResponseCode();
            String type = connection.getContentType();
            if (status >= 200 && status < 300) {
                int size = 0;
                try (var stream = connection.getInputStream()) {
                    var buffer = new byte[8192];
                    int length;
                    while (!transfer.cancelled && (length = stream.read(buffer)) > 0) {
                        size += length;
                        if (size > LIMIT) throw new IllegalArgumentException();
                        send(reply, id, "status", status, "type", type, "bytes",
                            Base64.encodeToString(buffer, 0, length, Base64.NO_WRAP));
                    }
                }
            }
            if (transfer.cancelled) throw new SocketTimeoutException();
            send(reply, id, "status", status, "type", type, "done", true);
        } catch (Exception failure) {
            send(reply, id, "error", transfer.cancelled || failure instanceof SocketTimeoutException ? "timeout" : "network");
        } finally {
            deadline.cancel(false);
            active.remove(id);
            if (transfer.connection != null) transfer.connection.disconnect();
        }
    }

    void close() {
        active.values().forEach(Transfer::cancel);
        requests.shutdownNow();
        vault.shutdown();
        timer.shutdownNow();
    }
}
