# Building the app

The Android project is in `app/`. It is a single-module Gradle build: `app/` is both the root project and the application.

## Toolchain

| piece | version |
|---|---|
| Gradle | 9.8.2 (wrapper included: `app/gradlew`) |
| Android Gradle Plugin | 9.5.0 |
| Kotlin | 2.4.21 |
| JDK | 21, a full JDK with `javac` |
| compileSdk / targetSdk / minSdk | 37 / 36 / 31 (Android 12) |

Versions live in `app/gradle/libs.versions.toml`.

### JDK

- `app/gradle/gradle-daemon-jvm.properties` asks for `toolchainVersion=21`: Gradle runs its daemon on an installed JDK 21 that it finds (for example one it provisioned under `~/.gradle/jdks/`). No path is committed.
- A JRE is not enough. AGP fails with "does not provide JAVA_COMPILER" when the JDK has no `javac` (Ubuntu's `openjdk-21-jre` package, for example).
- A newer default `java` (for example 26) on `PATH` doesn't matter: the daemon criteria pick JDK 21.

### Android SDK

- Needs platform `android-37` (compileSdk 37 is required by the Compose BOM 2026.09 and lifecycle 2.11), plus build-tools and platform-tools. Tested with build-tools 36.0.0.
- Point Gradle at the SDK with `app/local.properties` (`sdk.dir=/path/to/Android/Sdk`, not committed) or `ANDROID_HOME`.
- With the command-line tools:

  ```sh
  sdkmanager "platforms;android-37.0" "build-tools;36.0.0" "platform-tools"
  ```

### Dependencies

Compose (BOM 2026.09.00, Material 3), Navigation Compose, kotlinx.serialization, sshj 0.41.2, BouncyCastle `bcprov-jdk18on` 1.84, and mikepenz multiplatform-markdown-renderer (m3) 0.46.0.
BouncyCastle is a direct dependency: sshj only pulls it in at runtime, and the app uses it to generate its key.

## Build

```sh
cd app
./gradlew assembleDebug
```

The APK is `app/build/outputs/apk/debug/tmux-droid-debug.apk`.

- Release builds (`./gradlew assembleRelease`, minification off) are signed with the key named in a properties file outside the repo: `$TDROID_SIGNING`, else `~/.config/tmux-droid/signing.properties`, with `storeFile`, `storePassword`, `keyAlias` and `keyPassword`. Without that file the release APK is unsigned. Keep a backup of the key: an app signed with another key can't update an installed one.
- `versionName` is `0.3.0-beta.1`, `versionCode` 3, application id `dev.tmuxdroid`.

## Install

Over USB, or ADB over Wi-Fi/TCP:

```sh
adb connect 100.x.y.z:5555          # only for ADB over TCP
adb install -r build/outputs/apk/debug/tmux-droid-debug.apk
```

- `-r` keeps the app's data, so the phone's key, server settings, pinned host keys and snippets survive an update.
- Uninstalling deletes the key. The next install makes a new one, which has to be authorized on every server again.
- ADB over TCP usually resets when the phone reboots.

## Before building for yourself

- Nothing to edit: no servers are built in. Add yours on the Servers screen after installing. See [app-guide.md → Configuring servers](app-guide.md#configuring-servers).
