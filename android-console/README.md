# The console as an Android app

A full-screen window around your console's page: one screen, no Gradle, no libraries, only Android's own API. It's for
Android 8.0 (API 26) and later, and it's built against API 35. You don't need it: the console works in the phone's
browser too. The app gives you an icon, the whole screen, and a sign-in that a cleared browser can't lose.

You can install the package we built, or build your own from these files.

## The package

It's on the releases page of the repository: `Wand-<version>.apk`, attached to the release it was built from. If there's
none there yet, build your own.

- **It's these sources, unchanged**, built with the `build.sh` you see here and signed with our key.
- **It has no address in it.** The first time you start it, it asks for your console's address. That's the only host it
  opens, and it sends nothing to us.
- **A later version installs over it**, and you stay signed in. Download the new package and open it, as you did the
  first one. The app doesn't look for new versions by itself.

**Check the download** before you install it for the first time. This is the SHA-256 of our certificate:

```
9F:9F:F1:C3:98:E3:E2:EA:8B:E5:FD:02:41:2C:E5:0A:A9:D0:62:73:D4:BD:AF:13:AD:F3:85:31:5E:BC:06:41
```

`apksigner`, from Google's build-tools ("The toolchain" below), shows the one that signed your download:

```bash
T=~/.local/share/coding-wand-android-toolchain
$T/jdk-17/bin/java -jar $T/sdk/build-tools/35.0.1/lib/apksigner.jar verify --print-certs Wand-1.1.apk
```

The line `certificate SHA-256 digest` must have the same digits (it writes them small and without the colons). If it
doesn't, the package isn't ours: don't install it. For every later version your phone does this check itself, because
Android refuses an update that's signed with another key.

## When to build your own

- **You want the key to be yours.** Whoever holds the key can make an update that your phone accepts. With our package
  that's us, and the app is signed in to your console. With your own key, it's you and nobody else.
- **You want your console's address in it**, so that tapping a login link can open the app.
- **You've changed something**, or want another name under the icon.

**Your own build doesn't install over our package, and ours doesn't install over yours**, because the keys differ. To go
from one to the other, uninstall the app on the phone first. That signs the phone out, so you'll need a new login link.

## What's in this directory

| File | What it is |
|---|---|
| `app.properties` | the address, the name (and the one for a Chinese phone), the package, the version |
| `build.sh` | builds the signed APK |
| `AndroidManifest.xml` | a template that `build.sh` fills in |
| `java/app/codingbot/console/MainActivity.java` | everything the app does |
| `java/app/codingbot/console/Names.java` | which address is the app's, the link in a text, file names (no Android in it) |
| `res/` | texts (English, Chinese in `values-zh`), colours and theme (light, dark in `values-night`), icons |
| `draw_launcher.py` | makes the icons from `console/pagedev/icon-masters/` (only when you change the picture; needs Pillow) |
| `tests/` | what can be tested without a phone |

## The toolchain

For a build of your own, you need a 64-bit x86 Linux with `bash`, `python3`, `curl` and `unzip`, and about 610 MB of disk
space. `build.sh` looks for three things in `~/.local/share/coding-wand-android-toolchain/`:

| Directory | What | From | Checked against |
|---|---|---|---|
| `jdk-17/` | Eclipse Temurin JDK 17.0.21.1+2 | Adoptium's releases on GitHub | the `.sha256.txt` published beside it |
| `sdk/build-tools/35.0.1/` | Android build-tools 35.0.1 | `dl.google.com` | the SHA-1 in Google's list, `repository2-3.xml` |
| `sdk/platforms/android-35/` | Android platform 35 (`platform-35_r02`) | `dl.google.com` | the same list |

Google's two packages come under the Android SDK licence agreement (<https://developer.android.com/studio/terms>). Read
it before you download them.

```bash
T=~/.local/share/coding-wand-android-toolchain

# The JDK
U='https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/OpenJDK17U-jdk_x64_linux_hotspot_17.0.21.1_2.tar.gz'
mkdir -p $T/dl-jdk && cd $T/dl-jdk
curl -sSfL -o jdk.tar.gz "$U" && curl -sSfL -o jdk.sha256.txt "$U.sha256.txt"
cat jdk.sha256.txt; sha256sum jdk.tar.gz
```

Stop here and compare the two long numbers. If they aren't the same, delete the download and don't go on. If they are:

```bash
mkdir $T/x-jdk && tar -xzf jdk.tar.gz -C $T/x-jdk --no-same-owner && mv $T/x-jdk/jdk-17.0.21.1+2 $T/jdk-17

# Google's two packages (the checksums are those in https://dl.google.com/android/repository/repository2-3.xml)
mkdir -p $T/dl-sdk && cd $T/dl-sdk
curl -sSf -o bt.zip https://dl.google.com/android/repository/build-tools_r35.0.1_linux.zip
curl -sSf -o pf.zip https://dl.google.com/android/repository/platform-35_r02.zip
printf 'e009a9b188cfeb1d2b4c318ab5cb4f1ddc368861  bt.zip\n0bb560a90a7a2cbd0dd8348224d518b638fe7949  pf.zip\n' | sha1sum -c
```

It must say `OK` twice. If it doesn't, delete the downloads and don't go on. If it does:

```bash
mkdir $T/x-bt $T/x-pf && unzip -q bt.zip -d $T/x-bt && unzip -q pf.zip -d $T/x-pf
mkdir -p $T/sdk/build-tools $T/sdk/platforms
mv $T/x-bt/android-15 $T/sdk/build-tools/35.0.1 && mv $T/x-pf/android-35 $T/sdk/platforms/android-35
```

Then delete the `dl-…` and `x-…` directories in it. To keep the toolchain somewhere else, set `WAND_ANDROID_TOOLCHAIN` to
that directory. If a file is missing, `build.sh` tells you which one.

## Your own settings

Don't edit `app.properties`. Make a file `app.local.properties` beside it, with only the lines you want to change.
`build.sh` reads it over `app.properties`, and git ignores it. To put your console's address in the app, for example:

```
url=https://console.example.com/
```

- **`url`** is `https://host/`, the only host the app will open. It can't have a port or a path. Leave it empty and the
  app asks for the address when you first start it.
- **`label`** is the name under the icon, and `labelZh` is the name on a phone set to Chinese.
- **`versionCode`**: add one for every build that is to replace one on a phone.
- **`package`**: don't change it once the app is on a phone, or the phone takes it for another app.

## The build

```bash
./build.sh        # writes out/<label>-<versionName>.apk
```

It prints the name, the version, the package and the address before it starts, and the key's fingerprint and the APK's
path at the end. To have the APK written somewhere else, set `WAND_ANDROID_OUT_DIR`.

## The key

The first build makes your signing key: two files, `release.jks` and `keystore.pass`, in `~/.config/coding-wand-android/`.
To keep them somewhere else, set `WAND_ANDROID_KEY_DIR` before the first build, and for every build after it.

- **Keep a copy of both files somewhere safe, away from this computer.** Without them you can't update the app: you'd have
  to uninstall it, install a version signed with a new key, and sign in again.
- **Keep them private.** Anyone who has both can sign an update that your phone accepts. Don't put them in a repository.
- `build.sh` never overwrites a key. If the directory is there but one of the two files isn't, it stops and changes nothing.

## On your phone

1. Download our package in the phone's browser, or copy your own APK to the phone, and open it. Android asks you to allow
   the app you opened it with (the browser or the file manager) to install unknown apps. Switch that off again afterwards
   if you like. A later version signed with the same key installs over this one and stays signed in.
2. Start the app. If it asks for your console's address, type it. Or paste a login link (step 3 says how to get
   one): the address is in it, and you go straight on to step 4.
3. Sign in. Being signed in in the phone's browser doesn't count, because the app has its own cookies. On a device that's
   already signed in (the phone's browser will do), open "Devices and sign-in", tap "Add a device" and copy the link.
   It works once, and only for ten minutes. Then do one of these:
   - open the app and paste the link into the box it shows;
   - share the link, or a message with the link in it, to the app (once the app knows the address);
   - tap the link, if your build has its address in it. From Android 12 on, links go to the browser until you allow the
     app to open them: in the phone's settings, under Apps, choose the app, then "Open by default", and add the address.
4. Type the code from your authenticator app.

**A phone with this app is a signed-in device.** Whoever can unlock it can use your console. If you lose the phone, remove
it under "Devices and sign-in" from another device.

## Permissions

| Permission | What for | Does Android ask you? |
|---|---|---|
| `INTERNET` | to load the console | no |
| `RECORD_AUDIO` | voice messages; given to the page of your console only, and for sound only | yes, at your first voice message |
| `MODIFY_AUDIO_SETTINGS` | the page needs it as well to open the microphone | no |
| `ACCESS_NETWORK_STATE` | to see whether a VPN is up, for a console on Tailscale | no |

The app also declares that it looks for one other app, Tailscale (`com.tailscale.ipn`). Without that, Android 11 and later
won't say whether it's installed. There's no background service, there are no notifications of its own, and it collects no
statistics and sends nothing to us.

## What it does

- It opens only your console's host, over https. Any other link goes to the phone's browser. The page can't read local
  files and gets no access to the app's own code. If there's a certificate error, the page isn't loaded.
- Light and dark follow the phone. When the phone switches while the app is open, the page loads again.
- You can send photos and files, download files (through the phone's download manager) and record voice messages. The back
  key goes back in the page. Photos you take stay on the phone, in `Pictures/<label>`.
- If your console's address is a Tailscale name (`https://machine.tailnet.ts.net/`) and no VPN is up, the app asks Tailscale
  to connect, at the start and when you tap "Retry". If nothing happens within eight seconds, it opens the Tailscale app,
  once for each start, and loads the page when you come back.
- If the phone's WebView is older than version 109, the app tells you to update it, because older ones can't show
  formulas.
- The login cookie doesn't go into backups or to a new phone. You sign in again there.

## Known limits

- When the page loads again (the phone goes from light to dark, or it closed the app in the background), you lose any text
  you hadn't sent and any recording under way.
- If you pick light or dark in the page's own menu, the phone's bars don't follow it.
- The app can't open an address with a port, such as `https://host:8443/`.
- If you removed this phone from another device, the app shows the page's "This device isn't set up yet" and not its own
  box for a link. Share a new link to the app, or clear the app's data.
- If the phone closes the app while you're looking up the code, open the link again.
- On Android 8 and 9 there's no "Take a photo" (choose a file instead), and downloads go to the app's own folder.
- The phone's download manager gets the login cookie. It can't fetch your files without it.
- The app doesn't call on Tailscale when you come back to it and the page is still there. It also takes any VPN for the
  right one, so with another VPN up it leaves Tailscale alone.

## What has been tested, and what hasn't

- **Tested on a phone:** version 1.0 with an address built in: installing it, signing in, and using the console in it.
  Nothing else.
- **Not tested on a phone yet:** a build that asks for the address (our package is one), Tailscale, voice messages, photos, uploads and
  downloads, the switch between light and dark, the icon of version 1.1, and what differs on Android 8 and 9.
- **Tested without a phone:** the build itself, with and without an address, on Linux. The tests below also check the
  rules for addresses, links and file names, the manifest, the texts and the choice of the key.

For Tailscale, three things are worth a look: Tailscale off when you start the app (does it connect without leaving the
app, and on which Android version?), Tailscale not installed, and Tailscale already on. If you try any of this, tell us
what you saw.

## The tests

From the top of the repository:

```bash
python3 -m unittest discover -s android-console/tests
```

They need neither the toolchain nor a key. `tests/NamesTest.java` is run by them too, if there's a JDK: the toolchain's, or
one on the `PATH`. Without one, that test is skipped and says so.
