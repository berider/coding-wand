package app.codingbot.console;

import java.io.ByteArrayOutputStream;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Pure helpers: which addresses belong to the app's host, links in a text, download file names. No Android here,
 *  so tests/NamesTest.java runs them on any JDK. */
final class Names {
    private Names() {}

    /**
     * True when {@code raw} is an https address on exactly {@code host} (default port, no user info).
     * Parsed strictly with java.net.URI, and anything with a backslash, space, control or non-ASCII
     * character is refused: android.net.Uri and Chromium disagree on such strings
     * ("https://evil\@host/" is host "host" to one and "evil" to the other).
     */
    static boolean sameSite(String raw, String host) {
        return host != null && host.equalsIgnoreCase(hostOf(raw));
    }

    /** The host (lower case) of an https address of the form above, or null. */
    static String hostOf(String raw) {
        if (raw == null) return null;
        for (int i = 0; i < raw.length(); i++) {
            char c = raw.charAt(i);
            if (c <= 0x20 || c >= 0x7f || c == '\\') return null;
        }
        try {
            URI u = new URI(raw);
            boolean plain = "https".equalsIgnoreCase(u.getScheme())
                    && u.getHost() != null
                    && u.getRawUserInfo() == null
                    && (u.getPort() == -1 || u.getPort() == 443);
            return plain ? u.getHost().toLowerCase(Locale.ROOT) : null;
        } catch (URISyntaxException e) {
            return null;
        }
    }

    /** True for the bare address of a host: https://host or https://host/. */
    static boolean isHome(String raw) {
        return hostOf(raw) != null && raw.matches("[^:]+://[^/?#]+/?");
    }

    /** True for a name in a tailnet (machine.tailnet.ts.net): reached through the phone's Tailscale. */
    static boolean isTailnet(String host) {
        return host != null && host.toLowerCase(Locale.ROOT).endsWith(".ts.net");
    }

    /** What a person typed as the console's address: a bare "host" or "host/" gets https:// in front. */
    static String typed(String text) {
        String s = text == null ? "" : text.trim();
        return s.matches("[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)+/?") ? "https://" + s : s;
    }

    /** An https:// address in running text: up to a blank, a quote, an angle bracket or anything not ASCII. */
    private static final Pattern LINK = Pattern.compile("https://[\\x21-\\x7e&&[^\"<>`]]+", Pattern.CASE_INSENSITIVE);
    /** What ends a sentence or closes a bracket after a link is not part of it. */
    private static final Pattern LINK_END = Pattern.compile("[.,;:!?'*)\\]}]+$");

    /** The first link in {@code text} that is on {@code host} (null: on any host), or null. */
    static String linkIn(CharSequence text, String host) {
        if (text == null) return null;
        Matcher m = LINK.matcher(text);
        while (m.find()) {
            String link = LINK_END.matcher(m.group()).replaceFirst("");
            String its = hostOf(link);
            if (its != null && (host == null || its.equalsIgnoreCase(host))) return link;
        }
        return null;
    }

    private static final Pattern EXT_NAME = Pattern.compile(
            "filename\\*\\s*=\\s*([^';\\s]*)'[^']*'([^;\\s]+)", Pattern.CASE_INSENSITIVE);
    private static final Pattern PLAIN_NAME = Pattern.compile(
            "(?:^|;)\\s*filename\\s*=\\s*(\"((?:[^\"\\\\]|\\\\.)*)\"|[^;\\s]+)", Pattern.CASE_INSENSITIVE);

    /** File name from Content-Disposition (filename* first, then filename), else the URL's last segment. */
    static String fileName(String url, String contentDisposition) {
        String name = null;
        if (contentDisposition != null) {
            Matcher m = EXT_NAME.matcher(contentDisposition);
            if (m.find()) {
                String charset = m.group(1);
                if (charset.isEmpty() || charset.equalsIgnoreCase("utf-8")) name = percentDecode(m.group(2));
            }
            if (name == null) {
                m = PLAIN_NAME.matcher(contentDisposition);
                if (m.find()) {
                    name = m.group(2) != null ? m.group(2).replaceAll("\\\\(.)", "$1") : m.group(1);
                }
            }
        }
        if (name == null && url != null) {
            String path = url.split("[?#]", 2)[0];
            name = percentDecode(path.substring(path.lastIndexOf('/') + 1));
        }
        return clean(name);
    }

    /** Percent-decodes as UTF-8 (a bad sequence stays as written); '+' stays '+'. */
    static String percentDecode(String s) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (int i = 0; i < s.length(); ) {
            int cp = s.codePointAt(i);
            if (cp == '%' && i + 2 < s.length()
                    && Character.digit(s.charAt(i + 1), 16) >= 0 && Character.digit(s.charAt(i + 2), 16) >= 0) {
                out.write(Character.digit(s.charAt(i + 1), 16) * 16 + Character.digit(s.charAt(i + 2), 16));
                i += 3;
            } else {
                byte[] b = new String(Character.toChars(cp)).getBytes(StandardCharsets.UTF_8);
                out.write(b, 0, b.length);
                i += Character.charCount(cp);
            }
        }
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }

    /** A name safe as one file in the Downloads folder: no separators, controls or reserved characters. */
    static String clean(String name) {
        if (name == null) name = "";
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < name.length(); ) {
            int cp = name.codePointAt(i);
            i += Character.charCount(cp);
            int type = Character.getType(cp);
            if (type == Character.FORMAT) continue;
            if (cp < 0x20 || cp == 0x7f || type == Character.CONTROL || "/\\:*?\"<>|".indexOf(cp) >= 0) {
                b.append('_');
            } else {
                b.appendCodePoint(cp);
            }
        }
        String s = b.toString().trim();
        while (s.startsWith(".")) s = s.substring(1);
        while (s.endsWith(".") || s.endsWith(" ")) s = s.substring(0, s.length() - 1);
        s = s.trim();
        if (s.isEmpty()) s = "download";
        if (s.length() > 120) {
            int dot = s.lastIndexOf('.');
            String ext = dot > 0 && s.length() - dot <= 10 ? s.substring(dot) : "";
            s = s.substring(0, 120 - ext.length()) + ext;
            if (Character.isHighSurrogate(s.charAt(119 - ext.length()))) {
                s = s.substring(0, 119 - ext.length()) + ext;
            }
        }
        return s;
    }

    /** Lower-case extension without the dot, or "". */
    static String extension(String name) {
        int dot = name.lastIndexOf('.');
        return dot > 0 ? name.substring(dot + 1).toLowerCase(Locale.ROOT) : "";
    }
}
