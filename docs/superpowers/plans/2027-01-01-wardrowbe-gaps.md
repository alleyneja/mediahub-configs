# Wardrobe Gaps Card Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A live "Wardrobe gaps" card on Wardrowbe's Analytics page, running on r9 from our fork.

**Architecture:** A pure counting function in the backend, served at `GET /api/v1/analytics/gaps`, drawn by one new React component under the Insights card. Images are built on r9 and replace the official ones.

**Tech Stack:** FastAPI, SQLAlchemy, pytest; Next.js, next-intl, vitest; Docker on r9.

**Spec:** `docs/superpowers/specs/2027-01-01-wardrowbe-gaps-design.md`

## Global Constraints
- Base: upstream tag `wardrowbe-v1.17.0`; branch `feat/wardrobe-gaps` on fork `alleyneja/wardrowbe`, cloned to `~/wardrowbe-fork`.
- The fork is public: no photos, wardrobe data, LAN names or IPs. Test data is invented.
- Rules come from `stacks/wardrowbe-r9/gaps/gap_analysis.py`. No AI call.
- All 10 locales get the new strings (upstream's `npm run i18n:check` requires parity).
- Tests run on r9 in throwaway containers named `wg-*`; never against `wardrowbe-postgres`.
- Commits follow upstream's conventional style.

## Review Focus
1. Item tagged `all-season`: pairs with any season (the prototype wrongly rejected it).
2. A colour+type already owned is never suggested as a purchase.
3. Empty closet, or only tops: no crash; the card says what is missing.
4. Archived, processing and other users' items are not counted.
5. Missing colour, formality or thumbnail: item still listed, no broken image.

---

### Task 1: Fork and counting rules
**Files:** Create `backend/app/services/gap_service.py`, `backend/tests/test_gap_service.py`.

**Interfaces:**
- Produces: `analyse_gaps(items: Sequence[Any]) -> GapResult`; items expose `id, type, primary_color, pattern, formality, season`.
- `GapResult(counts: dict[str,int], pair_count: int, best: list[Purchase], missing: list[str], orphans: list[Any])`; `Purchase(type: str, color: str, adds: int, rescues: int)`.

- [ ] Fork and branch: `gh repo fork Anyesh/wardrowbe --clone=false`, clone to `~/wardrowbe-fork`, `git switch -c feat/wardrobe-gaps wardrowbe-v1.17.0`.
- [ ] Write tests with a `_item(id, type, color="black", pattern="solid", formality="casual", season=())` helper:
  - `test_counts_by_role`: shirt, hoodie, jeans, sneakers, jacket, cardigan -> `{"top":2,"bottom":1,"shoes":1,"outer":1}`
  - `test_neutral_pairs`: black shirt + blue jeans -> `pair_count == 1`; red shirt + green pants -> 0
  - `test_two_patterns_do_not_pair`, `test_formality_two_steps_apart_does_not_pair` -> 0
  - `test_all_season_pairs_with_summer` -> 1; `test_winter_and_summer_do_not_pair` -> 0
  - `test_best_rescues_first_one_per_type`: len <= 3, unique types, ordered by (rescues, adds) descending
  - `test_owned_colour_type_not_suggested`
  - `test_empty_closet`: pair_count 0, best [], missing ["shoes","outer"]
  - `test_missing_attributes`: colour/formality None does not raise
- [ ] Run, expect import failure:
```bash
# on r9, in ~/wardrowbe-build (rsync of the fork)
docker network create wg-test
docker run -d --name wg-pg --network wg-test -e POSTGRES_USER=test -e POSTGRES_PASSWORD=test -e POSTGRES_DB=wardrobe_test postgres:15
docker run -d --name wg-redis --network wg-test redis:7
docker build -t wardrowbe-backend:test backend
docker run --rm --network wg-test -v "$PWD/backend:/app" -w /app \
  -e TEST_DATABASE_URL=postgresql+asyncpg://test:test@wg-pg:5432/wardrobe_test -e REDIS_URL=redis://wg-redis:6379/0 \
  -e SECRET_KEY=test-secret -e STORAGE_PATH=/tmp/wardrobe wardrowbe-backend:test pytest tests/test_gap_service.py -v
```
- [ ] Implement. Slots from `ITEM_ROLE`: base_top -> top; mid_layer in `WORN_ALONE_TYPES` -> top; bottom; footwear -> shoes; outer_layer -> outer; others ignored. Constants and ranking as in the prototype, plus `very-formal`, the `all-season` rule and the owned-candidate skip.
- [ ] Run again, expect all pass. Commit `feat(analytics): count wardrobe gaps`.

### Task 2: Endpoint
**Files:** Modify `backend/app/api/analytics.py`; create `backend/tests/test_analytics_gaps.py`.

**Interfaces:**
- Consumes: `analyse_gaps`.
- Produces: `GET /api/v1/analytics/gaps` -> `{counts, pair_count, best:[{type,color,adds,rescues}], missing:[str], orphans:[{id,name,type,primary_color,thumbnail_url}]}`.

- [ ] Write `test_gaps_counts_only_own_ready_items` (own shirt + jeans ready, one archived, one processing, one other user's -> `pair_count == 1`, counts top 1 bottom 1), `test_gaps_requires_auth` (401) and `test_orphan_without_thumbnail` (`thumbnail_url is None`). Follow fixtures in `tests/test_analytics_spending.py`.
- [ ] Run, expect 404.
- [ ] Implement with `sign_optional` for thumbnails; filter `user_id`, `status == ready`, `is_archived is False`.
- [ ] Run the whole backend suite (`pytest -q`), expect pass. Commit `feat(analytics): serve wardrobe gaps`.

### Task 3: Card
**Files:** Create `frontend/components/wardrobe-gaps.tsx`, `frontend/tests/wardrobe-gaps.test.tsx`; modify `frontend/lib/hooks/use-analytics.ts`, `frontend/lib/hooks/query-keys.ts`, `frontend/app/dashboard/analytics/page.tsx`, `frontend/messages/*/analytics.json`.

**Interfaces:**
- Consumes: Task 2's JSON.
- Produces: `useWardrobeGaps()` (refetches on every mount); `<WardrobeGaps />` rendered directly after the Insights card.

- [ ] Strings under `gaps.*`: title "Wardrobe gaps"; pairs "{count} top and bottom pairs work"; buyNext "Buy next"; adds "+{count} pairs"; missing "Nothing yet in"; orphans "Pairs with nothing"; empty "Add a top and a bottom to see your gaps". Plural forms where counted; translate for the other 9 locales.
- [ ] Tests: `renders pair count and purchases`, `lists missing categories`, `orphan without thumbnail shows placeholder`, `empty closet shows empty text`, `error renders nothing` (rest of the page unaffected).
- [ ] In a `node` container matching `frontend/.nvmrc`: `npm ci && npm test -- --run wardrobe-gaps` fails.
- [ ] Implement with `useColorLabel`, `useTypeLabel`; orphans link to `/dashboard/wardrobe?item=<id>`.
- [ ] `npm test -- --run && npm run lint && npx tsc --noEmit && npm run i18n:check` all pass. Commit `feat(analytics): show wardrobe gaps`; push the branch.

### Task 4: Deploy on r9
**Files:** Modify `stacks/wardrowbe-r9/docker-compose.yml`.

- [ ] Compare upstream compose and `.env.example` between v1.16.0 and v1.17.0; carry over anything required.
- [ ] Build `wardrowbe-backend:gaps-1.17.0` and `wardrowbe-frontend:gaps-1.17.0` on r9.
- [ ] Compose: use those tags with `pull_policy: never`; replace WUD labels on the four app containers with `wud.watch=false`; header note on how to merge a new release.
- [ ] Tell Jay and wait for a pause in uploading.
- [ ] Back up: `docker exec wardrowbe-postgres pg_dump -U wardrobe -Fc wardrobe > ~/wardrowbe-backups/pre-1.17.0.dump`; check `pg_restore -l` lists `clothing_items`.
- [ ] Commit, push, pull on r9, `docker compose up -d`.
- [ ] Verify: six containers up; item count unchanged; `/api/v1/analytics/gaps` is 401 without sign-in; card checked on the real page (ask Jay); logs clean.
- [ ] Rollback if not: previous compose, `pg_restore --clean`.
- [ ] Remove `wg-*` containers and network; note on #124.

Upstream proposal (issue first, Jay submits) comes after Jay has used the card.
