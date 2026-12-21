package de.jonathan.universalscreentime;

import android.content.Context;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.provider.Settings;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

/** Full-screen blocking overlay shown on top of blocked apps. */
public final class OverlayController {
    private final Context context;
    private final WindowManager wm;
    private FrameLayout root;
    private TextView titleView;
    private TextView timeView;
    private TextView subView;
    private boolean showing;

    public OverlayController(Context context) {
        this.context = context.getApplicationContext();
        this.wm = (WindowManager) this.context.getSystemService(Context.WINDOW_SERVICE);
    }

    public boolean canDraw() {
        return Settings.canDrawOverlays(context);
    }

    public void show(String title, String timeText, String subtitle) {
        if (!canDraw()) {
            hide();
            return;
        }
        if (root == null) {
            build();
        }
        titleView.setText(title);
        timeView.setText(timeText);
        subView.setText(subtitle);
        if (!showing) {
            WindowManager.LayoutParams lp = new WindowManager.LayoutParams(
                    WindowManager.LayoutParams.MATCH_PARENT,
                    WindowManager.LayoutParams.MATCH_PARENT,
                    WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                    WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
                            | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS
                            | WindowManager.LayoutParams.FLAG_FULLSCREEN
                            | WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
                    PixelFormat.TRANSLUCENT);
            lp.gravity = Gravity.TOP | Gravity.START;
            if (android.os.Build.VERSION.SDK_INT >= 30) {
                lp.layoutInDisplayCutoutMode =
                        WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS;
            }
            try {
                wm.addView(root, lp);
                showing = true;
            } catch (Exception e) {
                showing = false;
            }
        }
    }

    public void hide() {
        if (showing && root != null) {
            try {
                wm.removeView(root);
            } catch (Exception ignored) {
                // View already detached.
            }
        }
        showing = false;
    }

    private void build() {
        FrameLayout frame = new FrameLayout(context);
        frame.setBackgroundColor(Color.parseColor("#F20B0F14"));
        frame.setClickable(true);
        frame.setOnTouchListener((v, event) -> true);

        LinearLayout box = new LinearLayout(context);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setPadding(Util.dp(context, 28), Util.dp(context, 28),
                Util.dp(context, 28), Util.dp(context, 28));

        titleView = new TextView(context);
        titleView.setTextColor(Color.parseColor("#9AA4AF"));
        titleView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 20);
        titleView.setGravity(Gravity.CENTER);
        titleView.setLetterSpacing(0.08f);

        timeView = new TextView(context);
        timeView.setTextColor(Color.WHITE);
        timeView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 64);
        timeView.setGravity(Gravity.CENTER);
        timeView.setPadding(0, Util.dp(context, 16), 0, Util.dp(context, 16));

        subView = new TextView(context);
        subView.setTextColor(Color.parseColor("#C7D0DA"));
        subView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        subView.setGravity(Gravity.CENTER);
        subView.setLineSpacing(0, 1.25f);

        box.addView(titleView);
        box.addView(timeView);
        box.addView(subView);
        frame.addView(box, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.WRAP_CONTENT,
                FrameLayout.LayoutParams.WRAP_CONTENT,
                Gravity.CENTER));
        root = frame;
    }
}
