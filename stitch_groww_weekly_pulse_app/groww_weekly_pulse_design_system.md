---
name: "Groww Weekly Pulse"
description: "Clean, calm fintech light-mode design system with editorial document clarity, #00D09C Groww green accent, and strict semantic status restraint."
---

## Overview

Groww Weekly Pulse is an internal product intelligence tool for Product, Growth, Support, and Leadership teams at Groww. The interface pairs a calm, high-clarity fintech light mode with an editorial, document-like reading experience so the weekly digest can be scanned in under a minute. White surfaces sit over a very light grey canvas, anchored by dark charcoal typography, crisp 1px borders, 12px rounded corners, and a single restrained green accent.

## Colors

The palette preserves Groww's signature green (`#00D09C`) as the brand accent (`groww-green`), paired with a deeper accessible green (`#006C4F`) for interactive primary buttons and green text links so white-on-green and green-on-white meet WCAG AA 4.5:1 contrast. Red is reserved strictly for negative sentiment and pipeline failures, and amber is reserved strictly for warnings.

```yaml
colors:
  groww-green: "#00D09C"
  groww-green-tint: "#E6FAF4"
  primary: "#006C4F"
  on-primary: "#FFFFFF"
  primary-container: "#BCFFE1"
  on-primary-container: "#002116"
  secondary: "#326853"
  on-secondary: "#FFFFFF"
  secondary-container: "#E4F5EB"
  on-secondary-container: "#111E18"
  surface: "#FFFFFF"
  surface-page: "#F8F9FA"
  surface-subtle: "#F1F5F9"
  surface-container: "#F1F5F9"
  surface-container-low: "#F8FAFC"
  on-surface: "#1E293B"
  on-surface-variant: "#475569"
  on-surface-muted: "#64748B"
  outline: "#CBD5E1"
  outline-variant: "#E2E8F0"
  error: "#BF0715"
  on-error: "#FFFFFF"
  error-container: "#FFEDEA"
  on-error-container: "#690005"
  warning: "#B56100"
  on-warning: "#060606"
  warning-container: "#FFEDE3"
  on-warning-container: "#4D2600"
  success: "#006C4F"
  on-success: "#FFFFFF"
  success-container: "#E4F5EB"
  on-success-container: "#003828"
```

## Typography

**Inter** serves as both the headline and body typeface for crisp numerical legibility (`tabular-nums`) and calm editorial reading. **Red Hat Mono** is used for run IDs, taxonomy versions, and pipeline token counts.

```yaml
typography:
  headline-lg:
    fontFamily: "Inter"
    fontSize: 28px
    fontWeight: 600
    lineHeight: 36px
    letterSpacing: -0.5px
  headline-md:
    fontFamily: "Inter"
    fontSize: 20px
    fontWeight: 600
    lineHeight: 28px
    letterSpacing: -0.3px
  headline-sm:
    fontFamily: "Inter"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: -0.1px
  title-md:
    fontFamily: "Inter"
    fontSize: 15px
    fontWeight: 600
    lineHeight: 22px
    letterSpacing: 0px
  body-lg:
    fontFamily: "Inter"
    fontSize: 15px
    fontWeight: 400
    lineHeight: 24px
    letterSpacing: 0px
  body-md:
    fontFamily: "Inter"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 22px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Inter"
    fontSize: 14px
    fontWeight: 500
    lineHeight: 20px
    letterSpacing: 0px
  label-md:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.1px
  label-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.2px
  mono-sm:
    fontFamily: "Red Hat Mono"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0px
```

## Layout & Spacing

Desktop-first application shell with a fixed 240px left sidebar (`Weekly Pulse`, `Themes`, `History`, `Pipeline`, `Settings`) and a fluid main workspace over `#F8F9FA`. The Weekly Pulse home view uses a 12-column editorial grid with a generous ~8fr document column and a ~4fr right rail for validation, stats, and delivery readiness. All spacing follows a 4px/8px grid.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section: 32px
  page-margin: 32px
```

## Elevation & Depth

Flat, tactile clarity via crisp 1px borders (`outline-variant` `#E2E8F0`) on white cards over the `#F8F9FA` page canvas. Avoid heavy drop shadows; reserve subtle elevation only for modal dialogs (`Deliver Pulse`).

## Shapes

Consistent `12px` rounded corners for cards, buttons, and inputs, with `8px` for nested chips/badges and `9999px` for status pills and progress bars.

```yaml
rounded:
  sm: 8px
  DEFAULT: 12px
  md: 12px
  lg: 16px
  full: 9999px
```

## Motion & Micro-interaction

Quiet, responsive transitions limited to color, border, and opacity changes. Nothing loops or distracts from reading.

```yaml
motion:
  state-change:
    duration: 120ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

- **Tone:** Calm, factual, and direct—built for a 60-second executive read.
- **Privacy & Verbatim Integrity:** Reviews are strictly anonymous (never show names, avatars, initials, emails, or IDs). Attribute quotes only by store and star rating (e.g., `Play Store, ★1`). Preserve quote wording verbatim including typos and ellipses.
- **Numbers:** Use `tabular-nums` for all counts, percentages, star ratings, and week codes (`2026-W52`).

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Modal** → `@components/modal.html` — `modal-standard`, `modal-alert`, `modal-drawer`
- **Table** → `@components/table.html` — `table-standard`, `table-interactive`, `table-selectable`
