# Brand, Theme & Color System

The single source of truth for how this product looks. **Any new screen, component, chart,
email, slide or marketing asset follows this document.** If something here is wrong or missing,
change this file first, then the code — never the other way round.

| | |
|---|---|
| **Status** | Adopted — product name **Evidline**; primary color stays the shipped blue `#1A5FD0` (§3) |
| **Applies to** | `apps/web` (UI), marketing, docs, exported reports, slides |
| **Code that implements it** | `apps/web/src/app/globals.css` (tokens), `apps/web/tailwind.config.ts`, `apps/web/src/components/Logo.tsx` |
| **Logo files** | The logo is the **name only** (no icon): bold "Evid" in ink + regular "line" in brand blue. In-app: `apps/web/src/components/Logo.tsx`. Files: `assets/brand/evidline-wordmark.svg`, `evidline-wordmark-dark.svg`, and a plain "E" tile `evidline-favicon.svg` (also `apps/web/src/app/icon.svg`) used only where a word cannot fit (browser tab). |

---

## 1. Name

The product is **Evidline** (chosen 2026-12-12; formerly "AuditMind AI"). Reference the name from **one** place (`apps/web/src/components/Logo.tsx` and the metadata in `apps/web/src/app/layout.tsx`).

Internal identifiers deliberately keep the old name — Python packages (`auditmind_api`), `AUDITMIND_*` env vars, DB schemas, the `auditmind:theme` storage key, the seeded demo password — renaming them would break deployments and data for no user-visible gain.

**Not yet done:** a trademark search (e.g. IP Australia) and registering a domain (`evidline.ai` / `evidline.io` were free when checked; `evidline.com` is taken).

Naming rules:

- Internal identifiers (`auditmind_api`, `AUDITMIND_*` env vars, database schemas) **never** change
  with the brand. Users do not see them, and renaming them risks data and deployments.
- Before adopting a name: check the registry for domains, search for existing products in audit /
  finance / AI, and run a trademark search (IP Australia for AU). A web search is **not** legal
  clearance.
- The assistant keeps its own name, **Ray**, and its own identity color (§4.4).

## 2. Design principles

1. **Calm over clever.** Auditors read dense tables and long documents all day. White space, clear
   hierarchy and restrained color beat decoration.
2. **One accent.** One brand color. Everything else is neutral. Color is information first.
3. **Evidence is the hero.** The product's promise is that every finding traces to cited source
   evidence. The one memorable visual element is the *evidence highlight* (§4.3).
4. **Trust through precision.** Exact numbers, monospaced amounts, real dates, visible sources. No
   vague "AI magic" language or glowing gradients.
5. **Never color alone.** Every status carries a label or icon as well as a color.
6. **Accessible by default.** WCAG 2.2 AA minimum, keyboard-first, readable in light and dark.

## 3. Theme

**Light-first.** Light is the default and the theme all marketing and exported reports use. Dark
is a full, supported secondary theme (user setting: system / light / dark, stored under
`auditmind:theme`, applied before first paint via `data-theme="dark"` on `<html>`).

### 3.1 Brand colors

| Token | Light | Dark | Use |
|---|---|---|---|
| **Primary** | `#0B6B63` deep teal | `#4FD1C5` | Primary buttons, links, active navigation, focus ring |
| Primary hover | `#09564F` | `#7EE0D6` | Hover / pressed |
| Primary tint | `#E3F3F1` | `#12302F` | Selected rows, subtle badges, callouts |
| Navy ink | `#0F1B2D` | — | Headings, logo wordmark on light |

> **Decision (2026-12-12): keep the shipped blue `#1A5FD0`** — it matches the approved logo and avoids an app-wide restyle. Teal remains a documented alternative: teal was the recommended primary — most audit/finance tools are blue, and
> teal reads as "verified / assured". If blue is preferred, use `#1A5FD0` (light) / `#8DB8FF`
> (dark); every other rule in this document is unchanged. **The app currently ships blue
> `#1A5FD0`** until the teal decision is applied.

### 3.2 Neutrals

| Token | Light | Dark | Use |
|---|---|---|---|
| `ink` (text) | `#0F1B2D` | `#E8EEF3` | Body and headings |
| `ink-secondary` | `#4A5668` | `#A9B4C0` | Secondary text, labels |
| `ink-muted` | `#6B7585` | `#8794A3` | Hints, placeholders (large/auxiliary text only) |
| `paper` (page) | `#FFFFFF` | `#0E1A24` | Page background |
| `surface` (panel) | `#F6F8FA` | `#14232F` | Cards, sidebars, table headers |
| `line` | `#D7DDE4` | `#26384A` | Dividers, borders (decorative) |
| `line-strong` | `#9AA5B3` | `#4A5E73` | Input borders and anything that must be *seen* (≥ 3:1) |

### 3.3 Status & risk colors (semantic — never decorative)

| Meaning | Text/icon (light) | Background (light) | Text (dark) | Background (dark) |
|---|---|---|---|---|
| **Critical** | `#B71C1C` | `#FDECEA` | `#F27C75` | `#3A1A1A` |
| **High** | `#B23A0A` | `#FDEBDD` | `#FF9A5C` | `#3A2214` |
| **Medium** | `#8A5A00` | `#FFF4CC` | `#F2C94C` | `#33290F` |
| **Low / Verified** | `#13763A` | `#E8F6EE` | `#5FD38D` | `#14281D` |
| **Info** | `#0B6B63` | `#E3F3F1` | `#4FD1C5` | `#12302F` |

Fixes a defect in the previous theme: *High* and *Medium* used the **same** amber, so the two
severities were indistinguishable. They are now distinct (orange vs. gold).

Rules:

- A risk chip is **always** `icon + word + color` (e.g. ▲ High), never a bare colored dot.
- Red, orange, gold and green are **reserved** for risk and status. Never use them for decoration,
  charts' category colors, or brand accents.
- Ray's red (§4.4) is an identity color, not a severity color. Never place it next to a risk chip
  as if it were one.

### 3.4 Contrast (verified)

All text pairs below were computed against WCAG relative luminance. Minimum is 4.5:1 for text,
3:1 for large text and UI boundaries.

| Pair | Ratio |
|---|---|
| Navy ink on white | 17.3 : 1 |
| Secondary text `#4A5668` on white | 7.4 : 1 |
| Muted text `#6B7585` on white | 4.7 : 1 |
| Primary teal `#0B6B63` on white / on `#F6F8FA` | 6.4 : 1 / 6.0 : 1 |
| White text on primary button | 6.4 : 1 |
| Primary teal on primary tint `#E3F3F1` | 5.6 : 1 |
| Critical `#B71C1C` on white / on its bg | 6.6 : 1 / 5.7 : 1 |
| High `#B23A0A` on white / on its bg | 6.0 : 1 / 5.2 : 1 |
| Medium `#8A5A00` on its bg `#FFF4CC` | 5.4 : 1 |
| Low `#13763A` on white / on its bg | 5.7 : 1 / 5.1 : 1 |
| Dark: primary `#4FD1C5` on `#0E1A24` | 9.5 : 1 |
| Dark: text `#E8EEF3` on `#0E1A24` | 15.1 : 1 |
| Dark: High `#FF9A5C` / Medium `#F2C94C` on `#0E1A24` | 8.4 : 1 / 11.1 : 1 |

`line` (`#D7DDE4`, 1.4 : 1) is **decorative only**. Any border a user must perceive to operate a
control (inputs, checkboxes) uses `line-strong`.

If you introduce a new color pair, compute its ratio before merging and add it here.

## 4. Signature elements

### 4.1 Typography

- **Interface & marketing:** DM Sans (400 / 500 / 700), loaded through `next/font/google`
  (`--font-dm-sans`); fallbacks Roboto → system UI.
- **Numbers, amounts, IDs, hashes, code:** JetBrains Mono (`--font-jetbrains-mono`), with
  tabular numerals so columns of amounts align.
- Scale (px): 12 caption · 14 body-small · 16 body · 18 lead · 20 / 24 / 32 headings · 48+ hero
  only.
- Body weight 400, labels 500, headings 500–700. Never light (300) on tinted backgrounds.
- Line height 1.5 body, 1.2–1.3 headings. Max line length ≈ 72 characters for reading text.

### 4.2 Shape, spacing, elevation

- Base spacing unit **4 px**; use multiples (4, 8, 12, 16, 24, 32, 48).
- Radius: **6 px** controls, **12 px** cards and panels, **16 px** logo tile and large surfaces.
- Elevation: prefer a 1 px `line` border over shadows. Shadows only for floating layers
  (menus, dialogs): `0 8px 24px rgb(15 27 45 / 0.12)`.
- Density: tables default to **compact** rows (auditors scan thousands); offer comfortable as an
  option, never the reverse.

### 4.3 The evidence highlight (the signature)

Wherever a finding, answer or report cites a source passage, the cited text is shown with a soft
highlighter background:

| | Light | Dark |
|---|---|---|
| Background | `#FEF3C7` | `#4A3F14` |
| Text | navy ink (15.5 : 1) | `#F4E7B0` |

- It marks **only** source-quoted evidence — never general emphasis.
- Always paired with the citation (document, page / offset) so it can be verified.
- This is the one place a warm yellow appears outside the *Medium* risk chip; keep the two
  visually separate (highlight = background wash on quoted text; Medium = chip with icon + label).

### 4.4 Ray (the assistant)

Ray keeps a distinct identity so it never reads as a risk signal:

- Ray mark color: **`#FF3621`** tile with a white glyph (existing `RayIcon.tsx`).
- Used only for the Ray mark and Ray-specific affordances. Not for chrome, links or buttons.

## 5. Data visualisation

- **Categorical series** (colour-blind-safe Okabe–Ito set), in this order, max 6 per chart:
  `#0072B2` blue · `#E69F00` orange · `#009E73` green · `#CC79A7` pink · `#56B4E9` sky ·
  `#D55E00` vermilion. Do not use more; group the rest into "Other" (`#9AA5B3`).
- **Do not** reuse risk colors for categories — a red bar must mean "critical" and nothing else.
- **Sequential** (one metric, low → high): single-hue ramp of the primary, `#E3F3F1` → `#0B6B63`.
- **Diverging** (above / below a baseline): teal ↔ orange, neutral midpoint `#F6F8FA`.
- Every series is also distinguishable without color (direct labels, markers or line styles); every
  chart has a title, axis labels with units, and an accessible text summary or data table.
- Gridlines `line`, axis text `ink-secondary`, no 3-D, no gradients, no dual axes unless unavoidable.

## 6. Logo

The in-app component is `components/Logo.tsx`; export final files to `assets/brand/` when the name is chosen.

- **Construction:** a flat, single-color mark on a rounded tile (16 px radius at 64 px) plus a
  wordmark in DM Sans Bold. One color, no gradient, no outline, no shadow.
- **Variants:** icon (tile only), horizontal lockup (icon + wordmark), and a dark-background
  lockup (light wordmark).
- **Clear space:** at least the height of the mark's dot / smallest feature on every side.
- **Minimum size:** icon 16 px (favicon), lockup 96 px wide.
- **Never:** recolor outside the palette, stretch, rotate, add effects, place on busy imagery, or
  re-set the wordmark in another typeface.
- When the name is finalised, redraw the mark to match it and keep the same construction rules.

## 7. Implementation map

How this document maps to `apps/web/src/app/globals.css` (RGB triplets, light on `:root`, dark
under `[data-theme="dark"]`):

| Token in code | Meaning in this doc | Currently in app | Target |
|---|---|---|---|
| `--brand` | Primary | `26 95 208` (blue) | `11 107 99` (teal) |
| `--btn-bg` / `--btn-text` | Primary button | `26 95 208` / white | `11 107 99` / white |
| `--ink`, `--ink-secondary`, `--ink-muted` | Text | `32 33 36` etc. | `15 27 45`, `74 86 104`, `107 117 133` |
| `--paper`, `--surface` | Page, panel | `255 255 255`, `248 249 250` | `255 255 255`, `246 248 250` |
| `--line`, `--line-strong` | Borders | `218 220 224` (both) | `215 221 228`, `154 165 179` |
| `--risk-critical` / `-bg` | Critical | `217 48 37` / `253 236 234` | `183 28 28` / `253 236 234` |
| `--risk-high` / `-bg` | High | `184 134 11` (same as medium) | `178 58 10` / `253 235 221` |
| `--risk-medium` / `-bg` | Medium | `184 134 11` | `138 90 0` / `255 244 204` |
| `--risk-low` / `-bg` | Low / Verified | `26 127 55` | `19 118 58` / `232 246 238` |

Migration notes: `line-strong` currently equals `line` (so input borders are nearly invisible —
fix when applying). Several tests assert dark-theme readability; run `make web-check` after any
token change.

## 8. Checklist for new UI

- [ ] Only palette tokens used — no raw hex in components (use `rgb(var(--token))` / Tailwind classes)
- [ ] Works in light **and** dark; checked in both
- [ ] Every text/background pair ≥ 4.5 : 1 (3 : 1 for large text and control boundaries)
- [ ] Status shown with icon + label, not color alone
- [ ] Focus ring visible (primary, 2 px, offset 2 px) and tab order sensible
- [ ] Amounts and IDs in mono with tabular numerals
- [ ] Empty, loading and error states designed (say what happened and what to do next)
- [ ] Cited evidence uses the highlight (§4.3) with its source attached
- [ ] No new color introduced without adding it, and its contrast, here
