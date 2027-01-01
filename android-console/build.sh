#!/usr/bin/env bash
# Builds a signed APK from this directory: aapt2 -> javac -> d8 -> zip -> zipalign -> apksigner.
# No Gradle, no libraries. Safe to run again; everything generated goes to build/ and out/, and the signing key, made at
# the first build, to a directory of its own (README.md, "The key").
# `./build.sh --manifest` stops once build/AndroidManifest.xml and build/gen-res are written: no toolchain and no
# key are needed for that (tests/test_shell.py).
set -euo pipefail

die() { echo "build.sh: $*" >&2; exit 1; }

# ---- paths: each can be set in the environment ------------------------------------------------
# WAND_ANDROID_TOOLCHAIN, WAND_ANDROID_KEY_DIR and WAND_ANDROID_OUT_DIR. The first two were called ZCB_ANDROID_… once, and
# their directories had other names: those settings are still read, and an earlier directory is used wherever there is one.
# With the key it matters: a second key, made in the new place, would sign versions that no phone with the app accepts.
earlier_or_new() {
  if [ -e "$1" ] || [ -L "$1" ]; then
    if [ -e "$2" ] || [ -L "$2" ]; then echo "both $1 and $2 are there: using $1" >&2; fi
    printf '%s' "$1"
  else
    printf '%s' "$2"
  fi
}
TOOLCHAIN="${WAND_ANDROID_TOOLCHAIN:-${ZCB_ANDROID_TOOLCHAIN:-}}"
[ -n "$TOOLCHAIN" ] || TOOLCHAIN="$(earlier_or_new "$HOME/.local/share/zcb-android-toolchain" "$HOME/.local/share/coding-wand-android-toolchain")"
JAVA_HOME_DIR="$TOOLCHAIN/jdk-17"
BUILD_TOOLS="$TOOLCHAIN/sdk/build-tools/35.0.1"
PLATFORM="$TOOLCHAIN/sdk/platforms/android-35"
TARGET_SDK=35
MIN_SDK=26
KEY_DIR="${WAND_ANDROID_KEY_DIR:-${ZCB_ANDROID_KEY_DIR:-}}"
[ -n "$KEY_DIR" ] || KEY_DIR="$(earlier_or_new "$HOME/.config/zcb-console-android" "$HOME/.config/coding-wand-android")"
KEYSTORE="$KEY_DIR/release.jks"
KEYPASS_FILE="$KEY_DIR/keystore.pass"
KEY_ALIAS=release
JAVA_HEAP=-Xmx512m

HERE="$(cd "$(dirname "$0")" && pwd)"
BUILD="$HERE/build"
OUT="${WAND_ANDROID_OUT_DIR:-$HERE/out}"
JAVA_PKG=app.codingbot.console   # Java namespace of the sources (independent of `package`)

# ---- read app.properties, and app.local.properties over it ----------------------------------
prop() {
  local file line
  for file in "$HERE/app.local.properties" "$HERE/app.properties"; do
    [ -f "$file" ] || continue
    line="$(grep -E "^[[:space:]]*$1[[:space:]]*=" "$file" | tail -n 1)" || continue
    printf '%s' "$line" | sed -E 's/^[^=]*=[[:space:]]*//; s/[[:space:]]*$//'
    return
  done
  die "app.properties has no line $1="
}
[ ! -f "$HERE/app.local.properties" ] || echo "app.local.properties is there: read over app.properties"
URL="$(prop url)"; LABEL="$(prop label)"; LABEL_ZH="$(prop labelZh)"; PACKAGE="$(prop package)"
VERSION_CODE="$(prop versionCode)"; VERSION_NAME="$(prop versionName)"

HOST=""
if [ -n "$URL" ]; then
  [[ "$URL" =~ ^https://([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+)/?$ ]] \
    || die "url must be https://host/ (no port, account, path or query), or empty; it is: $URL"
  HOST="${BASH_REMATCH[1],,}"   # lower case: the phone compares the manifest's host as it is written
fi
[[ "$PACKAGE" =~ ^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$ ]] || die "not a package name: $PACKAGE"
[[ "$VERSION_CODE" =~ ^[1-9][0-9]{0,8}$ ]] || die "versionCode must be a positive integer: $VERSION_CODE"
[[ "$VERSION_NAME" =~ ^[A-Za-z0-9._-]+$ ]] || die "versionName may only have letters, digits and . _ - : $VERSION_NAME"
[ -n "$LABEL" ] && [ ${#LABEL} -le 30 ] && [[ "$LABEL" != */* ]] || die "label must be 1 to 30 characters, without a /"
[ ${#LABEL_ZH} -le 30 ] && [[ "$LABEL_ZH" != */* ]] || die "labelZh must be at most 30 characters, without a /"

xml_escape() {  # XML text + Android string-resource escaping (quoted: bash 5.2 reads a bare & as what was matched)
  local s="$1"
  s="${s//&/"&amp;"}"; s="${s//</"&lt;"}"; s="${s//>/"&gt;"}"
  s="${s//\\/\\\\}"; s="${s//\'/\\\'}"; s="${s//\"/\\\"}"
  case "$s" in @*|\?*) s="\\$s" ;; esac
  printf '%s' "$s"
}

echo "$LABEL $VERSION_NAME ($VERSION_CODE)  package $PACKAGE  host ${HOST:-(asked for at the first start)}"

# ---- clean build dir ----------------------------------------------------------------------
case "$BUILD" in */android-console/build) ;; *) die "unexpected build directory: $BUILD" ;; esac
rm -rf -- "$BUILD"
mkdir -p "$BUILD"/gen-res/values "$BUILD"/flat "$BUILD"/gen-java "$BUILD"/classes "$BUILD"/dex "$OUT"

# ---- generated manifest and config strings ------------------------------------------------
if [ -n "$HOST" ]; then
  CUT='/<!-- BUILT-IN-HOST /d'   # the two marker lines only
else
  CUT='/<!-- BUILT-IN-HOST begin/,/<!-- BUILT-IN-HOST end/d'
fi
sed -e "$CUT" -e "s/@PACKAGE@/$PACKAGE/g" -e "s/@HOST@/$HOST/g" "$HERE/AndroidManifest.xml" > "$BUILD/AndroidManifest.xml"
cat > "$BUILD/gen-res/values/config.xml" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">$(xml_escape "$LABEL")</string>
    <string name="built_in_host" translatable="false">$HOST</string>
</resources>
EOF
if [ -n "$LABEL_ZH" ]; then
  mkdir -p "$BUILD/gen-res/values-zh"
  cat > "$BUILD/gen-res/values-zh/config.xml" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">$(xml_escape "$LABEL_ZH")</string>
</resources>
EOF
fi
if [ "${1:-}" = --manifest ]; then exit 0; fi

# ---- toolchain present? -------------------------------------------------------------------
missing=()
for f in "$JAVA_HOME_DIR/bin/javac" "$JAVA_HOME_DIR/bin/java" "$JAVA_HOME_DIR/bin/keytool" \
         "$BUILD_TOOLS/aapt2" "$BUILD_TOOLS/zipalign" "$BUILD_TOOLS/lib/d8.jar" "$BUILD_TOOLS/lib/apksigner.jar" \
         "$BUILD_TOOLS/core-lambda-stubs.jar" "$PLATFORM/android.jar"; do
  [ -e "$f" ] || missing+=("$f")
done
if [ ${#missing[@]} -gt 0 ]; then
  echo "build.sh: the toolchain is not complete; missing:" >&2
  printf '  %s\n' "${missing[@]}" >&2
  echo "It belongs in $TOOLCHAIN: see README.md, \"The toolchain\"." >&2
  exit 1
fi
command -v python3 >/dev/null || die "python3 is needed (the key's password; putting classes.dex into the APK)"
JAVA="$JAVA_HOME_DIR/bin/java"

# ---- the signing key: made once, at the first build; never overwritten ----------------------
make_key() (   # a subshell: umask and trap end with it. Made beside KEY_DIR and moved there whole, never half a key.
  set -euo pipefail
  umask 077
  mkdir -p "$(dirname "$KEY_DIR")"
  new="$(mktemp -d "$KEY_DIR.XXXXXX")"
  trap 'rm -rf -- "$new"' EXIT
  python3 -I -c 'import secrets; print(secrets.token_urlsafe(32))' > "$new/keystore.pass"
  "$JAVA_HOME_DIR/bin/keytool" -J"$JAVA_HEAP" -genkeypair -keystore "$new/release.jks" -storetype PKCS12 \
    -storepass:file "$new/keystore.pass" -alias "$KEY_ALIAS" -keyalg RSA -keysize 3072 -sigalg SHA256withRSA \
    -validity 18262 -dname "CN=Console" 2> "$BUILD/keytool.txt"
  mv -T "$new" "$KEY_DIR"
)
if [ ! -e "$KEY_DIR" ] && [ ! -L "$KEY_DIR" ]; then
  echo "first build: making the signing key in $KEY_DIR"
  make_key
fi
[ -r "$KEYSTORE" ] && [ -r "$KEYPASS_FILE" ] || die "$KEY_DIR is there, but not both release.jks and keystore.pass in it.
Nothing was changed. Put the missing file back from its copy (README.md, \"The key\")."
echo "signing with the key in $KEY_DIR"

# ---- resources ----------------------------------------------------------------------------
echo "[1/6] aapt2 compile/link"
"$BUILD_TOOLS/aapt2" compile --dir "$HERE/res" -o "$BUILD/flat/res.zip"
"$BUILD_TOOLS/aapt2" compile --dir "$BUILD/gen-res" -o "$BUILD/flat/gen.zip"
"$BUILD_TOOLS/aapt2" link -o "$BUILD/base.apk" \
  -I "$PLATFORM/android.jar" \
  --manifest "$BUILD/AndroidManifest.xml" \
  --java "$BUILD/gen-java" --custom-package "$JAVA_PKG" \
  --min-sdk-version "$MIN_SDK" --target-sdk-version "$TARGET_SDK" \
  --version-code "$VERSION_CODE" --version-name "$VERSION_NAME" \
  "$BUILD/flat/res.zip" "$BUILD/flat/gen.zip"

# ---- Java ---------------------------------------------------------------------------------
echo "[2/6] javac"
find "$HERE/java" "$BUILD/gen-java" -name '*.java' > "$BUILD/sources.txt"
"$JAVA_HOME_DIR/bin/javac" -J"$JAVA_HEAP" -encoding UTF-8 -source 8 -target 8 -Xlint:all -Werror \
  -bootclasspath "$PLATFORM/android.jar:$BUILD_TOOLS/core-lambda-stubs.jar" -d "$BUILD/classes" @"$BUILD/sources.txt"

echo "[3/6] d8"
find "$BUILD/classes" -name '*.class' > "$BUILD/classes.txt"
"$JAVA" "$JAVA_HEAP" -cp "$BUILD_TOOLS/lib/d8.jar" com.android.tools.r8.D8 \
  --release --min-api "$MIN_SDK" --lib "$PLATFORM/android.jar" --output "$BUILD/dex" @"$BUILD/classes.txt"

# ---- package, align, sign -----------------------------------------------------------------
echo "[4/6] package"
cp "$BUILD/base.apk" "$BUILD/unaligned.apk"
python3 -I -c '
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "a", zipfile.ZIP_DEFLATED) as z:
    z.write(sys.argv[2], "classes.dex")
' "$BUILD/unaligned.apk" "$BUILD/dex/classes.dex"

echo "[5/6] zipalign"
"$BUILD_TOOLS/zipalign" -f 4 "$BUILD/unaligned.apk" "$BUILD/aligned.apk"

echo "[6/6] apksigner"
APK="$OUT/${LABEL}-${VERSION_NAME}.apk"
"$JAVA" "$JAVA_HEAP" -jar "$BUILD_TOOLS/lib/apksigner.jar" sign \
  --ks "$KEYSTORE" --ks-key-alias "$KEY_ALIAS" --ks-pass "file:$KEYPASS_FILE" \
  --v1-signing-enabled false --v2-signing-enabled true --v3-signing-enabled true \
  --out "$APK" "$BUILD/aligned.apk"
rm -f -- "$APK.idsig"
"$JAVA" "$JAVA_HEAP" -jar "$BUILD_TOOLS/lib/apksigner.jar" verify --print-certs "$APK" > "$BUILD/certs.txt"
echo "the certificate's SHA-256: $(sed -n 's/^.*certificate SHA-256 digest: //p' "$BUILD/certs.txt" | head -n 1 \
  | tr a-f A-F | sed 's/../&:/g; s/:$//')"
echo "done: $APK ($(stat -c %s "$APK") bytes)"
