package app.codingbot.console;

import java.util.Objects;

/** The pure helpers of the app, run on a plain JDK by test_shell.py: prints what is wrong, exit status 1 then. */
public final class NamesTest {
    private static int checks;
    private static int wrong;

    private static void same(String what, Object expected, Object got) {
        checks++;
        if (Objects.equals(expected, got)) return;
        wrong++;
        System.out.println("WRONG " + what + ": expected " + expected + ", got " + got);
    }

    private static final String HOST = "console.example.org";
    private static final String LOGIN = "https://console.example.org/auth/enroll#made-up_Token-123";

    private static void hosts() {
        String[] ours = {
            "https://console.example.org", "https://console.example.org/", LOGIN, "HTTPS://Console.Example.ORG/a?b=c#d",
            "https://console.example.org:443/",
        };
        for (String url : ours) same("on the host: " + url, true, Names.sameSite(url, HOST));
        String[] others = {
            null, "", "about:blank", "javascript:alert(1)", "file:///sdcard/a.html", "content://media/1",
            "intent://console.example.org/#Intent;scheme=https;end",
            "http://console.example.org/", "https://console.example.org:8443/", "https://example.org/",
            "https://evil.example/", "https://console.example.org.evil.example/", "https://evilconsole.example.org/",
            "https://console.example.org@evil.example/", "https://someone@console.example.org/",
            "https://evil.example\\@console.example.org/", "https://console.example.org\\@evil.example/",
            "https://evil.example/https://console.example.org/", "https://evil.example/#https://console.example.org/",
            "https://console.example.org./", " https://console.example.org/", "https://console.example.org/a b",
            "https://console.example.org/\n", "https://控制台.example.org/", "https://", "https:///a", "//console.example.org/",
        };
        for (String url : others) same("not on the host: " + url, false, Names.sameSite(url, HOST));
        same("no host yet", false, Names.sameSite(LOGIN, null));
        same("the host, lower case", HOST, Names.hostOf("https://Console.Example.org/x"));
        same("the bare address", true, Names.isHome("https://console.example.org"));
        same("the bare address with a slash", true, Names.isHome("https://console.example.org/"));
        same("a login link is not the bare address", false, Names.isHome(LOGIN));
        same("a query is not the bare address", false, Names.isHome("https://console.example.org/?a"));
    }

    private static void tailnets() {
        String[] names = {"desk.tail1234.ts.net", "Desk.Made-Up.TS.net"};
        for (String name : names) same("a tailnet name: " + name, true, Names.isTailnet(name));
        String[] others = {null, "", "ts.net", HOST, "ts.net.example.org", "desk.tail1234.ts.net.example.org", "desk.notts.net"};
        for (String name : others) same("not a tailnet name: " + name, false, Names.isTailnet(name));
    }

    private static void links() {
        same("the link alone", LOGIN, Names.linkIn(LOGIN, HOST));
        same("blanks around it", LOGIN, Names.linkIn(" \n" + LOGIN + "\t", HOST));
        same("in a Chinese sentence", LOGIN, Names.linkIn("登录链接：" + LOGIN + "，十分钟内有效。", HOST));
        same("at the end of a sentence", LOGIN, Names.linkIn("Open (" + LOGIN + ").", HOST));
        same("in quotes", LOGIN, Names.linkIn("\"" + LOGIN + "\"", HOST));
        same("in angle brackets", LOGIN, Names.linkIn("<" + LOGIN + ">", HOST));
        same("a token that ends with - or _", LOGIN + "-_", Names.linkIn(LOGIN + "-_", HOST));
        same("after a link of another host", LOGIN, Names.linkIn("https://evil.example/a " + LOGIN, HOST));
        same("the first of two", LOGIN, Names.linkIn(LOGIN + " https://console.example.org/b", HOST));
        same("no text", null, Names.linkIn(null, HOST));
        same("no link", null, Names.linkIn("console.example.org", HOST));
        same("not https", null, Names.linkIn("http://console.example.org/auth/enroll#x", HOST));
        same("another host only", null, Names.linkIn("https://evil.example/auth/enroll#x", HOST));
        same("ours inside another's", null, Names.linkIn("https://evil.example/?u=" + LOGIN, HOST));
        same("ours as another's account", null, Names.linkIn("https://console.example.org@evil.example/", HOST));
        same("a backslash", null, Names.linkIn("https://console.example.org\\@evil.example/", HOST));

        // The address typed at the first start: any host, https only.
        same("an address", "https://console.example.org/", Names.linkIn("https://console.example.org/", null));
        same("an address without the slash", "https://console.example.org", Names.linkIn(" https://console.example.org ", null));
        same("a login link as the address", LOGIN, Names.linkIn(LOGIN, null));
        same("an address without https", null, Names.linkIn("console.example.org", null));
        same("an http address", null, Names.linkIn("http://console.example.org/", null));
        same("an address with a port", null, Names.linkIn("https://console.example.org:8443/", null));
        same("an address with an account", null, Names.linkIn("https://a:b@console.example.org/", null));
        same("nothing after https", null, Names.linkIn("https://", null));

        // Typed by hand, the scheme is what people leave out.
        same("a bare host", "https://console.example.org", Names.typed(" console.example.org "));
        same("a bare host with a slash", "https://console.example.org/", Names.typed("console.example.org/"));
        same("a bare host is then an address", "https://console.example.org", Names.linkIn(Names.typed("console.example.org"), null));
        same("with a scheme: as it is", "http://console.example.org/", Names.typed("http://console.example.org/"));
        same("a login link: as it is", LOGIN, Names.typed(LOGIN));
        same("one word is no host", "console", Names.typed("console"));
        same("a host with a port: as it is, and refused", null, Names.linkIn(Names.typed("console.example.org:8443"), null));
        same("a sentence: as it is", "see console.example.org", Names.typed("see console.example.org"));
    }

    private static void files() {
        String url = "https://console.example.org/user_uploads/1/a/%E6%8A%A5%E5%91%8A.pdf?x=1#y";
        same("the address's last part", "报告.pdf", Names.fileName(url, null));
        same("filename*", "计划 1.txt",
                Names.fileName(url, "attachment; filename=\"plan.txt\"; filename*=UTF-8''%E8%AE%A1%E5%88%92%201.txt"));
        same("filename", "a \"b\".txt".replace('"', '_'), Names.fileName(url, "attachment; filename=\"a \\\"b\\\".txt\""));
        same("a folder in the name", "_.._etc_passwd", Names.fileName(url, "attachment; filename=\"/../etc/passwd\""));
        same("no name at all", "download", Names.fileName("https://console.example.org/", null));
        same("a character outside the first plane", "🪄.txt", Names.fileName(url, "attachment; filename*=UTF-8''🪄.txt"));
        same("the extension", "pdf", Names.extension("报告.PDF"));
        String cut = Names.clean(new String(new char[200]).replace('\0', 'x') + ".pdf");
        same("a long name", 120, cut.length());
        same("a long name keeps its extension", "pdf", Names.extension(cut));
    }

    public static void main(String[] args) {
        hosts();
        tailnets();
        links();
        files();
        System.out.println(checks + " checks, " + wrong + " wrong");
        if (wrong > 0) System.exit(1);
    }
}
