# Product UX — Android overlay

Android overlay for `app-development:product-ux.md`. Read that first; this file adds only what is Android-specific.

Section numbers match the general file, so `§6` means the same slot in both. The evidence is the same too: one
owner's feedback on one shipped app. **Default** marks taste, which the project's owner can change.

**Contents**

- [1 · Where else to look](#1--where-else-to-look) — the Android places a rename or fix has to reach
- [3 · Guided flows](#3--guided-flows) — drag to select in a grid
- [4 · Navigation](#4--navigation) — the bottom bar, swiping between tabs, the overflow menu
- [4a · Links that open the app](#4a--links-that-open-the-app) — verified App Links, the manifest, checking
- [5 · Components and hierarchy](#5--components-and-hierarchy) — graphics TalkBack can read
- [6 · Waiting, failure and status](#6--waiting-failure-and-status) — no pop-up messages, and work that outlives the screen
- [7 · Settings](#7--settings) — a checkmark has to ask the system
- [8 · Two phones](#8--two-phones)
- [9 · Privacy people can see](#9--privacy-people-can-see) — screenshots, Recents, clipboard, app lock, launcher alias
- [10 · Upgrades and recovery](#10--upgrades-and-recovery) — one key, an install over the last release, Auto Backup
- [11 · Documents and exports](#11--documents-and-exports) — receiving a file, the share sheet
- [13 · Self-review: the Android lines](#13--self-review-the-android-lines)

---

## 1 · Where else to look

A rename, removal or restyle (`app-development:product-ux.md` §1) also covers:

- `strings.xml`, and every `contentDescription` and `stateDescription`;
- notification channel names, which people see in system settings;
- widgets, tiles, app shortcuts and share-sheet labels;
- permission explanations, and the launcher label;
- `adb` scripts and journeys that find a control by its text.

## 3 · Guided flows

**A grid of calendar days or time slots can be selected by dragging. Default.**

- A plain tap still toggles one cell, and the page still scrolls: start the drag only after the finger rests.
- Give TalkBack and keyboard users a way that needs no drag.
- Keep the "which cells does this rectangle touch" maths in a pure function, and unit-test it.

## 4 · Navigation

- **The bottom bar holds three to five destinations of equal importance**
  (<https://developer.android.com/develop/ui/compose/components/navigation-bar>).
- **Nothing ends up hidden behind it.** When a date field opens a calendar, scroll until the field and the whole
  calendar are visible above the bar.
- **Swiping between tabs is optional. Default: off.** If the owner wants it:
  - require a clear sideways swipe or a flick, or it fights with scrolling;
  - turn it off on pages with unsaved input or their own sideways gesture;
  - animate a tap and a swipe the same way.
- **Secondary actions on a detail page go in the overflow menu,** not in a row of buttons.

## 4a · Links that open the app

The method, the fallback page and the free host are in `app-development:product-ux.md` §4a. On Android the link
is a verified **App Link** (<https://developer.android.com/training/app-links>). **Evidence:** one feature,
released and checked end to end.

**`/.well-known/assetlinks.json`:**

- One statement per package name, so every `applicationIdSuffix` variant signed with the same key. Relation
  `delegate_permission/common.handle_all_urls`, and `sha256_cert_fingerprints` of the signing certificate.
- **With Play App Signing, use the app signing key's SHA-256 from Play Console,** not the upload key's.

**The manifest:**

```xml
<intent-filter android:autoVerify="true">
    <action android:name="android.intent.action.VIEW" />
    <category android:name="android.intent.category.DEFAULT" />
    <category android:name="android.intent.category.BROWSABLE" />
    <data android:scheme="https" android:host="<host>" android:pathPrefix="/<path>/" />
</intent-filter>
```

- **If the launcher uses activity aliases switched on and off** (a discreet icon, §9), put the filter on every
  alias. A disabled alias receives nothing.

**Handling it:**

- In a `singleTask` activity, handle the link in `onCreate` (when `savedInstanceState == null`) and in
  `onNewIntent`. Clear `intent.action` once it's handled, so recreating the activity doesn't handle it again.
- **The fallback page's button** opens the app even when the link isn't verified:
  `intent://<host>/<path>/<id>#Intent;scheme=https;package=<package>;end`.
- **The unit test that ties it together** reads the manifest (host and path on every alias), the URL constant,
  and `assetlinks.json`'s fingerprint, and checks them against the signing record.

**Check it:**

- Google's Digital Asset Links API lists the package and fingerprint:
  `https://digitalassetlinks.googleapis.com/v1/statements:list?source.web.site=https://<host>&relation=delegate_permission/common.handle_all_urls`.
- On a device, `adb shell pm get-app-links <package>` shows the domain as `verified`.
  `adb shell pm verify-app-links --re-verify <package>` checks again.

## 5 · Components and hierarchy

**Graphics are silent to TalkBack unless you describe them** (`app-development:product-ux.md` §5). Anything drawn on
a `Canvas` has no accessibility information of its own.

- **Describe the whole graphic once:** `Modifier.semantics { contentDescription = "Groceries, 40% of spending" }`.
  Merge or clear the semantics of the pieces inside, so it isn't read twice.
- **Report progress with `progressBarRangeInfo`,** and a stage with `stateDescription` ("Step 2 of 4, Shipped").
- **Add a label or icon wherever colour carries meaning,** and check the contrast in both themes.
- **A bar that can be tapped is at least 48 dp tall.**

## 6 · Waiting, failure and status

**No pop-up messages by default** (`app-development:product-ux.md` §6). Success shows in the screen's own state;
an error is text next to the control that failed. Anything the person must act on stays on the page.

- **Never a `Toast`.** It can't be dismissed, and for an app targeting Android 11 or later `setGravity` does nothing
  on a text toast, so it can't be moved off the navigation
  (<https://developer.android.com/reference/android/widget/Toast#setGravity(int,%20int,%20int)>).
- **A snackbar only where it is unavoidable, or asked for:**
  - **Give it a close button:** `showSnackbar(message, withDismissAction = true)`.
  - **One `SnackbarHost`, passed as `snackbarHost` to the `Scaffold` that owns the bottom bar and the floating
    action button.** Material 3's `Scaffold` lays it out above both. A host drawn in a `Box`, or in an inner
    `Scaffold` that doesn't know about the bar, covers the bar until it times out.
  - **On a wide screen with a navigation rail,** keep it in the content pane, not across the rail.
- **Pin it with a source test** in the app module's JVM tests. A test's working directory is the module:

```kotlin
@Test fun noPopUpMessagesOutsideTheAllowList() {
    val allowed = setOf<String>() // paths under src/main, each with a reason in a comment
    val hits = File("src/main").walk()
        .filter { it.extension == "kt" }
        .filter { f -> f.readText().let { t -> listOf("SnackbarHostState", "showSnackbar(", "Toast.makeText(").any { it in t } } }
        .map { it.relativeTo(File("src/main")).invariantSeparatorsPath }
        .filterNot { it in allowed }
        .toList()
    check(hits.isEmpty()) { "Pop-up messages outside the allow-list: $hits" }
}
```

**In one app** about 45 snackbar calls came out. Errors became one shared composable: a line under the control that
failed, or one line per page above the bottom button and the `NavigationBar`. A test like the one above fails if
`SnackbarHostState` or `showSnackbar` returns.

**Work that outlives the screen:**

| Work | Use |
|---|---|
| Short, or can wait | WorkManager |
| A large upload or download the person started | A user-initiated data transfer job (Android 14 and later) |
| A request of several minutes that streams its answer | A foreground service of type `dataSync`, started from the person's tap |

- `shortService` stops after about three minutes
  (<https://developer.android.com/develop/background-work/services/fgs/service-types>), so it doesn't suit a long
  request.
- `dataSync` has a daily budget from Android 15 (`target-sdk-gotchas.md`). Google's advice on which to choose:
  <https://developer.android.com/about/versions/15/changes/datasync-migration>.
- The notification says what is happening in neutral words, such as "Export in progress". Set a public version
  for the lock screen that says less.

**Permissions** are asked for at the feature that needs them, and a refusal leaves another way to finish
(`permissions-storage-cloud.md`).

## 7 · Settings

- **A reminders section has no checkmark while the system blocks notifications.** Check
  `NotificationManagerCompat.areNotificationsEnabled()` and the channel's importance each time the screen resumes:
  the person may have just come back from system settings.
- **The same goes for anything the system can switch off:** exact alarms, location, background work. The stored
  setting says what the person wants; the system says whether it works.

## 8 · Two phones

- **Remember the other phone's last address.** Try it first, then scan the network.
- **A "can't find the other phone" message keeps looking while it is on screen,** and closes itself when they meet.
- **Test with two emulators or phones** (`windows-toolchain-and-emulators.md`).

## 9 · Privacy people can see

| Want | Use | Know |
|---|---|---|
| No screenshots or recordings | `FLAG_SECURE` on the window | Default it on in release for sensitive apps, with a setting. Debug builds can leave it off, so tests can take screenshots |
| A blank card in Recents | `setRecentsScreenshotEnabled(false)`, API 33 | Covers Recents only. The person can still take a screenshot |
| Copied text hidden in the clipboard preview | `ClipDescription.EXTRA_IS_SENSITIVE`; below API 33, the string `"android.content.extra.IS_SENSITIVE"` | It only hides the preview. Other apps can paste the text as before |
| The least location | `ACCESS_COARSE_LOCATION`, asked for at the question that uses it | Store the place name, not the coordinates. A geocoder may send them to a service: say so, and let people type a place |

**Keys and tokens.** Encrypt a stored key with an Android Keystore key
(<https://developer.android.com/privacy-and-security/keystore>). That key can't be taken off the phone, so what it
wraps doesn't survive a restore (§10). For tests, keep the real key in a proxy on the development machine
(`app-development:ai-features.md` §7). An emulator reaches the machine through a fixed alias listed on Google's
emulator networking page (<https://developer.android.com/studio/run/emulator-networking>), and a phone on USB needs a
port forward. Allow plain HTTP to the proxy in a debug-only network security config.

**App lock reacts to events, so each event is a test case:** the app opens, the screen goes off, a minute away, back
from another app, and the phone unlocked with the app already in front. The last is the easiest to miss. Failure
modes to look for:

- **The prompt started while the phone was locking,** and the system cancelled it. Wait for window focus, screen on
  and no keyguard.
- **The Unlock button then did nothing until a restart.** The biometric library still believed a prompt was showing
  and ignored new requests. Give each prompt a new host fragment.
- **A cancel is not an error.** Show no message. If the system cancelled it, ask once more, never in a loop.
- **Ignore a result from before the phone locked.**

These come from reading code and platform behaviour, and not every one has been confirmed on a phone. Test each
on one.

**A second launcher icon or name** is an `activity-alias` that a setting enables. Clearing the app's storage resets the
setting, but Android keeps the alias. Compare the two at every start, and enable the new alias before disabling the
old one.

## 10 · Upgrades and recovery

- **One signing key for the life of the app.** Android refuses an update signed with a different key, and
  uninstalling to get past that deletes the data. Have the release build check the certificate's fingerprint.
- **Test the upgrade itself:** install the last release, fill it with realistic data, then `adb install -r` the new
  one.
- **Schema changes** follow `permissions-storage-cloud.md`: an exported schema, a real migration, no destructive
  fallback.

**Auto Backup copies app data to the person's Google account unless you decide otherwise.** It is on by default,
needs no permission and no sign-in, and runs without the app open, so write the decision down
(<https://developer.android.com/identity/data/autobackup>).

- **What it is.** A private folder per app in the person's Google Drive, 25 MB at most, not counted against their
  quota. Only the latest backup is kept, and nobody can read it, the person included. It runs about nightly when
  backup is on and the phone is idle and on Wi-Fi, and some phones never run it. Over 25 MB, it is skipped.
- **Decide per store, in the spec and on the Settings screen.** Say what is copied, what never is, and what the
  person needs to restore. For sensitive data, copy nothing by default.
- **One rules file per Android generation.** Android 12 and later read `android:dataExtractionRules`, with separate
  `<cloud-backup>` and `<device-transfer>` sections (`target-sdk-gotchas.md`). Android 11 and earlier read
  `android:fullBackupContent`. On Android 12 and later, `allowBackup="false"` can leave device-to-device transfer on
  for some makers' phones, so exclude in the rules too.
- **For sensitive data, back up one file you made.** An `<include>` rule switches the default off, so listing only
  an export file backs up only that file. Encrypt it yourself, with a key the person holds. The copy is then your
  format, not a database that carries a per-install identity (`permissions-storage-cloud.md`).
- **The rules are static, so the Settings switch works through the file.** On: write or refresh the export. Off:
  delete it. Default off.
- **Don't count on the system's encryption alone.** From Android 9, cloud backups get a client-side secret only
  when backup is on and the phone has a screen lock. `disableIfNoEncryptionCapabilities="true"` in
  `<cloud-backup>` refuses a backup that can't be encrypted, but device-to-device transfers aren't covered.
- **Not everything comes back.** Keystore-wrapped keys are useless on a new phone. `noBackupFilesDir` and cache
  are never copied. Exclude files tied to one device, such as a push token.
- **A restored install is a first launch with a file already there.** Detect it, lead the welcome page with
  Restore, and let the person start fresh instead. Restoring adds what is missing and never removes, and starting
  a new profile over a restored file leaves the old one alone.
- **Test it:** `adb shell bmgr enable true`, `adb shell bmgr backupnow <package>`, uninstall, reinstall, then check
  what came back and what the welcome page says. Use realistic data. Google's steps, including the local
  transport, are at <https://developer.android.com/identity/data/testingbackup>.

## 11 · Documents and exports

**Receiving a file** the person was sent, such as a sealed sync or backup file from a messaging app, should need no
"open a file" step (`app-development:product-ux.md` §8).

- **Declare an intent filter.** `ACTION_VIEW` covers a tapped file, and `ACTION_SEND` the share sheet. Each carries
  `android.intent.category.DEFAULT` and a `<data android:mimeType>`
  (<https://developer.android.com/training/sharing/receive>).
- **Read the `content://` URI you are given** with `ContentResolver.openInputStream`. You get no file path, and the
  sender's read grant is temporary, so copy what you need before the screen closes.
- **Decide what a file is from its contents,** a header and a version, and not from its name or MIME type. A
  messaging app can label a custom file type as generic data, so test with the apps your people use.
- **If the app is locked, copy the file into private storage at once** and import it after unlock. Show nothing
  about it on the lock screen (§9).

**Sharing a file out.** Use a `FileProvider` and `Intent.FLAG_GRANT_READ_URI_PERMISSION`, through
`Intent.createChooser` (<https://developer.android.com/training/secure-file-sharing>). Never hand another app a
`file://` URI. Mark copied text sensitive (§9).

## 13 · Self-review: the Android lines

Add these to `app-development:product-ux.md` §13:

1. Are touch targets at least 48 dp (<https://developer.android.com/guide/topics/ui/accessibility/apps>)?
2. Does TalkBack name every icon button, and say what is selected, shared or private?
3. Does each screen hold at 200% font size, on a narrow phone, with the keyboard open?
4. Is the last item on every scrolling page clear of the bottom bar and the system bars?
5. Was the flow run on a build shrunk by R8, not only on debug?
6. Did every regular expression run on a device? Android's engine is not the JDK's, so a pattern or flag that
   passes a host test can fail on a phone
   (<https://developer.android.com/reference/java/util/regex/Pattern>).
7. Were permission refusals, blocked notifications and the launcher alias checked on a device?
8. Did a file received through the share sheet, and one received while the app was locked, import on a device?
9. Is there no `Toast`, and is every snackbar dismissible (`withDismissAction`), hosted by the `Scaffold` that owns the
   bottom bar, and clear of a navigation rail (§6)?
