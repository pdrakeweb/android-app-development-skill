# The Design Phase — Android overlay

Android overlay for `app-development:design-phase.md`. Read that first; this file adds only what is Android-specific.

Section numbers match the general file, so `§4` means the same slot in both.

**Contents**

- [2 · Material's colour roles are not enough on their own](#2--materials-colour-roles-are-not-enough-on-their-own) — the Compose form of the semantic token set
- [4 · Generating the theme](#4--generating-the-theme) — seed colour to `ColorScheme`
- [5 · Contrast on Android](#5--contrast-on-android)
- [5a · The UI elements catalogue in Compose](#5a--the-ui-elements-catalogue-in-compose) — one shared file, a preview per state, Material 3 to wrap or build
- [5b · Designing each screen change in Compose](#5b--designing-each-screen-change-in-compose) — tokens only, layout logic on the JVM
- [5c · Pictures, flow openings and halos in Compose](#5c--pictures-flow-openings-and-halos-in-compose) — Canvas from tokens, fades, halos, side effects after the button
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

**Where each token goes in Compose**, so the token table and the code have one name for each thing:

| Token | Compose home |
|---|---|
| Palette roles, light and dark | The Material `ColorScheme` for each, plus your semantic set (above) |
| Type roles | `Typography`, read as `MaterialTheme.typography.titleMedium` and so on |
| Corner radii | `Shapes` |
| Spacing scale, minimum touch target | An `@Immutable` object or `CompositionLocal` of `Dp` values. The touch target is 48 dp |
| Card and button treatments | The shared elements (§5a), not each screen |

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

The contrast unit test runs on the JVM with no device. Point it at the palette objects the theme
itself uses, not copies of the hex values, so a token change can't skip it. Pair at least body and
secondary text with the background and the card colour, and `onPrimary` with `primary`, in every
palette.

---

## 5a · The UI elements catalogue in Compose

- **One shared file of elements,** such as `ui/components/Elements.kt` (split it by kind once it
  passes a few hundred lines, in one package). The catalogue in `docs/DESIGN_PROCESS.md` names the
  composable and the file.
- **Each element styles itself from the theme** (`MaterialTheme.colorScheme`, the semantic local,
  `MaterialTheme.typography`, `Shapes`, the spacing object). A screen passes it content and callbacks,
  not colours or sizes.
- **A `@Preview` for each state the catalogue lists,** light and dark. The previews are the first
  slice's evidence that the elements exist, and the next screen's quickest look at what is available.

### Wrap Material 3, or build

For each group of the suggested set (`app-development:design-phase.md`, the catalogue section), what
Material 3 already gives you. **Wrap it** in a named element that applies the treatment, so screens call
the element and never style a raw Material component themselves. **Build** the rest from `Row`,
`Column`, `Box` and `Canvas`.

| Group | Wrap | Build |
|---|---|---|
| **Structure** | `Scaffold`, `TopAppBar`, `Card` / `ElevatedCard` / `OutlinedCard`, `HorizontalDivider`, `NavigationBar`, `ModalBottomSheet`, `AlertDialog` | Hero or next-up card, locked card, section header with hairline and action |
| **Type and labels** | `Typography` roles: `display*` for the title, `title*` for cards, `label*` for eyebrows, `body*`, `bodySmall` for captions. An accent word is a `SpanStyle` in an `AnnotatedString` | Bullets, banner or notice |
| **Navigation** | `ListItem` with `trailingContent`, `DropdownMenu`, `PrimaryTabRow`, `SingleChoiceSegmentedButtonRow`, `ExposedDropdownMenuBox` for a jump-to title | |
| **Input and choice** | `Button`, `FilledTonalButton`, `OutlinedButton`, `TextButton`, `IconButton`, `RadioButton`, `Checkbox`, `Switch`, `FilterChip`, `OutlinedTextField` (its `placeholder` is the greyed example), `ExposedDropdownMenuBox` with an editable field for type-ahead, `Slider`, `DatePicker`, `TimePicker` | Option card, answer tiles, chip frame with select all, rating row. Make each whole row the click target, with `Modifier.selectable` or `toggleable` and the matching `Role` |
| **Status and progress** | `LinearProgressIndicator`, `CircularProgressIndicator`, `Badge` / `BadgedBox` | Stepper, segmented progress, empty, error and waiting states |
| **Time and sequence** | `DatePicker` for picking a date | Timeline rail, period strip, a calendar that shows things (not only picks), countdown |
| **Grouping and density** | `AnimatedVisibility` for the fold | Fold row with a count, a section that folds to a checked row, key and value rows, pill, ownership mark |
| **Content** | `LazyVerticalGrid` for thumbnails | Message bubble, quote block, media viewer, hidden content with an unlock, placeholder |
| **Feedback** | A status line or icon in the screen's own state; where a pop-up is unavoidable, `showSnackbar(message, withDismissAction = true)` through the `Scaffold`'s `snackbarHost` (`product-ux.md` §6); `AlertDialog` for a confirmation that states its cost | What's-new card, permission-refused row with retry |

**Hidden or blurred content:** `Modifier.blur` works only on Android 12 (API 31) and later, and is
ignored below it. It is also only visual: the text is still in the accessibility tree. So hide content
by not composing it, or by drawing a placeholder over it with `clearAndSetSemantics`, and use blur only
as decoration on top.

---

## 5b · Designing each screen change in Compose

- **Tokens only in a feature screen:** no `Color(0x…)`, no literal `.sp`, no stray `dp` that the
  spacing scale already names. One primary `Button` per screen; the rest are tonal, outlined or text
  buttons.
- **Keep the layout's pure logic out of the composable:** what counts as now, later and done, the
  labels, the counts. Write it as `internal` functions in the same file and test them from the
  module's JVM unit tests (`src/test`), which can see `internal`. A Feature Worker runs those tests
  and nothing that draws the screen.
- **A worker can't see the screen.** No emulator, and Android Studio's previews are not something a
  headless session looks at. So it names the elements it chose and what to look at once it is
  released (`app-development:design-phase.md`).

---

## 5c · Pictures, flow openings and halos in Compose

- **Draw with `Canvas` or `Modifier.drawWithCache`, taking the colours as a parameter:** a small data
  class of role colours filled from `MaterialTheme.colorScheme` and the semantic local. The same draw
  function then gives the full-colour picture and the see-through white one for a hero card, where
  each role becomes `Color.White.copy(alpha = …)` at its own strength.
- **Decorative:** a `Canvas` has no semantics of its own, so give it none. Wrap anything else
  decorative in `Modifier.clearAndSetSemantics {}`.
- **Fade a picture out toward the text** with an offscreen layer and a gradient mask:

  ```kotlin
  Modifier
      .graphicsLayer { compositingStrategy = CompositingStrategy.Offscreen; alpha = 0.55f }
      .drawWithContent {
          drawContent()
          drawRect(Brush.horizontalGradient(listOf(Color.Transparent, Color.Black)), blendMode = BlendMode.DstIn)
      }
  ```

  Add a vertical gradient the same way for the fade toward the bottom.
- **A halo behind a group:** one `drawBehind` on the group's `Box`, drawing a circle filled with
  `Brush.radialGradient(listOf(background, background.copy(alpha = 0f)))`, where `background` is the
  page's own colour. Not one per avatar.
- **Side effects start from the button, not from composition.** A timer or permission request in a
  `LaunchedEffect(Unit)` on the flow's first screen still fires as before, and the opening page now
  sits in front of it. Start them from the button's `onClick`, or key the effect on a "started" state.
  Ask a permission with `rememberLauncherForActivityResult(RequestPermission())`, launched from that
  click.
- **"Does it show" is `internal` pure functions** beside the composable, tested from `src/test` like the
  rest of the layout logic (§5b).
- **The logo stays inside the app:** not on a discreet `activity-alias` launcher icon, not as a
  notification icon, and not in Recents.
- **Porting to SVG for the mock-ups** is close to one to one: `drawCircle` is `<circle>`, a
  `Brush.radialGradient` is `<radialGradient>`, a `Path` is `<path>`, and dp become SVG units.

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
