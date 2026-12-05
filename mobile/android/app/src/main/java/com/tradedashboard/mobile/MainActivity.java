package com.tradedashboard.mobile;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.view.WindowInsets;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;
import java.util.Collections;

public final class MainActivity extends Activity {
    private static final String ORIGIN = "https://trading.hyeroomy.com";
    private WebView page;
    private NativeLLM llm;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        page = new WebView(this);
        setContentView(page);
        if (Build.VERSION.SDK_INT >= 35) {
            page.setOnApplyWindowInsetsListener((view, insets) -> {
                var bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
                return insets;
            });
        }
        page.getSettings().setJavaScriptEnabled(true);
        page.getSettings().setDomStorageEnabled(true);
        page.getSettings().setAllowFileAccess(false);
        page.getSettings().setAllowContentAccess(false);
        page.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (!request.isForMainFrame() || trusted(uri)) return false;
                if ("https".equals(uri.getScheme())) {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); }
                    catch (android.content.ActivityNotFoundException ignored) {}
                }
                return true;
            }
        });
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            llm = new NativeLLM(this);
            WebViewCompat.addWebMessageListener(page, "TradeLLM", Collections.singleton(ORIGIN),
                (view, message, origin, mainFrame, reply) -> {
                    if (mainFrame && trusted(origin)) llm.receive(message.getData(), reply);
                });
        }
        page.loadUrl(ORIGIN);
    }

    private static boolean trusted(Uri uri) {
        return "https".equals(uri.getScheme()) && "trading.hyeroomy.com".equals(uri.getHost()) &&
            (uri.getPort() == -1 || uri.getPort() == 443);
    }

    @Override public void onDestroy() {
        if (llm != null) llm.close();
        page.destroy();
        super.onDestroy();
    }
}
