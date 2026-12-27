---
name: "FundFacts"
description: "Calm, compliance-aware institutional-fintech design system for a facts-only mutual fund FAQ assistant."
---

## Overview

FundFacts is a compliance-aware, facts-only mutual fund Q&A interface for HDFC Mutual Fund schemes. The design language prioritizes institutional trust, typographic clarity, and calm restraint over promotional flash.

- **Brand personality:** Calm, precise, verifiable, and non-advisory.
- **Design style:** Editorial minimalism with soft tonal layering, crisp hairline borders, generous whitespace, and zero decorative clutter.
- **Theme polarity:** Light mode only, anchored on a soft off-white to cool slate canvas (`#F8FAF8`) with pure white (`#FFFFFF`) structured response cards.

## Colors

The palette pairs a deep institutional teal/forest primary (`#00433D` / `#0F5C54`) for primary actions and trust anchors with cool slate neutrals. A dedicated institutional blue (`#1D4ED8`) is reserved strictly for clickable source and regulatory links.

- **Primary:** Deep forest teal used for primary send actions, active focus rings, and brand accents.
- **Surfaces:** Soft cool off-white canvas (`#F8FAF8`) with subtle tonal steps (`#F2F4F2`, `#ECEEEC`) and pure white (`#FFFFFF`) for structured response blocks.
- **Link:** Crisp institutional blue (`#1D4ED8`) for underlined source citations and AMFI/SEBI educational links.

```yaml
colors:
  link: "#1D4ED8"
  warning: "#7C4A03"
  warning-container: "#FEF7E6"
  light:
    primary: "#00433D"
    on-primary: "#FFFFFF"
    primary-container: "#0F5C54"
    on-primary-container: "#8FD2C7"
    secondary: "#4B635F"
    on-secondary: "#FFFFFF"
    secondary-container: "#CDE8E2"
    on-secondary-container: "#1D3531"
    tertiary: "#5E2D1A"
    on-tertiary: "#FFFFFF"
    tertiary-container: "#7A432E"
    on-tertiary-container: "#FFB398"
    error: "#BA1A1A"
    on-error: "#FFFFFF"
    error-container: "#FFDAD6"
    on-error-container: "#93000A"
    background: "#F8FAF8"
    on-background: "#191C1B"
    surface: "#F8FAF8"
    surface-dim: "#D8DBD9"
    surface-bright: "#F8FAF8"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#F2F4F2"
    surface-container: "#ECEEEC"
    surface-container-high: "#E6E9E7"
    surface-container-highest: "#E1E3E1"
    on-surface: "#191C1B"
    surface-variant: "#DBE5E2"
    on-surface-variant: "#3F4947"
    outline: "#6F7977"
    outline-variant: "#BEC9C6"
    inverse-surface: "#2E3130"
    inverse-on-surface: "#EFF1EF"
    inverse-primary: "#90D3C8"
```

## Typography

A restrained dual-family pairing separates the brand identity from functional UI copy:

- **Brand wordmark (`Alegreya`):** Warm, authoritative humanist serif reserved exclusively for the "FundFacts" wordmark in the top bar.
- **UI & body (`Lato`):** Clean, legible humanist sans-serif for questions, structured answers, chips, and composer controls.
- **Metadata (`Spline Sans Mono`):** Tabular monospace for source update dates (`2026-03-15`) and character counters.

```yaml
typography:
  brand-wordmark:
    fontFamily: "Alegreya"
    fontSize: 24px
    fontWeight: 700
    lineHeight: 28px
    letterSpacing: -0.3px
  headline-md:
    fontFamily: "Lato"
    fontSize: 20px
    fontWeight: 700
    lineHeight: 28px
    letterSpacing: -0.2px
  title-md:
    fontFamily: "Lato"
    fontSize: 16px
    fontWeight: 700
    lineHeight: 24px
    letterSpacing: 0px
  body-md:
    fontFamily: "Lato"
    fontSize: 15px
    fontWeight: 400
    lineHeight: 24px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Lato"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Lato"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0px
  label-md:
    fontFamily: "Lato"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0.1px
  label-sm:
    fontFamily: "Lato"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.1px
  mono-sm:
    fontFamily: "Spline Sans Mono"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 16px
    letterSpacing: 0px
```

## Layout & Spacing

A single centered conversation column (`max-w-[760px]`) sits within a 1440px desktop viewport, framed by a slim sticky top bar and a sticky bottom composer. No sidebars, dashboards, or multi-column widgets compete with the Q&A stream.

- **Spacing base:** 4px half-step with an 8px primary rhythm.
- **Responsive behavior:** Full-width fluid column on mobile (`px-4`), expanding to a centered `760px` reading column on tablet and desktop (`1440px`).

```yaml
spacing:
  xs: 4px
  sm: 8px
  md: 16px
  lg: 24px
  xl: 32px
  2xl: 48px
```

## Elevation & Depth

Hierarchy relies on tonal contrast (`#F8FAF8` canvas vs. `#FFFFFF` response cards and `#F2F4F2` subtle containers) paired with crisp `1px` hairline borders (`#BEC9C6` / `#DBE5E2`). Drop shadows are avoided across the interface, with only a minimal, barely perceptible hairline border separating the sticky header and sticky composer from scrolling chat content.

## Shapes

Corners are used sparingly to preserve an institutional, document-like precision. Cards and the composer use `8px` (`rounded-md`), interactive buttons and inputs use `6px` (`rounded`), and only the persistent compliance pill and subtle scheme/example chips use `9999px` (`rounded-full`) or `6px` (`rounded`).

```yaml
rounded:
  sm: 4px
  DEFAULT: 6px
  md: 8px
  lg: 12px
  full: 9999px
```

## Motion & Micro-interaction

Motion is crisp, quiet, and functional. Interactive chips, links, and send buttons respond within `120ms` on hover and focus. Nothing loops continuously except the subtle typing indicator dots while awaiting a response, and all transitions respect `prefers-reduced-motion`.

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

- **Tone of voice:** Factual, neutral, and concise. Never speculative, promotional, or advisory.
- **Capitalisation:** Sentence case for all prompts, chips, disclaimers, and headings; exact scheme names preserved in title case with `(Direct, Growth)` qualifiers.
- **Dates & numbers:** ISO `YYYY-MM-DD` for source update timestamps (`2026-03-15`), tabular numerals for percentages, rupee amounts, and character limits.
- **Compliance:** Persistent disclaimer text is always visible: `"Facts-only. No investment advice."`

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Chip** → `@components/chip.html` — `chip-action`, `chip-input`, `chip-with-icon`
- **Input Field** → `@components/input-field.html` — `input-field-text`, `input-field-icon`
- **Typography** → `@components/typography.html` — `typography-display`, `typography-body`, `typography-label`
