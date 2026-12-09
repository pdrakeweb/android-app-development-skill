# Product UX — Android overlay

Android overlay for `app-development:product-ux.md`. Read that first; this file adds only what is Android-specific.

Section numbers match the general file, so `§6` means the same slot in both. The evidence is the same too: one
owner's feedback on one shipped app. **Default** marks taste, which the project's owner can change.

**Contents**

- [1 · Where else to look](#1--where-else-to-look) — the Android places a rename or fix has to reach
- [3 · Guided flows](#3--guided-flows) — drag to select in a grid
- [4 · Navigation](#4--navigation) — the bottom bar, swiping between tabs, the overflow menu
- [6 · Waiting, failure and status](#6--waiting-failure-and-status) — snackbars, and work that outlives the screen
- [7 · Settings](#7--settings) — a checkmark has to ask the system
- [8 · Two phones](#8--two-phones)
- [9 · Privacy people can see](#9--privacy-people-can-see) — screenshots, Recents, clipboard, app lock, launcher alias
- [10 · Upgrades](#10--upgrades) — one key, and an install over the last release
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

## 6 · Waiting, failure and status

**Success is a snackbar, not a dialog.** Keep it to one line, and show longer ones for longer. Anything the person
must act on stays on the page: a snackbar disappears.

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

## 10 · Upgrades

- **One signing key for the life of the app.** Android refuses an update signed with a different key, and
  uninstalling to get past that deletes the data. Have the release build check the certificate's fingerprint.
- **Test the upgrade itself:** install the last release, fill it with realistic data, then `adb install -r` the new
  one.
- **Schema changes** follow `permissions-storage-cloud.md`: an exported schema, a real migration, no destructive
  fallback.
- **On a restored install, offer Restore first.**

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
