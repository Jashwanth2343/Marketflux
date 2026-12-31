---
name: MarketFlux
description: Warm-dark quant research terminal with champagne-gold accent and cream paper typography
colors:
  ink-bg: "#0C0B09"
  ink-card: "#12110E"
  cream-fg: "#F0EAD9"
  cream-muted: "#A8A091"
  champagne-gold: "#E3B85F"
  champagne-gold-deep: "#C99A35"
  pewter-secondary: "#9399A8"
  gain-green: "#22C55E"
  loss-red: "#EF4444"
  border-subtle: "#29251D"
  cream-paper-bg: "#EDE8DC"
  cream-paper-fg: "#181612"
typography:
  display:
    fontFamily: '"DM Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif'
    fontSize: "clamp(1.75rem, 4vw, 2.5rem)"
    fontWeight: 600
    lineHeight: 1.15
    letterSpacing: "-0.02em"
  body:
    fontFamily: '"DM Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif'
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "normal"
  label:
    fontFamily: '"DM Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif'
    fontSize: "0.72rem"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0.06em"
  data:
    fontFamily: '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace'
    fontSize: "0.85rem"
    fontWeight: 500
    lineHeight: 1.4
    letterSpacing: "normal"
rounded:
  sm: "calc(0.75rem - 4px)"
  md: "calc(0.75rem - 2px)"
  lg: "0.75rem"
spacing:
  sm: "8px"
  md: "16px"
  lg: "24px"
components:
  button-primary:
    backgroundColor: "{colors.champagne-gold}"
    textColor: "{colors.ink-bg}"
    rounded: "{rounded.lg}"
    padding: "10px 20px"
  button-primary-hover:
    backgroundColor: "{colors.champagne-gold-deep}"
    textColor: "{colors.cream-paper-bg}"
    rounded: "{rounded.lg}"
    padding: "10px 20px"
  card-surface:
    backgroundColor: "{colors.ink-card}"
    textColor: "{colors.cream-fg}"
    rounded: "{rounded.lg}"
    padding: "16px 20px"
---

## Overview

**Creative North Star:** *The Research Desk* — a warm, ink-dark terminal where cream typography and monospace data read like a serious quant workspace, not a consumer trading toy.

MarketFlux uses a warm-dark default theme (`.dark` on root) with HSL CSS variables in `MarketFlux/frontend/src/index.css`, Tailwind semantic tokens in `tailwind.config.js`, Radix/shadcn-style components, and Recharts for market visualization. Motion is subtle (accordion, page transitions via Framer Motion). Elevation is tonal — layered cards on near-black backgrounds rather than heavy drop shadows.

## Colors

| Role | Dark mode | Light mode | Usage |
|------|-----------|------------|-------|
| Background | Warm near-black ink (`hsl(40 14% 4%)`) | Warm cream paper (`hsl(42 43% 91%)`) | App canvas |
| Foreground | Cream (`hsl(44 43% 90%)`) | Ink (`hsl(38 17% 9%)`) | Body text |
| Primary / accent | Champagne gold (`hsl(40 70% 63%)`) | Deep gold (`hsl(41 58% 50%)`) | CTAs, focus rings, brand highlights |
| Secondary / muted | Pewter neutrals | Pewter on cream | Labels, secondary chrome |
| Destructive | Red (`hsl(0 84% 60%)`) | Red (`hsl(0 72% 51%)`) | Errors, reject actions |
| Chart gain | Green (`--chart-1`) | Green | Price up / positive metrics only |
| Chart loss | Red (`--chart-3`) | Red | Price down / negative metrics only |

Green and red are **price-semantic only**. Do not use them for generic success/error branding outside financial context.

## Typography

- **UI chrome:** DM Sans (400–700). Headings use weight 600 with `-0.02em` tracking.
- **Display / section titles:** DM Sans semibold; optional DM Serif Display for editorial moments only.
- **Data & tickers:** JetBrains Mono via `font-mono` / `font-data` — tables, prices, codes, timestamps.
- **Labels:** Uppercase micro-labels at ~0.72rem, wide letter-spacing (0.04–0.08em), muted foreground.

Hierarchy: dense dashboards favor small label + medium value pairs over oversized hero type.

## Elevation

Flat-to-layered. Cards sit one step above background (`--card` vs `--background`); borders use `--border` at low contrast. No glassmorphism or neon glows. Scrollbars: 6px width, ink track, gold-tinted thumb on hover.

## Components

- **Buttons:** Primary uses champagne gold fill with dark text; ghost/secondary use muted surfaces. Radius `0.75rem` (`--radius`).
- **Cards:** `bg-card` with `border-border`, generous internal padding for data tables and copilot panels.
- **Tables:** Muted uppercase headers; foreground values at 0.85rem; dark-mode overrides ensure legibility on ink backgrounds.
- **Tabs / dialogs:** Radix primitives with ring color matching `--ring` (gold).
- **Charts:** Recharts with `--chart-1` through `--chart-5` palette; keep grid lines subtle (`--grid-line`).

## Do's and Don'ts

**Do**
- Use semantic Tailwind tokens (`bg-background`, `text-muted-foreground`, `border-border`).
- Keep one gold accent; let data density and typography carry hierarchy.
- Show agent reasoning, verdicts, and approval states prominently in copilot surfaces.
- Use monospace for numeric and ticker data.

**Don't**
- Add purple/violet gradients, cyan accents, or gradient text on headings.
- Use green/red for non-financial UI states when neutral or gold would suffice.
- Introduce Inter/Roboto as primary UI fonts.
- Add decorative glow, glass cards, or side-tab accent borders.
- Hide trade proposals behind opaque AI summaries without evidence links.
