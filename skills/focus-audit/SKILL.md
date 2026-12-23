---
name: focus-audit
description: Audit web or desktop UI keyboard accessibility without a pointing device, verifying tab order, bidirectional overlay traversal, and focus restoration after closing dialogs, and reporting offending selectors with exact reproduction steps. Use when reviewing websites, storefronts, portfolios, modals, drawers, or interactive web apps for keyboard access.
---

# Focus Audit

Inspect an interface strictly by keyboard to catch focus traps, broken tab order, invisible focus rings, and lost focus when dismissing overlays.

## When to Use

- Reviewing a website, storefront, portfolio, or web app before release
- Auditing dialogs, modals, drawers, dropdown menus, or popovers for keyboard usability
- Producing an actionable bug report with exact CSS selectors and reproduction steps

## Steps

1. **Inspect and establish a baseline:** Identify the target URL or local dev server and inspect the source. Work on a copy or read-only audit mode; do not mutate the original source unless fixes are explicitly requested.

2. **Walk the top-level tab order:** Traverse the page from top to bottom using only `Tab` and `Shift+Tab` (no mouse or trackpad). Record any unreachable interactive controls, skipped headings/landmarks, or missing visible focus indicators.

3. **Test every overlay bidirectionally:** For each dialog, modal, drawer, or menu:

   - Open it via keyboard (`Enter` or `Space`).
   - Confirm focus moves inside the overlay and wraps cleanly in both forward (`Tab`) and reverse (`Shift+Tab`) order without escaping to background elements.
   - Dismiss it via `Escape` and via its keyboard-activated close button.
   - Confirm focus returns to the exact invoking trigger element.

4. **Record reproducible findings:** For every failure, capture the offending CSS selector, the exact key sequence or Playwright/browser command to reproduce it, and supporting evidence (DOM snapshot or activeElement trace).

5. **Mark unavailable checks:** If a required viewport, auth state, or live interface cannot be loaded, request the missing input and explicitly mark affected checks `UNAVAILABLE`.

## Acceptance Check

- **Primary assertion:** Focus returns cleanly to the invoking trigger after closing every dialog or overlay in both forward and reverse tab order, with zero keyboard traps.
- Report includes offending selectors, exact reproduction steps or commands, evidence, and any `UNAVAILABLE` checks.

## Gotchas

- Automated axe/Lighthouse scans miss focus restoration and keyboard traps; always verify live `document.activeElement` transitions.
- Check `tabindex` values greater than `0` and `outline: none` without `:focus-visible` replacements, as they are the most common silent regressions.
