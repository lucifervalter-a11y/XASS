package org.xass.status;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

final class Studio {
    static final int BACK = 0xff0a0a0d, CARD = 0xff1a1a20, MUTED = 0xffb0b0bc,
        BLUE = 0xff375fce, PINK = 0xffd93462;
    private final Activity host;
    Studio(Activity activity) { host = activity; }
    int dp(int value) { return Math.round(value * host.getResources().getDisplayMetrics().density); }
    GradientDrawable fill(int first, int last, int radius) {
        GradientDrawable bg = new GradientDrawable(GradientDrawable.Orientation.TL_BR, new int[] { first, last });
        bg.setCornerRadius(dp(radius));
        return bg;
    }
    LinearLayout page() {
        host.getWindow().setStatusBarColor(BACK);
        host.getWindow().setNavigationBarColor(BACK);
        ScrollView scroll = new ScrollView(host);
        scroll.setBackgroundColor(BACK);
        scroll.setFillViewport(true);
        scroll.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        LinearLayout form = new LinearLayout(host);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(18), dp(18), dp(18), dp(32));
        scroll.addView(form);
        host.setContentView(scroll);
        return form;
    }
    LinearLayout panel(LinearLayout parent, int first, int last) {
        LinearLayout child = new LinearLayout(host);
        child.setOrientation(LinearLayout.VERTICAL);
        child.setBackground(fill(first, last, 24));
        child.setPadding(dp(18), dp(15), dp(18), dp(19));
        attach(parent, child, 14);
        return child;
    }
    void attach(LinearLayout parent, View view, int gap) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.topMargin = dp(gap);
        parent.addView(view, params);
    }
    TextView label(LinearLayout parent, String text, int size, int color, boolean bold) {
        TextView element = new TextView(host);
        element.setText(text);
        element.setTextSize(size);
        element.setTextColor(color);
        if (bold) element.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        element.setLetterSpacing(bold ? -0.02f : 0);
        element.setLineSpacing(dp(2), 1);
        attach(parent, element, 6);
        return element;
    }
    Button action(LinearLayout parent, String title, int tint, View.OnClickListener action) {
        Button button = new Button(host);
        button.setText(title);
        button.setTextSize(15);
        button.setAllCaps(false);
        button.setGravity(Gravity.CENTER);
        button.setTextColor(new android.content.res.ColorStateList(
                new int[][] { new int[] {-android.R.attr.state_enabled}, new int[]{} },
                new int[] { 0x8cffffff, Color.WHITE }));
        button.setBackground(new android.graphics.drawable.RippleDrawable(
            android.content.res.ColorStateList.valueOf(0x33ffffff), fill(tint,tint,25), null));
        button.setMinHeight(dp(48));
        button.setOnClickListener(action);
        attach(parent, button, 10);
        return button;
    }
}
