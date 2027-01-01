package app.codingbot.console;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ContentValues;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import android.provider.MediaStore;
import android.text.InputType;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.MimeTypeMap;
import android.webkit.PermissionRequest;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebBackForwardList;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;

/**
 * One full-screen WebView showing the console on one host: the one built in (R.string.built_in_host), or, when the
 * build has none, the one the person typed. Two native screens can lie over it: "cannot connect", and the entry
 * screen with one text box (the console's address, or a login link). A console on a tailnet name is loaded once the
 * phone's Tailscale is connected ("Tailscale", below).
 */
public final class MainActivity extends Activity {
    private static final int REQ_FILE = 1;
    private static final int REQ_CAMERA = 2;
    private static final int REQ_MIC = 3;
    /** The page writes its formulas as MathML (console/zcb_console/static/js/math.js), which Chromium draws from 109 on. */
    private static final int MIN_WEBVIEW_MAJOR = 109;
    private static final String PREF_HOST = "host";
    private static final String STATE_CAMERA = "camera_uri";
    private static final long RENDER_RETRY_MS = 30_000;
    /** When a renderer last died (elapsedRealtime, 0 = never); static so it survives recreate(). */
    private static long lastRenderGone;
    private static final String TAILSCALE = "com.tailscale.ipn";
    /** How long Tailscale is given to connect without its app being opened. */
    private static final long VPN_WAIT_MS = 8_000;
    /** From the VPN's appearing to the load: a load under way while the phone's network changes is broken off. */
    private static final long VPN_SETTLE_MS = 1_000;
    /** The Tailscale app is opened by itself once for each start of our process, never again. */
    private static boolean tailscaleOpened;

    private boolean builtIn;
    /** The app's host; null until the person has given one (a build without its own). */
    private String host;
    private FrameLayout root;
    /** Null while there is no host yet, and once its renderer has died. */
    private WebView web;
    /** "Cannot connect", and the wait for Tailscale. */
    private View errorView;
    private TextView errorText;
    private Button tailscaleButton;
    /** The entry screen while it is shown, else null. */
    private View entryView;
    private boolean mainFrameFailed;
    private boolean resumed;

    /** The load that waits for Tailscale, else null: for a VPN ({@link #vpnWatch}), or for the person to come back. */
    private Runnable wanted;
    private ConnectivityManager.NetworkCallback vpnWatch;
    private final Handler clock = new Handler(Looper.getMainLooper());

    private ValueCallback<Uri[]> fileCallback;
    private Uri cameraUri;
    /** The page's request for the microphone, while the phone's own permission dialog is open. */
    private PermissionRequest micRequest;

    // ---- lifecycle -------------------------------------------------------------------------

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        host = getString(R.string.built_in_host);
        builtIn = !host.isEmpty();
        if (!builtIn) host = preferences().getString(PREF_HOST, null);

        root = new FrameLayout(this);
        errorView = buildErrorView();
        errorView.setVisibility(View.GONE);
        root.addView(errorView, fill());
        setContentView(root);

        if (saved != null) {
            String pending = saved.getString(STATE_CAMERA);
            if (pending != null) cameraUri = Uri.parse(pending); // cleaned up in onActivityResult
        } else {
            warnIfOldWebView();
        }
        // After a restart by the system, or for the other theme, the link that once started the app is used up.
        String link = saved == null ? linkFrom(getIntent()) : null;
        if (host == null) {
            showEntry(true);
            return;
        }
        createWebView();
        // Restoring loads the page at once, which cannot work yet when the VPN is missing: then as a new start.
        WebBackForwardList restored = saved == null || vpnMissing() ? null : web.restoreState(saved);
        if (restored != null && restored.getSize() > 0) return;
        if (link != null) open(link);
        else if (signedOut()) showEntry(false);
        else open(home());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        String link = linkFrom(intent);
        if (link != null) open(link);
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        if (web != null) web.onResume();
        if (wanted != null && vpnWatch == null) reach(wanted); // back from the Tailscale app
    }

    @Override
    protected void onPause() {
        resumed = false;
        CookieManager.getInstance().flush();
        if (web != null) web.onPause();
        super.onPause();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        if (web != null) web.saveState(out);
        if (cameraUri != null) out.putString(STATE_CAMERA, cameraUri.toString());
    }

    @Override
    protected void onDestroy() {
        forgetWanted();
        dropWebView();
        super.onDestroy();
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            if (entryView != null) {
                if (web != null && web.getUrl() != null) { // opened from "cannot connect": back to that
                    hideEntry();
                    return true;
                }
            } else if (web != null && web.canGoBack()) {
                forgetWanted();
                mainFrameFailed = false;
                errorView.setVisibility(View.GONE);
                web.goBack();
                return true;
            }
        }
        return super.onKeyDown(keyCode, event);
    }

    // ---- the host, and links to it ------------------------------------------------------------

    private SharedPreferences preferences() {
        return getSharedPreferences("console", MODE_PRIVATE);
    }

    private String home() {
        return "https://" + host + "/";
    }

    /** No cookie at all for the host: nobody has signed in on this phone (or signed out, or let it run out). */
    private boolean signedOut() {
        String cookies = CookieManager.getInstance().getCookie(home());
        return cookies == null || cookies.trim().isEmpty();
    }

    /** Load an address of the app's host, over whatever is shown. */
    private void open(String url) {
        hideEntry();
        reach(() -> {
            if (web == null) createWebView(); // its renderer had died, or the host is another one now
            mainFrameFailed = false; // a "cannot connect" screen stays until the new load finishes cleanly
            web.loadUrl(url);
        });
    }

    /**
     * The address another app handed over, or null: an opened link of the app's host (VIEW), or the first link of
     * the app's host in a shared text (SEND). A shared text without one gets a short message.
     */
    private String linkFrom(Intent intent) {
        if (intent == null) return null;
        // Started again from the recent apps, with the intent that started it before: a login link works only once.
        if ((intent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0) return null;
        if (Intent.ACTION_VIEW.equals(intent.getAction())) {
            String data = intent.getDataString();
            return Names.sameSite(data, host) ? data : null;
        }
        if (Intent.ACTION_SEND.equals(intent.getAction())) {
            String link = host == null ? null : Names.linkIn(intent.getCharSequenceExtra(Intent.EXTRA_TEXT), host);
            if (link == null) toast(getString(R.string.not_this_console));
            return link;
        }
        return null;
    }

    private void openInBrowser(Uri uri) {
        String scheme = uri.getScheme();
        if (!"https".equalsIgnoreCase(scheme) && !"http".equalsIgnoreCase(scheme)) return;
        Intent i = new Intent(Intent.ACTION_VIEW, uri);
        i.addCategory(Intent.CATEGORY_BROWSABLE);
        try {
            startActivity(i);
        } catch (ActivityNotFoundException e) {
            toast(getString(R.string.no_app));
        }
    }

    // ---- Tailscale -----------------------------------------------------------------------------

    /** The app's host is a tailnet name and the phone has no VPN up: the page cannot load. */
    @SuppressWarnings("deprecation") // getAllNetworks: the one way to look at all of them at once
    private boolean vpnMissing() {
        if (!Names.isTailnet(host)) return false;
        ConnectivityManager phone = getSystemService(ConnectivityManager.class);
        for (Network network : phone.getAllNetworks()) {
            NetworkCapabilities its = phone.getNetworkCapabilities(network);
            if (its != null && its.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return false;
        }
        return true;
    }

    /** What starts the Tailscale app, or null when it is not installed. */
    private Intent tailscale() {
        return getPackageManager().getLaunchIntentForPackage(TAILSCALE);
    }

    /**
     * Run {@code load} when the host can be reached: at once, but with {@link #vpnMissing} Tailscale is first asked
     * to connect, which it does without showing itself. When no VPN has come up after VPN_WAIT_MS its app is
     * opened, and this is done again when the person comes back.
     */
    private void reach(Runnable load) {
        forgetWanted();
        if (!vpnMissing() || tailscale() == null) {
            load.run();
            return;
        }
        wanted = load;
        errorText.setText(R.string.tailscale_connecting);
        errorView.setVisibility(View.VISIBLE);
        vpnWatch = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network network) {
                if (vpnWatch != this) return;
                clock.removeCallbacksAndMessages(null);
                clock.postDelayed(MainActivity.this::loadWanted, VPN_SETTLE_MS);
            }
        };
        getSystemService(ConnectivityManager.class).registerNetworkCallback(new NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_VPN)
                .removeCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) // every new request has it
                .build(), vpnWatch, clock);
        clock.postDelayed(this::noVpnCame, VPN_WAIT_MS);
        sendBroadcast(new Intent(TAILSCALE + ".CONNECT_VPN")
                .setClassName(TAILSCALE, TAILSCALE + ".IPNReceiver")
                .addFlags(Intent.FLAG_INCLUDE_STOPPED_PACKAGES));
    }

    private void noVpnCame() {
        if (tailscaleOpened) {
            loadWanted(); // and it says "cannot connect", with the button
        } else if (resumed) {
            tailscaleOpened = true;
            openTailscale(wanted);
        } else {
            stopWatch(); // out of sight, where nothing may be opened: again in onResume
        }
    }

    /** Show the Tailscale app; {@code load} waits until the person is back (onResume). */
    private void openTailscale(Runnable load) {
        forgetWanted();
        wanted = load;
        Intent app = tailscale();
        try {
            if (app != null) startActivity(app);
            else loadWanted();
        } catch (ActivityNotFoundException | SecurityException e) {
            loadWanted();
        }
    }

    private void loadWanted() {
        Runnable load = wanted;
        forgetWanted();
        if (load != null) load.run();
    }

    private void forgetWanted() {
        stopWatch();
        wanted = null;
    }

    private void stopWatch() {
        clock.removeCallbacksAndMessages(null);
        if (vpnWatch == null) return;
        getSystemService(ConnectivityManager.class).unregisterNetworkCallback(vpnWatch);
        vpnWatch = null;
    }

    // ---- the entry screen ----------------------------------------------------------------------

    /**
     * One text box and one button. {@code address}: for the console's address or a login link, whose host becomes
     * the app's (only in a build without a host of its own). Otherwise for a login link of the app's host, with
     * "skip".
     */
    private void showEntry(boolean address) {
        hideEntry();
        if (wanted != null) { // the address is being changed while Tailscale is waited for
            forgetWanted();
            showOffline();
        }
        LinearLayout box = column();
        box.addView(message(address ? getString(R.string.address_message) : getString(R.string.sign_in_message, host)));

        EditText input = new EditText(this);
        input.setHint(R.string.address_hint);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setImeOptions(EditorInfo.IME_ACTION_GO);
        input.setOnEditorActionListener((v, action, event) -> {
            if (action != EditorInfo.IME_ACTION_GO) return false;
            entered(input.getText().toString(), address);
            return true;
        });
        box.addView(input, below(ViewGroup.LayoutParams.MATCH_PARENT));

        box.addView(button(R.string.open, v -> entered(input.getText().toString(), address)), below());
        if (!address) {
            box.addView(button(R.string.skip, v -> open(home())), below());
            if (!builtIn) box.addView(button(R.string.change_address, v -> showEntry(true)), below());
        }
        entryView = box;
        root.addView(box, fill());
    }

    private void hideEntry() {
        if (entryView == null) return;
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(entryView.getWindowToken(), 0);
        root.removeView(entryView);
        entryView = null;
    }

    private void entered(String text, boolean address) {
        String link = address ? Names.linkIn(Names.typed(text), null) : Names.linkIn(text, host);
        if (link == null) {
            toast(getString(address ? R.string.not_an_address : R.string.not_this_console));
            return;
        }
        if (address && !Names.sameSite(link, host)) {
            dropWebView(); // with its history: the back key must not lead to the host of before
            host = Names.hostOf(link);
            preferences().edit().putString(PREF_HOST, host).apply();
        }
        if (address && Names.isHome(link) && signedOut()) showEntry(false); // the login link comes next
        else open(link);
    }

    // ---- WebView setup ---------------------------------------------------------------------

    private void createWebView() {
        web = new WebView(this); // the activity's theme (light or dark) is what the page sees as prefers-color-scheme
        web.setBackgroundColor(getColor(R.color.background)); // white otherwise, until the page paints
        root.addView(web, 0, fill());

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setGeolocationEnabled(false);
        s.setSupportMultipleWindows(false); // target=_blank goes through shouldOverrideUrlLoading
        s.setJavaScriptCanOpenWindowsAutomatically(false);

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(web, false);

        web.setWebViewClient(new Client());
        web.setWebChromeClient(new Chrome());
        web.setDownloadListener(this::download);
    }

    /** The WebView goes, and what the page was waiting for is answered. */
    private void dropWebView() {
        if (web == null) return;
        deliverFiles(null);
        answerMic(false);
        root.removeView(web);
        web.destroy();
        web = null;
    }

    private final class Client extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            String url = request.getUrl().toString();
            if (Names.sameSite(url, host)) return false;
            if (request.isForMainFrame()) openInBrowser(request.getUrl());
            return true; // never in the WebView
        }

        @Override
        public void onPageStarted(WebView view, String url, Bitmap favicon) {
            // Belt and braces for paths that skip shouldOverrideUrlLoading.
            if (!Names.sameSite(url, host) && !"about:blank".equals(url)) {
                view.stopLoading();
            }
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            errorView.setVisibility(mainFrameFailed ? View.VISIBLE : View.GONE);
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request.isForMainFrame()) showOffline();
        }

        @Override
        public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse response) {
            if (request.isForMainFrame() && response.getStatusCode() >= 500) showOffline();
        }

        @Override
        public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
            handler.cancel(); // never proceed past a certificate error
            showOffline();
        }

        @Override
        public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            // The page's renderer died (often killed for memory): start over instead of crashing.
            // A second death within RENDER_RETRY_MS shows "cannot connect"; its button rebuilds then.
            root.removeView(view);
            if (view == web) web = null;
            fileCallback = null; // belonged to the dead page
            micRequest = null;
            view.destroy();
            long now = SystemClock.elapsedRealtime();
            boolean again = lastRenderGone != 0 && now - lastRenderGone < RENDER_RETRY_MS;
            lastRenderGone = now;
            if (again) showOffline();
            else recreate();
            return true;
        }
    }

    // ---- "cannot connect" --------------------------------------------------------------------

    private void showOffline() {
        mainFrameFailed = true;
        boolean tailnet = Names.isTailnet(host);
        boolean installed = tailnet && tailscale() != null;
        errorText.setText(tailnet && !installed ? R.string.needs_tailscale : R.string.offline_message);
        tailscaleButton.setVisibility(installed ? View.VISIBLE : View.GONE);
        errorView.setVisibility(View.VISIBLE);
    }

    private View buildErrorView() {
        LinearLayout box = column();
        errorText = message(getString(R.string.offline_message));
        box.addView(errorText);
        box.addView(button(R.string.retry, v -> reach(wanted != null ? wanted : this::loadAgain)), below());
        tailscaleButton = button(R.string.open_tailscale, v -> openTailscale(wanted != null ? wanted : this::loadAgain));
        tailscaleButton.setVisibility(View.GONE);
        box.addView(tailscaleButton, below());
        if (!builtIn) box.addView(button(R.string.change_address, v -> showEntry(true)), below());
        return box;
    }

    private void loadAgain() {
        if (web == null) { // the renderer died twice in a row: build a fresh WebView
            recreate();
            return;
        }
        mainFrameFailed = false; // the view stays until the new load finishes cleanly
        if (Names.sameSite(web.getUrl(), host)) web.reload();
        else web.loadUrl(home());
    }

    // ---- the native screens' parts --------------------------------------------------------------

    private int dp(int size) {
        return Math.round(size * getResources().getDisplayMetrics().density);
    }

    private LinearLayout column() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setPadding(dp(24), dp(24), dp(24), dp(24));
        box.setBackgroundColor(getColor(R.color.background));
        box.setClickable(true); // swallow taps meant for the page underneath
        return box;
    }

    private TextView message(String text) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(18);
        view.setTextColor(getColor(R.color.text));
        view.setGravity(Gravity.CENTER);
        return view;
    }

    private Button button(int text, View.OnClickListener action) {
        Button view = new Button(this);
        view.setText(text);
        view.setOnClickListener(action);
        return view;
    }

    private static FrameLayout.LayoutParams fill() {
        return new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
    }

    private LinearLayout.LayoutParams below() {
        return below(ViewGroup.LayoutParams.WRAP_CONTENT);
    }

    private LinearLayout.LayoutParams below(int width) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(width, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(16);
        return lp;
    }

    private void toast(String text) {
        Toast.makeText(this, text, Toast.LENGTH_LONG).show();
    }

    // ---- old WebView -----------------------------------------------------------------------

    private void warnIfOldWebView() {
        PackageInfo p = WebView.getCurrentWebViewPackage();
        if (p == null || p.versionName == null) return;
        int major;
        try {
            major = Integer.parseInt(p.versionName.trim().split("\\.", 2)[0]);
        } catch (NumberFormatException e) {
            return;
        }
        if (major < MIN_WEBVIEW_MAJOR) {
            new AlertDialog.Builder(this)
                    .setMessage(R.string.old_webview)
                    .setPositiveButton(R.string.ok, null)
                    .show();
        }
    }

    // ---- uploads and the microphone --------------------------------------------------------------

    private final class Chrome extends WebChromeClient {
        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
            deliverFiles(null); // never leave an earlier one waiting
            fileCallback = callback;

            Intent pick = params.createIntent();
            pick.addCategory(Intent.CATEGORY_OPENABLE);
            if (params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) {
                pick.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
            }

            if (Build.VERSION.SDK_INT < 29) {
                // Android 8-9: creating the photo record needs a storage permission we do not ask
                // for, so there is no "take a photo"; most pickers there offer the camera themselves.
                startPicker(pick);
                return true;
            }
            final boolean[] chosen = {false};
            AlertDialog dialog = new AlertDialog.Builder(MainActivity.this)
                    .setTitle(R.string.choose_title)
                    .setItems(new CharSequence[]{getString(R.string.take_photo), getString(R.string.pick_file)},
                            (d, which) -> {
                                chosen[0] = true;
                                if (which == 0) startCamera();
                                else startPicker(pick);
                            })
                    .create();
            // Back, a tap outside, or anything else that closes it without a choice: answer null.
            dialog.setOnDismissListener(d -> {
                if (!chosen[0]) deliverFiles(null);
            });
            dialog.show();
            return true;
        }

        /**
         * The page wants the microphone (a voice message). Granted to this site only, for audio capture only,
         * and only once the person has said yes in the phone's own dialog (asked the first time, remembered by
         * the system afterwards). Anything else the page could ask for (camera, MIDI, protected media) is refused.
         */
        @Override
        public void onPermissionRequest(PermissionRequest request) {
            answerMic(false); // never leave an earlier one waiting
            String[] wanted = request.getResources();
            Uri origin = request.getOrigin();
            boolean audioOnly = wanted != null && wanted.length == 1
                    && PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(wanted[0]);
            if (!audioOnly || origin == null || !Names.sameSite(origin.toString(), host)) {
                request.deny();
                return;
            }
            micRequest = request;
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                answerMic(true);
            } else {
                requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_MIC);
            }
        }

        @Override
        public void onPermissionRequestCanceled(PermissionRequest request) {
            if (request == micRequest) micRequest = null;
        }
    }

    /** Answer the page's waiting microphone request, if there is one. */
    private void answerMic(boolean granted) {
        PermissionRequest request = micRequest;
        micRequest = null;
        if (request == null) return;
        if (granted) request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        else request.deny();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQ_MIC) return;
        answerMic(grantResults.length == 1 && grantResults[0] == PackageManager.PERMISSION_GRANTED);
    }

    private void startPicker(Intent pick) {
        try {
            startActivityForResult(pick, REQ_FILE);
        } catch (ActivityNotFoundException e) {
            toast(getString(R.string.no_app));
            deliverFiles(null);
        }
    }

    /** The photos' folder in the phone's Pictures: the app's name. */
    private String photoFolder() {
        return Names.clean(getString(R.string.app_name));
    }

    /** Camera writes into a MediaStore record we create first; no storage permission, no FileProvider. */
    private void startCamera() {
        ContentValues v = new ContentValues();
        v.put(MediaStore.MediaColumns.DISPLAY_NAME, "IMG_" + System.currentTimeMillis() + ".jpg");
        v.put(MediaStore.MediaColumns.MIME_TYPE, "image/jpeg");
        if (Build.VERSION.SDK_INT >= 29) {
            v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_PICTURES + "/" + photoFolder());
        }
        Uri out;
        try {
            out = getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, v);
        } catch (RuntimeException e) {
            out = null;
        }
        if (out == null) {
            toast(getString(R.string.camera_failed));
            deliverFiles(null);
            return;
        }
        cameraUri = out;
        Intent i = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
        i.putExtra(MediaStore.EXTRA_OUTPUT, out);
        i.setClipData(ClipData.newRawUri("", out));
        i.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION);
        try {
            startActivityForResult(i, REQ_CAMERA);
        } catch (ActivityNotFoundException | SecurityException e) {
            deleteQuietly(out);
            cameraUri = null;
            toast(getString(R.string.no_app));
            deliverFiles(null);
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_CAMERA) {
            Uri photo = cameraUri;
            cameraUri = null;
            Uri[] result = null;
            if (photo != null) {
                if (resultCode == RESULT_OK && hasContent(photo)) {
                    if (fileCallback != null) result = new Uri[]{photo};
                    else toast(getString(R.string.photo_saved_not_sent, photoFolder())); // the page that asked is gone
                } else {
                    deleteQuietly(photo); // cancelled or failed: drop the empty record
                }
            }
            deliverFiles(result);
        } else if (requestCode == REQ_FILE) {
            deliverFiles(resultCode == RESULT_OK ? urisFrom(data) : null);
        } else {
            super.onActivityResult(requestCode, resultCode, data);
        }
    }

    private static Uri[] urisFrom(Intent data) {
        if (data == null) return null;
        List<Uri> uris = new ArrayList<>();
        ClipData clip = data.getClipData();
        if (clip != null) {
            for (int i = 0; i < clip.getItemCount(); i++) {
                Uri u = clip.getItemAt(i).getUri();
                if (u != null) uris.add(u);
            }
        }
        if (uris.isEmpty() && data.getData() != null) uris.add(data.getData());
        return uris.isEmpty() ? null : uris.toArray(new Uri[0]);
    }

    /** Answers the page's waiting file input, if there is one, exactly once (null means cancelled). */
    private void deliverFiles(Uri[] result) {
        ValueCallback<Uri[]> cb = fileCallback;
        fileCallback = null;
        if (cb != null) cb.onReceiveValue(result);
    }

    private boolean hasContent(Uri uri) {
        try (ParcelFileDescriptor fd = getContentResolver().openFileDescriptor(uri, "r")) {
            return fd != null && fd.getStatSize() > 0;
        } catch (Exception e) {
            return false;
        }
    }

    private void deleteQuietly(Uri uri) {
        try {
            getContentResolver().delete(uri, null, null);
        } catch (RuntimeException ignored) {
            // nothing more we can do
        }
    }

    // ---- downloads -------------------------------------------------------------------------

    private void download(String url, String userAgent, String contentDisposition, String mimeType, long length) {
        if (!Names.sameSite(url, host)) {
            toast(getString(R.string.download_refused));
            return;
        }
        String name = Names.fileName(url, contentDisposition);
        String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(Names.extension(name));
        if (mime == null) mime = mimeType;
        try {
            DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url));
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null) r.addRequestHeader("Cookie", cookie);
            if (userAgent != null) r.addRequestHeader("User-Agent", userAgent);
            r.setTitle(name);
            if (mime != null) r.setMimeType(mime);
            r.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            if (Build.VERSION.SDK_INT >= 29) {
                r.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
            } else {
                // Android 8-9: the public folder needs a storage permission we do not ask for.
                r.setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS, name);
            }
            DownloadManager dm = getSystemService(DownloadManager.class);
            dm.enqueue(r);
            toast(getString(R.string.download_started));
        } catch (RuntimeException e) {
            toast(getString(R.string.download_failed));
        }
    }
}
