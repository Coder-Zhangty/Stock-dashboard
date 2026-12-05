package com.tradedashboard.mobile;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.os.Build;
import com.getcapacitor.BridgeActivity;
import android.os.Bundle;

public class MainActivity extends BridgeActivity {
    SignedWebUpdate updates;
    @Override public void onCreate(Bundle state) {
        registerPlugin(TradePlatform.class);
        super.onCreate(state);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            var alerts = new NotificationChannel("trade_alerts", getString(R.string.trade_alerts_channel), NotificationManager.IMPORTANCE_HIGH);
            alerts.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
            alerts.enableVibration(true);
            getSystemService(NotificationManager.class).createNotificationChannel(alerts);
        }
        updates = new SignedWebUpdate(this);
        updates.start();
    }
}
