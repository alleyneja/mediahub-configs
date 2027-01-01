# Wardrowbe: gap analysis on the Analytics page (mediahub-issues #124)

Approved by Jay 2027-01-01. Size: one feature in our fork of Anyesh/wardrowbe.

**Why:** be better coordinated in 2027; the gaps are the start of a shopping list.
**Goal:** a "Wardrobe gaps" card beside Insights: working top+bottom pair count, ranked single purchases, empty
categories (shoes, outer), pieces that pair with nothing (with photos). Computed on page load.
**Non-goals:** AI-written advice (later), shopping pipeline (shelved), translations beyond English.
**Anti-goal:** anything personal (photos, wardrobe data, LAN names) in the public fork.

**Approaches**
- Fork and build into the app (picked): live, in Insights; loses the WUD button until merged upstream.
- Standalone report (prototype): no fork, but stale and outside the app.

**Decided:** same counting rules as `stacks/wardrowbe-r9/gaps/gap_analysis.py`; base on upstream 1.17.0; back up the
database first; warn before the switch; offer upstream afterwards (issue first, Jay submits).
**Builder's call:** endpoint shape, card layout, image build and tagging on r9.
**Later:** if merged upstream, return to official images.
