# Landing Page Redesign — Living Knowledge Graph

> Status: design locked, pending implementation
> Author: David (with Claude)
> Date: 2026-05-03

## Goal

Replace the current 1172-line marketing landing (`src/app/page.tsx`) with a redesign whose centerpiece is a **scroll-morphing knowledge graph**. The graph persists as a sticky SVG canvas across the first five sections and rearranges its nodes to physically demonstrate each product feature: cosmos → fragmented clusters → connected web → kanban → chat thread. The graph *is* the product tour; it does the work that 14 separate sections currently fail to do.

Targets:
- **Visceral demonstration of the product idea** (your scattered knowledge becomes one connected, actionable graph) instead of describing it in 14 sections of cards.
- **Tighter page**: 7 sections, ~600 lines orchestrator + sub-components.
- **Brand continuity**: keep warm indigo + amber gold palette, deepen the dark base.
- **Accessible by default**: `prefers-reduced-motion` collapses to static snapshots; mobile gets simplified morphs.

Non-goals: no WebGL, no `d3-force`, no new physics solver, no marketing-page CMS.

---

## Visual system

**Palette (Warm Cosmic).** Keep brand tokens, deepen background.
- Background: `oklch(0.07 0.018 268)` flat. No mesh gradients, no dot grid, no animated blobs. The graph owns all background motion.
- Primary (nodes, headlines): `oklch(0.48 0.22 268)` indigo (existing token).
- Activation / pulse / hover ring: `oklch(0.70 0.17 68)` amber (existing token).
- Third graph hue: `oklch(0.72 0.16 195)` luminous teal — used sparingly on a subset of nodes to give the graph chromatic life.
- Foreground text: `oklch(0.94 0.008 68)` warm white. Muted: `oklch(0.62 0.014 270)`.
- Cards: glass with 1px border `oklch(0.68 0.24 268 / 0.18)`, no drop shadows.

**Typography.** Three fonts, opinionated.
- Display: `Instrument Serif` (Google Fonts) — headlines only, 4xl–7xl.
- UI: `Geist` (or keep existing `Inter`-equivalent if Geist not adopted yet).
- Mono accents: `JetBrains Mono` — stat labels, edge counters, "live" tickers around the graph.

**Motion vocabulary.**
- Graph morphs are spring-driven via `useScroll` + `useTransform`.
- Edge pulses are CSS keyframe animations (`stroke-dashoffset`) — not framer.
- Section text overlays use `whileInView` fade-up (existing pattern), short distances (16-24px), short durations (300-450ms).
- All other motion is forbidden in the morph range — the graph is the show.

---

## Section-by-section choreography

A single SVG canvas mounts at section 1, becomes `position: sticky; top: 0; height: 100vh` until section 5 ends, then unmounts. `useScroll` against the morph range gives `scrollYProgress` ∈ [0, 1]. Each node maps its 5 target positions onto progress milestones `[0, 0.2, 0.4, 0.6, 0.8]`.

| # | Section | Graph state | Headline (ES) | Sub (ES) |
|---|---|---|---|---|
| 1 | **Hero — Cosmos** | ~40 nodes drift in deep space; cursor parallax; random amber edge pulses. | Tu conocimiento, una galaxia conectada. | El primer agente que aprende contigo, organiza tus tareas y te acompaña en tus metas — todo en un solo lugar. |
| 2 | **Problem — Fragmentation** | Nodes split into 3 isolated clusters (notes / tasks / chat) with zero edges. Mono label: `0 connections`. | Hoy vive en tres apps distintas. | Notas en uno, tareas en otro, conversaciones en un tercero. Nada se habla. |
| 3 | **Knowledge — Connection** | Edges grow between clusters; mono counter ticks `0 → 78 conexiones`; amber pulses traverse new edges. | Latzu las une. | Cada concepto, libro, tarea y conversación se enlaza en un grafo personal que crece contigo. |
| 4 | **Planning — Action** | Nodes flatten into a 4-column kanban grid. Each node becomes a task card with the same color identity it had as a knowledge node. Column labels overlay: `Backlog · En curso · Bloqueado · Hecho`. | El conocimiento se vuelve acción. | Convierte cualquier idea en un plan ejecutable. Tareas, prioridades, deadlines — sin salir del chat. |
| 5 | **Mentor — Loop closure** | Cards collapse into stacked chat bubbles down a thread; one bubble shows a typing cursor + amber pulse dot. | Un mentor que cierra el ciclo. | No solo responde. Crea las tareas, detecta bloqueos, te empuja cuando hace falta. |
| 5b | **Integrations strip** (~30 lines, no morph) | Static row: WhatsApp, Google Calendar, Google Drive, YouTube, Web/PDF. Mono caption: `5 fuentes conectadas`. | (no headline — strip only) | (no sub) |
| 6 | **Pricing** | Graph released. Standard 3-tier layout, current style refreshed. | Empieza gratis. Crece sin fricción. | (Free / Pro / Edu. Educational mailto footnote.) |
| 7 | **Final CTA** | 5 hero nodes briefly reform the Latzu logomark, then dissolve into the CTA button glow. | Tu mente, organizada por una IA que la entiende. | Empieza gratis, sin tarjeta. |

**Stable node identity.** Each of the 40 nodes carries a fixed `id` and `color` across all five morph states. The violet "Atomic Habits" node in section 1 *is* the violet kanban card in section 4 *is* the violet chat bubble in section 5. The viewer doesn't consciously notice — it just feels coherent.

---

## Architecture

```
src/app/page.tsx                              ← orchestrator, ~120 lines
src/components/landing/
  ├── GraphCanvas.tsx                         ← sticky SVG, owns scrollYProgress
  ├── graph/
  │   ├── nodes.ts                            ← 40 nodes × 5 positions × color/id
  │   ├── morphs.ts                           ← progress-keyframe helpers
  │   ├── Node.tsx                            ← <motion.circle> + label
  │   └── Edge.tsx                            ← <motion.path> with pulse
  ├── sections/
  │   ├── Hero.tsx
  │   ├── Problem.tsx
  │   ├── Knowledge.tsx
  │   ├── Planning.tsx
  │   ├── Mentor.tsx
  │   ├── IntegrationsStrip.tsx
  │   ├── Pricing.tsx
  │   └── FinalCTA.tsx
  ├── Navbar.tsx                              ← floating, scroll progress bar
  └── Footer.tsx
```

**Morph mechanics.** Inside `Node.tsx`:

```tsx
const x = useTransform(scrollYProgress,
  [0, 0.2, 0.4, 0.6, 0.8],
  [pos.hero.x, pos.problem.x, pos.knowledge.x, pos.planning.x, pos.mentor.x],
  { ease: easeInOutCubic }
);
// same for y, scale, opacity
```

`scrollYProgress` is shared via React context from `GraphCanvas` so every node and edge reads the same source of truth. No prop drilling, no per-node `useScroll`.

**Edges are derived from morph state.** In sections 1–2 most edges are `opacity: 0`. In section 3 they fade in (`useTransform` on opacity). In section 4 a different edge set fades in (kanban swimlanes). Edges are not part of the morph — they appear/disappear, they don't move.

**i18n.** All strings stay in `lib/i18n.tsx`. New keys: `t.hero`, `t.problem`, `t.knowledge`, `t.planning`, `t.mentor`, `t.integrations`, `t.pricing`, `t.finalCta`. Old keys for cut sections (replaces, why, painSection, featuresSection, agentSection, librarySection, howSection, testimonialsSection, faqSection, stats, moduleStrip) are deleted in both locales in lockstep.

---

## Cuts and rationale

The current page has a "say it 5 times" problem: Replaces + Why + Pain + Features + How all argue similar points with different cards. The morph collapses all of them into one continuous demonstration.

| Section (current) | Status | Where the value lands |
|---|---|---|
| Stats strip | ❌ | Numbers feel hollow without real ones; re-add when there are real users to count |
| Replaces | ❌ | The Problem morph (section 2) does this work visually |
| Why it works | ❌ | Folded into Knowledge section |
| Pain section | ❌ | Folded into Problem |
| Features grid | ❌ | The morph IS the features tour |
| Agent | ✅ | Becomes section 5 (Mentor) |
| Integrations / WhatsApp mock | ✅ | Reduced to a static strip (Section 5b) — preserves the Colombia/WhatsApp wedge without a full section budget |
| Library / books | ❌ | Mentioned in Knowledge sub-copy ("conceptos, libros, tareas, conversaciones") |
| How it works (3 steps) | ❌ | The morph IS the how |
| Pricing | ✅ | Kept (conversion-load-bearing) |
| Testimonials | ❌ | Re-add when there are real names + universities, not before |
| FAQ | ❌ | Re-add at `/faq` route or footer link if needed |
| Final CTA | ✅ | Kept |
| Footer | ✅ | Kept |

---

## Accessibility

- **`prefers-reduced-motion: reduce`** — `MotionConfig reducedMotion="user"` (already set). When active, the morph collapses to **5 static SVG snapshots stacked normally** (one per section), no sticky positioning, no scroll-driven anything. Spring transitions still allowed at section entry as fade-ins (these are *not* motion in the WCAG sense).
- **Keyboard** — every CTA is a real `<Button asChild><Link>`. Sections have `id` anchors. Skip-link at top.
- **Screen readers** — graph SVG has `role="img" aria-label="Visual de un grafo de conocimiento que se reorganiza al hacer scroll"`. Each section's text content stands on its own without the visual.
- **Focus** — visible focus rings (existing tokens). Tab order matches visual order.
- **Contrast** — foreground `oklch(0.94 0.008 68)` on background `oklch(0.07 0.018 268)` exceeds 4.5:1.

## Mobile

- ≤768px: graph drops to ~25 nodes (the dense ones). Morph reduces to **scale + opacity only** — no positional rearrangement. iOS Safari can't sustain 60fps on transform-heavy SVG.
- ≤640px: graph hides entirely; sections show the *target visual* of each morph state as a static SVG illustration above the section text. Same content, no motion.
- Section heights are `min-h-screen` on desktop (so the morph has room) but `auto` on mobile (so the page isn't a 7-screen scroll trap).

---

## Risks

1. **Morph timing feels janky on slow scroll**, especially trackpad. Mitigation: spring easing on every transform, `damping: 30, stiffness: 100`. Test on a Magic Trackpad and a wheel mouse before shipping.
2. **40 hand-authored × 5 positions = 200 coordinates** are tedious to author. Mitigation: write a small Storybook-style debug page (`/dev/graph?section=4`) where each morph state is a static URL — author one section at a time.
3. **Section 4 (kanban) and section 5 (chat) need overlay UI** (column headers, message metadata) that must stay aligned with the morphed nodes. Mitigation: overlay UI is positioned in the *same SVG coordinate system* as the nodes — not in HTML on top.
4. **Bundle size.** No new deps; we already have framer-motion. Net delta should be slightly *smaller* than the current page once cut content is removed.
5. **Reduced-motion fallback is its own design problem.** Easy to forget. Mitigation: build the reduced-motion version *first* (just 5 stacked sections with static SVGs) — it's also the mobile fallback, so you get two for one.

---

## Implementation order

1. **Static skeleton, no morph** — 7 sections stacked with placeholder text and a static SVG illustration per section. Confirms layout, copy, navbar, footer. (~1 day)
2. **Graph data model** — `nodes.ts` with all 40 nodes × 5 positions. Build the dev/debug page. (~1 day)
3. **GraphCanvas with morph** — sticky positioning, `useScroll`, `Node.tsx` + `Edge.tsx`, transform plumbing, easing. (~2 days)
4. **Section overlays** — kanban column headers, chat thread chrome, edge counter mono ticker. (~1 day)
5. **Reduced-motion + mobile fallbacks** — already half-built from step 1. (~0.5 day)
6. **i18n migration** — write new ES + EN keys, delete cut keys, run typecheck. (~0.5 day)
7. **Polish + perf pass** — Lighthouse, scroll on real trackpad, reduce node count if needed. (~1 day)

**Estimated total: ~7 working days for v1.** Pricing and Final CTA reuse current code (refreshed), so most of the budget is the morph.
