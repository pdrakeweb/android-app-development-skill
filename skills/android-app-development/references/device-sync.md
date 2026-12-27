# Device Sync Without a Server — Android overlay

Android overlay for `app-development:device-sync.md`. Read that first; this file adds only what is Android-specific.
Section numbers match the general file. **Evidence:** the same app, on Android; each section says how far it was
proven.

**Contents**

- [3 · Keys](#3--keys) — the Keystore key that works only while unlocked
- [6 · Transports](#6--transports) — NSD and the multicast lock, Nearby Connections permissions by API level, the
  Storage Access Framework, sharing the sync file
- [8 · When to sync](#8--when-to-sync) — WorkManager, and the unlock broadcast Android 14 holds back
- [10 · Testing](#10--testing) — what emulators can and can't show

---

## 3 · Keys

- **Wrap K with an AES-256-GCM Keystore key** built with `KeyGenParameterSpec.Builder.setUnlockedDeviceRequired(true)`
  (<https://developer.android.com/reference/android/security/keystore/KeyGenParameterSpec.Builder#setUnlockedDeviceRequired(boolean)>).
- **Tell "locked" from "broken" with `KeyguardManager.isDeviceLocked()`:** locked means defer and try later; only
  an unlocked device failing to open the key is a key error.

## 6 · Transports

### Local network: NSD

- **Hold a `WifiManager.MulticastLock`** (not reference-counted) while listening. Without it, many devices drop the
  discovery queries.
- **Resolve one service at a time, and retry.** Older Android versions refuse a concurrent resolve and report each
  service only once per discovery, which lost the peer.
- **On API 34+ read `NsdServiceInfo.hostAddresses`.**
- **Filter out your own advertisement:** every device advertises the same day name.
- **Watch the Wi-Fi with `ConnectivityManager.NetworkCallback`** to re-advertise when it comes up.

### The nearby radio link: Nearby Connections

`play-services-nearby`, `Strategy.P2P_POINT_TO_POINT`, one `STREAM` payload each way as the wire. Ask for the
permissions only when the person taps the button:

| API level | Runtime permissions |
|---|---|
| 31 and up | `BLUETOOTH_SCAN` (with `neverForLocation`), `BLUETOOTH_ADVERTISE`, `BLUETOOTH_CONNECT` |
| 33 and up | `NEARBY_WIFI_DEVICES` (with `neverForLocation`) |
| 32 and below | Location: `ACCESS_FINE_LOCATION` with `maxSdkVersion="32"` (coarse is enough below 29) |
| 30 and below | `BLUETOOTH` and `BLUETOOTH_ADMIN`, with `maxSdkVersion="30"` |

- `CHANGE_WIFI_STATE` and `ACCESS_WIFI_STATE` are install-time.
- **On Android 11 and older, location services must be on,** or discovery finds nothing. Say so.
- **The library brings an exported exposure-notification service.** Remove it in the manifest with
  `tools:node="remove"`.
- **Never use the package name as the service id:** it tells anyone in radio range what is installed.

**Evidence:** two emulators only (virtual BLE). No recorded result on real devices.

### The shared folder: the Storage Access Framework

- `ACTION_OPEN_DOCUMENT_TREE`, then `takePersistableUriPermission` for read and write. For a folder the app only
  reads, take read alone (`releasing.md` §5, an app that updates itself).
- **Open the picker where the person needs to be:** `EXTRA_INITIAL_URI` set to the folder already chosen, else the
  top of Drive. Ask Drive's provider for its root (`buildRootsUri`, authority `com.google.android.apps.docs.storage`,
  declared under `<queries>`), and fall back to the system's choice if that fails.
- **Confirm after the picker** ("Use this folder?", with Cancel) before replacing the saved one. Then release the
  old folder's grant.
- **Check `persistedUriPermissions` before each round.** A saved address isn't access: the grant is lost when the
  folder is moved or deleted (<https://developer.android.com/training/data-storage/shared/documents-files>).
- **Only the folder's own failure means "pick it again".** One file that won't open is a try that failed.
- List with `DocumentsContract.buildChildDocumentsUriUsingTree`; call `ContentResolver.refresh` and re-list while
  the cursor's extras carry `DocumentsContract.EXTRA_LOADING`.
- Create with `DocumentsContract.createDocument(..., "application/octet-stream", name)`.
- **Write with `openOutputStream(uri, "wt")`,** falling back to `"w"`. Without truncation, a shorter file keeps the
  old file's tail.

**Evidence:** proven on a real phone with a folder shared from another Google account (listed, read, created and
rewritten); used daily in releases.
The picker's start, the confirm step and the grant check are read from the code, with no phone run on record.

### Sharing the sync file

- **A `FileProvider`** with a `cache-path` for the sync directory, one file at a time.
- **`ACTION_SEND` with a custom MIME type** (`application/vnd.<app>.sync`) and no text with it.
- **Receive on every launcher `activity-alias`:** VIEW (content scheme) and SEND filters for the custom type
  **and** `application/octet-stream`, because messaging apps drop the type. If the launcher switches between
  aliases (a neutral icon, say), an alias without the filters can't receive the file.

## 8 · When to sync

- **WorkManager with your own configuration:** remove the default initializer and provide a
  `Configuration.Provider` (with a Hilt worker factory, if the app uses Hilt).
  - Unique periodic work every 30 minutes, `ExistingPeriodicWorkPolicy.UPDATE`, **no network constraint**
    (anything else the job does, such as reminders, is due offline too).
  - One-time unique work for "leaving the app" (`REPLACE`) and "after unlock" (`KEEP`).
  - A foreground service of type `dataSync` for long runs.
- **The unlock broadcast is best effort on Android 14+.** A process started while the device was locked can't load
  K, so a runtime-registered `ACTION_USER_PRESENT` receiver was meant to sync on unlock. Android 14 holds
  runtime-registered broadcasts for cached apps, so on an idle device it doesn't arrive. Keep the receiver
  (`RECEIVER_NOT_EXPORTED`, enqueueing one sync), and rely on the periodic job finding the device unlocked and on
  the app being opened.

**Evidence:** the locked run deferring with no key error, and syncing after unlock, checked on an emulator.

## 10 · Testing

- **The crypto and protocols live in a pure Kotlin module** with no Android dependency; the platform's X25519 and
  ML-KEM are injected, so every protocol test runs on the JVM.
- **Emulators on the shared virtual Wi-Fi find each other by NSD.** Older emulator networking (NAT) needs `adb`
  port forwards and debug-only fixed ports.
- **Nearby works between recent emulators** over virtual BLE, but a pass there proves little: keep the general
  file's checklist for two real devices.
- The two-emulator journey uses the emulator scripts and ports in `windows-toolchain-and-emulators.md`.
