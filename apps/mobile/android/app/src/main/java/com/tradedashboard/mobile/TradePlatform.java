package com.tradedashboard.mobile;

import android.content.Intent;
import android.database.sqlite.SQLiteDatabase;
import android.net.Uri;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.AtomicFile;
import androidx.biometric.BiometricManager;
import androidx.biometric.BiometricPrompt;
import androidx.core.content.ContextCompat;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.File;
import java.io.FileNotFoundException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import org.json.JSONObject;

@CapacitorPlugin(name = "TradePlatform")
public class TradePlatform extends Plugin {
    private final ExecutorService store = Executors.newSingleThreadExecutor();
    private SQLiteDatabase db;
    private NativeLLM llm;
    private volatile boolean unlocked;
    private interface Work { void run() throws Exception; }

    @Override public void load() {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) return;
        llm = new NativeLLM(getActivity());
        WebViewCompat.addWebMessageListener(bridge.getWebView(), "TradeLLM", java.util.Collections.singleton("https://trade.localhost"),
            (view, message, origin, mainFrame, reply) -> {
                if (mainFrame) llm.receive(message.getData(), reply);
            });
    }

    @Override protected void handleOnDestroy() {
        if (llm != null) llm.close();
        store.execute(() -> { if (db != null) db.close(); });
        store.shutdown();
    }

    private void task(PluginCall call, Work work) {
        store.execute(() -> {
            try { work.run(); }
            catch (Exception error) { call.reject("Native storage operation failed"); }
        });
    }

    private SQLiteDatabase db() {
        if (db == null) {
            db = SQLiteDatabase.openOrCreateDatabase(new File(getContext().getNoBackupFilesDir(), "workspace.sqlite"), null);
            db.enableWriteAheadLogging();
            db.execSQL("CREATE TABLE IF NOT EXISTS local_data (space TEXT NOT NULL, item TEXT NOT NULL, revision INTEGER NOT NULL, value TEXT NOT NULL, PRIMARY KEY(space,item))");
        }
        return db;
    }

    private String address(PluginCall call) {
        String space = call.getString("namespace", "");
        if (!space.matches("workspace|cache|outbox")) throw new IllegalArgumentException();
        return space;
    }

    private String key(PluginCall call, int limit) {
        String key = call.getString("key", "");
        if (key.isEmpty() || key.length() > limit) throw new IllegalArgumentException();
        return key;
    }

    @PluginMethod public void localRead(PluginCall call) {
        task(call, () -> {
            try (var cursor = db().rawQuery("SELECT revision,value FROM local_data WHERE space=? AND item=?",
                                          new String[]{address(call), key(call, 512)})) {
                boolean exists = cursor.moveToFirst();
                var result = new JSObject();
                result.put("revision", exists ? cursor.getLong(0) : 0);
                result.put("value", exists ? cursor.getString(1) : JSONObject.NULL);
                call.resolve(result);
            }
        });
    }

    @PluginMethod public void localCompareAndSet(PluginCall call) {
        task(call, () -> {
            var revision = call.getData().opt("revision");
            if (!(revision instanceof Integer || revision instanceof Long)) throw new IllegalArgumentException();
            long rev = ((Number) revision).longValue();
            var value = call.getString("value", "");
            if (rev < 0 || value.length() > 24_000_000) throw new IllegalArgumentException();
            String space = address(call), item = key(call, 512);
            boolean swapped;
            if (rev == 0) {
                try (var statement = db().compileStatement("INSERT OR IGNORE INTO local_data VALUES (?,?,1,?)")) {
                    statement.bindString(1, space); statement.bindString(2, item); statement.bindString(3, value);
                    swapped = statement.executeInsert() != -1;
                }
            } else {
                try (var statement = db().compileStatement("UPDATE local_data SET revision=revision+1,value=? WHERE space=? AND item=? AND revision=?")) {
                    statement.bindString(1, value); statement.bindString(2, space); statement.bindString(3, item); statement.bindLong(4, rev);
                    swapped = statement.executeUpdateDelete() == 1;
                }
            }
            call.resolve(new JSObject().put("swapped", swapped));
        });
    }

    private SecretKey vaultKey() throws Exception {
        var keys = KeyStore.getInstance("AndroidKeyStore");
        keys.load(null);
        String alias = "trade-dashboard-vault-v9";
        if (keys.containsAlias(alias)) return (SecretKey) keys.getKey(alias, null);
        var generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
            .setKeySize(256).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build());
        return generator.generateKey();
    }

    private AtomicFile vault(String key) {
        if (!key.matches("[A-Za-z0-9-]{1,120}")) throw new IllegalArgumentException();
        return new AtomicFile(new File(getContext().getNoBackupFilesDir(), "v9-" + key + ".sealed"));
    }

    private android.content.SharedPreferences settings() {
        return getContext().getSharedPreferences("trade-platform", android.content.Context.MODE_PRIVATE);
    }

    private boolean biometricEnabled() { return settings().getBoolean("biometric-lock", false); }

    @PluginMethod public void biometricStatus(PluginCall call) {
        boolean enabled = biometricEnabled();
        boolean locked = enabled && !unlocked && vault("session-refresh").getBaseFile().exists();
        call.resolve(new JSObject().put("enabled", enabled).put("locked", locked));
    }

    @PluginMethod public void biometricAuthenticate(PluginCall call) {
        var activity = getActivity();
        activity.runOnUiThread(() -> {
            int methods = BiometricManager.Authenticators.BIOMETRIC_WEAK;
            if (BiometricManager.from(activity).canAuthenticate(methods) != BiometricManager.BIOMETRIC_SUCCESS) {
                call.reject("No supported biometrics are enrolled on this device.");
                return;
            }
            var prompt = new BiometricPrompt(activity, ContextCompat.getMainExecutor(activity), new BiometricPrompt.AuthenticationCallback() {
                @Override public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                    Boolean enabled = call.getBoolean("enabled");
                    if (enabled != null) settings().edit().putBoolean("biometric-lock", enabled).apply();
                    unlocked = true;
                    call.resolve();
                }
                @Override public void onAuthenticationError(int code, CharSequence message) { call.reject(message.toString()); }
            });
            prompt.authenticate(new BiometricPrompt.PromptInfo.Builder().setTitle("Trade Dashboard")
                .setNegativeButtonText(activity.getString(android.R.string.cancel)).setAllowedAuthenticators(methods).build());
        });
    }

    @PluginMethod public void secretGet(PluginCall call) {
        task(call, () -> {
            String key = key(call, 120);
            var file = vault(key);
            if ("session-refresh".equals(key) && biometricEnabled() && !unlocked) {
                call.resolve(new JSObject().put("value", JSONObject.NULL));
                return;
            }
            byte[] bytes;
            try { bytes = file.readFully(); }
            catch (FileNotFoundException absent) { call.resolve(new JSObject().put("value", JSONObject.NULL)); return; }
            var cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, vaultKey(), new GCMParameterSpec(128, bytes, 0, 12));
            cipher.updateAAD(key.getBytes(StandardCharsets.UTF_8));
            var value = new String(cipher.doFinal(bytes, 12, bytes.length - 12), StandardCharsets.UTF_8);
            call.resolve(new JSObject().put("value", value));
        });
    }

    @PluginMethod public void secretSet(PluginCall call) {
        task(call, () -> {
            String key = key(call, 120);
            var file = vault(key);
            String value = call.getString("value");
            if (value == null) { file.delete(); call.resolve(); return; }
            byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
            if (bytes.length > 4_000_000) throw new IllegalArgumentException();
            var cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, vaultKey());
            cipher.updateAAD(key.getBytes(StandardCharsets.UTF_8));
            byte[] encrypted = cipher.doFinal(bytes);
            var out = file.startWrite();
            try { out.write(cipher.getIV()); out.write(encrypted); file.finishWrite(out); }
            catch (Exception error) { file.failWrite(out); throw error; }
            if ("session-refresh".equals(key)) unlocked = true;
            call.resolve();
        });
    }

    @PluginMethod public void browser(PluginCall call) {
        var uri = Uri.parse(call.getString("url", ""));
        var origin = Uri.parse(BuildConfig.GATEWAY);
        if (!"https".equals(uri.getScheme()) || origin.getHost() == null || !origin.getHost().equals(uri.getHost())
            || uri.getPort() != origin.getPort() || uri.getUserInfo() != null || !"/".equals(uri.getPath())
            || uri.getQueryParameter("desktop_auth") == null) {
            call.reject("Untrusted sign-in URL"); return;
        }
        try { getActivity().startActivity(new Intent(Intent.ACTION_VIEW, uri)); call.resolve(); }
        catch (Exception failure) { call.reject("Cannot open the system browser"); }
    }

    @PluginMethod public void webReady(PluginCall call) {
        getActivity().runOnUiThread(() -> {
            var activity = (MainActivity) getActivity();
            if (activity.updates != null) activity.updates.confirm();
            call.resolve();
        });
    }
}
