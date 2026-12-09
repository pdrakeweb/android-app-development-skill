# The Design Phase — Android overlay

Android overlay for `app-development:design-phase.md`. Read that first; this file adds only what is Android-specific.

Section numbers match the general file, so `§4` means the same slot in both.

**Contents**

- [2 · Material's colour roles are not enough on their own](#2--materials-colour-roles-are-not-enough-on-their-own) — the Compose form of the semantic token set
- [4 · Generating the theme](#4--generating-the-theme) — seed colour to `ColorScheme`
- [5 · Contrast on Android](#5--contrast-on-android)
- [6 · The design review on Android](#6--the-design-review-on-android) — capture and the Android seat
- [7 · Turning findings into tests](#7--turning-findings-into-tests) — shrinking the window with adb
- [8 · Tooling](#8--tooling)

---

## 2 · Material's colour roles are not enough on their own

In `panel-remote`, a single Material role — `surfaceVariant` — ended up carrying the control keys,
the settings cards, and a progress track at the same time.

The fix is a **semantic token set of your own, alongside the Material scheme** — an `@Immutable`
data class supplied through a `CompositionLocal`:

```kotlin
@Immutable
data class ControlColors(
    val keyFill: Color,          // resting key
    val keyContent: Color,       // glyphs and labels on a resting key
    val keyPressedFill: Color,
    val keyPressedContent: Color,
    val keyBorder: Color,        // zero width where the fill alone separates it
)

val LocalControlColors = staticCompositionLocalOf { DarkControls }
```

---

## 4 · Generating the theme

The routes to a scheme from a seed colour:

- **Material Theme Builder** (<https://m3.material.io/theme-builder>) is the interactive route: pick
  a seed, export a Compose `Theme.kt` / `Color.kt`.
- **`material-color-utilities`** is the programmatic route, and the one to prefer in an agent
  workflow because it is reproducible and diffable: convert the seed to HCT, build a
  `SchemeTonalSpot` (or another scheme class) for light/dark at a chosen contrast level, and read
  the roles off it. **MaterialKolor** is the Kotlin Multiplatform port of the same library, usable
  directly from Compose.
- Google's **`jetpack-compose/theming/styles`** skill owns the current Compose theming API surface —
  install it for this phase rather than working from memory (`ecosystem.md` §2).

The palette-swappable theme, in Compose:

```kotlin
@Composable
fun AppTheme(palette: Palette = DefaultPalette, content: @Composable () -> Unit) {
    CompositionLocalProvider(LocalControlColors provides controlsFor(palette)) {
        MaterialTheme(colorScheme = schemeFor(palette), content = content)
    }
}
```

---

## 5 · Contrast on Android

Android's guidance names the AA text pair only, in `sp` rather than points
(<https://developer.android.com/guide/topics/ui/accessibility/apps>).

The contrast unit test runs on the JVM with no device.

---

## 6 · The design review on Android

**Capture.** See `${CLAUDE_SKILL_DIR}/scripts/verify-install.sh` for getting the app up, and the
toolchain reference for `exec-out screencap`. State the API level per device in the inventory.

**The Android seat** for the three-seat review:

| Seat | Owns |
|---|---|
| **Android Platform** | Material 3 fidelity, `WindowSizeClass` and adaptive layout, insets and edge-to-edge, touch targets, predictive back, IME |

The council reference for this review is `ecosystem.md`, together with
`app-development:user-calibration.md` §11. In the cross-examination example, the "ripple/pressed
frame" was a Material one.

---

## 7 · Turning findings into tests

**You do not need a second AVD to test a compact-height window.** `adb shell wm size` and
`wm density` reshape the current one; reset both afterwards in the scenario's cleanup step. That
technique is what makes adaptive-layout findings cheap to regression-test.

Touch-target minimums are stated in dp; the absence of a `NavigationBar` for a three-route app is the
"deliberately not a defect" example.

---

## 8 · Tooling

| Tool | Use it for | Notes |
|---|---|---|
| **Material Theme Builder** | Interactive seed → scheme, exports Compose `Theme.kt` | Web tool; hand-off is a file, not a pipeline |
| **`material-color-utilities` / MaterialKolor** | Programmatic seed → scheme | Prefer in an agent workflow: reproducible, diffable, scriptable across palettes |
| **Google `jetpack-compose/theming/styles`** | Current Compose theming APIs | Install for this phase (`ecosystem.md` §2) |
| **Google `jetpack-compose/adaptive`** | `WindowSizeClass` and adaptive layout | Install before any multi-form-factor layout work — most P0s in the corpus's review were adaptive-layout failures |
| **Google `system/edge-to-edge`** | Insets, system bars | Mandatory at `targetSdk` 36 (`platform-currency.md` §4) |
| **`hamen/compose_skill`** | Scored Compose audit with every deduction cited | A cheaper single-pass alternative to the full council for a UI-light app (`ecosystem.md` §5) |

For Claude Design, the Android theme is a Compose `ColorScheme`: Claude Design produces HTML
artboards, not a `ColorScheme`.
