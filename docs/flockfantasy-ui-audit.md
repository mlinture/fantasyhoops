# Flock Fantasy — UI & Structure Audit

Reference teardown of https://flockfantasy.com (a fantasy *football* toolkit), explored while signed in on 2026-11-22. Read-only pass: no forms submitted, no trades, lineup moves, drafts, purchases or settings changes.

Purpose: a source of patterns for FantasyHoops, not a spec to copy.

---

## 1. Global shell

| Region | What it is |
|---|---|
| **Left icon rail** (~70px) | Vertical nav, an icon with a tiny label under it. Order: My Teams, Matchups, Rankings, Calculate, Start/Sit, Waivers, Advice, Research, Subscribe, Posts, Draft, Account. The active item turns orange. |
| **Page header** | Logo, then **page title + one-line subtitle** (e.g. "Waiver Wire — Best-of-season pickups for your redraft team"). Every page uses this title/subtitle pair. |
| **Global search** | Wide pill input in the header. Focusing it opens a **command-palette modal** (centered, blurred backdrop) with live player results (avatar, name, position/team chip, overall rank, chevron). |
| **Header CTAs (right)** | "Get the Flock App" outline pill and an orange mascot "Join the Flock" upsell pill. |
| **Research flyout** | The Research rail item opens a **popover menu** to the right of the rail: Trade Finder, Compare, Predict, Prospects, Best Ball, Schedule, Usage. Each item has an icon. |

**Visual language**
- Near-black background (#0a0a0a-ish), slightly lighter card surfaces, thin dark borders, rounded 8–12px corners.
- One accent color: **orange** (active nav, primary buttons, selected chips, highlights).
- **Position color coding is used everywhere**: QB green, RB blue, WR pink/red, TE purple, K/DEF other. Positions show as small colored chips like `RB 1` or `WR 26`, with a gray team-abbreviation chip next to them.
- **Heat-map cells**: stat cells are tinted green, amber or red by percentile (tables, logs, schedule grids).
- Small, dense type. Data-heavy, desktop-first.
- **Skeleton loaders** (gray bars and blocks) while data loads, including inside modals and tab panels.

**Monetization patterns (show up everywhere)**
- A **"Season Pass" lanyard promo** drops in from the top on *every* page load, with a close ✕ and then a fade-out.
- Paid features (e.g. Prospects) open a **"Join the Flock" upsell modal**: mascot illustration, check-list of benefits, "Subscribe Now" CTA.
- Locked content cards show a **padlock overlay** on the thumbnail.

---

## 2. Pages

### My Teams — `/portfolio` (home)
- **Toolbar row**: Home breadcrumb, then a **value-source chip** ("Expert Average"). Right side has icon buttons: grid/roster view toggle, ⚙ league import, ↻ refresh, Options (filter).
- **Left column, "Leagues" panel**: count badge, "+" (add) and collapse "‹". A summary line ("1 championship across 2 seasons") above **league cards**. Each card shows the platform icon, league name, season badge, team name, record and finish ("1-9 · 12th of 12"), a ✓ selected check, and a **stacked position-strength bar**.
- **Main area, underline tabs**: `<League name>` | Lineup | Trading History.
  - **League tab**: a power-ranking list of every team. Each row has rank, avatar, team name, total value number, Record, Pts For/Agst and Streak, plus a **full-width stacked horizontal bar** split by position (QB/RB/WR/TE colors, with the positional rank printed in each segment). A legend sits above it, and list/compact view toggles sit top-right.
  - **Lineup tab**: "Current Lineup" is a horizontal row of **portrait player cards**, each with a slot label above (QB, RB, WR, TE, W/R/T, Bench, Reserve) and a position-rank chip and name below. Under it, "Expert Average Lineup" shows the recommended version (skeletons while loading).
  - **Trading History**: "Recent Trades" list of two-sided trade cards (players on each side) with a "Load more" button and a "Calculator" shortcut.
- **Grid toggle**: switches to a **roster card** with four position columns (`QB Rank 11`, `RB Rank 9`...). Each player row shows ADP and position rank, colored by tier. A "›" arrow pages between leagues.
- **Modals from the toolbar**
  - *Select Creator*: a radio list of expert rankers (avatar, name, "Updated 2 hours ago"). It drives every value on the site.
  - *League import* (⚙): **platform tabs** (Sleeper, ESPN, Yahoo, MFL, FFPC, CBS). Each tab rethemes the modal in that platform's brand color. Sleeper takes a "Username or League ID" input + Submit. ESPN shows "Reconnect ESPN" and a found-leagues checklist with a "Linked" status, plus "Link N Leagues" and an "enter a League ID manually" fallback.
  - *Filter Options*: creator avatar picker, Format segmented control (All Formats / Redraft), League View (Single / Multi), toggle "Display Positional Graphs", buttons Default / **Apply Filters**.

### Matchups — `/matchups`
- Left: "Matchups" list with your matchup card (both teams, scores, FINAL badge, win-prob mini bar).
- Header: a **Matchup | League** segmented toggle and a week stepper (‹ Week 11 ⌄ ›).
- **Matchup view**: a scoreboard hero (big scores, projected, "Your team / Opponent", win % pills) and an opponent dropdown. Below it:
  - **Win-probability line chart** over the game window (Thu→Sun), two series.
  - **Scoring Events feed**: timestamped play rows, e.g. "George Kittle 1 reception · 9 yds +1.90", with "View all 205".
  - **Head-to-head starters table**: your player | pts | slot | pts | their player. Each player shows a game line ("PHI vs PIT · Final") and pre-game projection, with 🔥/🧊 hot/cold emoji tags. "Show bench" expander.
- **League view**: a grid of compact matchup cards (5 across) with both teams, scores, projections and a win-prob bar. Yours is outlined in orange with a "YOUR MATCHUP" tag.

### Rankings — `/rankings?format=year`
- Toolbar: download icon, **format chips** (Week 11, 2026, 2026 SF, Dyn SF, Dyn 1QB), a search field, and **position filter pills** (All, QB, RB, WR, TE, K, D). Grid/list toggle and a filter toggle on the right.
- **Tiered table**: tier header rows (S, A, B... with colored badge) group players. Columns: rank, avatar, name, position chip, FPTS, Team, Played, SNAP%, POS Finish, OVR Finish. Sortable headers (⇅), heat-tinted cells, and small rank-movement badges (+3 / -3) on avatars.
- **Right drawer** with two tabs:
  - *Filters*: Source (creator avatar grid), League (radio list), "Use Default" link, collapsible sections.
  - *Display Data*: a long list of **toggle switches** grouped by section (General: Age, Bye week, Fantasy Points, Snap %...; Passing; ...). These control which columns appear.
- **Player detail modal** (opens when you click a row): full-screen overlay.
  - **Browser-like player tabs** across the top (multiple players open at once, each with ✕, plus a "+" to add one).
  - Left profile column: name, photo, Rank/7D/Age/RB/PPG stat strip, **Rostered %** chips per platform (ESPN/Yahoo/Sleeper), Trade/Start-Sit quick actions, and a next-game card (DET vs TB, O/U, spread, implied total).
  - Right side: **scroll-spy section tabs** (General, Logs, Performance, Career, Range of Outcomes, Ranking History). Sections are stacked panels, each with season chips (2026/2025/...) and ✕ / + controls:
    - Player Logs: heat-mapped game-log table.
    - Player Performance: **vertical bar chart** of weekly points, colored by result.
    - Range of Outcomes: a comparison table of similar historical players.
    - Ranking History: line chart of rank over time.

### Trade Calculator — `/trade-calculator`
- Three-column layout: **My Team roster** | **trade builder** | **Their Team roster**. Each side panel has a team picker, search and "Clear All". The player list has radio-style add buttons.
- Center: league chips (Redraft, Full PPR, 12 Teams, lineup string), then a "My Team ⇄ Their Team" header with team avatars and records, then a **fairness bar** ("Fair trade" / "You lose"), then **"X receives" player cards** (large, with position/team/overall chips and ✕ remove).
- Picking a player **auto-selects the team that owns them**.
- Lower tabs: **Roster Impact** (Value / Current / After Trade table with position-rank rows) and **Similar Trades** (feed of real trades with format chips and a value bar). A "Trade Finder ›" link.
- When unbalanced, the other side's list shows a **"BALANCE" suggestions** group (orange outline, sparkle icon).

### Start/Sit — `/start-sit` and Compare — `/comparison`
These share one component.
- Left drawer, "Display Data", with tabs **Search | Timeframe | Display**:
  - Search: a player list with ⊕ add buttons and → open. After the first pick, the list narrows to the same position.
  - Timeframe: radio (Full Career / 2026 Full Season) and **week number chips** 1–10.
  - Display: stat toggles (empty until a player is added).
- Toolbar: Average | Total segmented control, Snapshot (camera) button, Clear All.
- Canvas: an **empty-state ghost card** ("+ Add a player to start"). Added players become **tall comparison cards** with a team-colored hero, photo, matchup, position rank, timeframe, and a stat table (Value / Rank). Start/Sit labels the winner with a green **"Start"** tag and green glow.

### Waivers — `/waiver-wire`
- Filter row of **dropdowns**: Creator, League/Team (platform-branded red ESPN pill), Team, plus Refresh. Meta chips: "12 teams", "1QB · PPR", "Pickups ordered by importance", "Loaded 9:46 PM".
- Two panels:
  - **Your Team**: Actual lineup / Suggested lineup toggle. Grouped STARTERS / BENCH sections with colored square badges (ST, BN), and rows with position chip, ⌄ expander and ROS rank.
  - **Waivers**: Waiver Wire / Recommended Moves toggle.
    - Recommended: a numbered **PICKUPS** list with a "Drop option: <player>" subline.
    - Waiver Wire: position pills plus search, grouped by position (QUARTERBACKS, RUNNING BACKS... with colored section headers).
- Footnote explaining data freshness.

### Advice — `/my-reviews`
- Filter chips: Review Type (Team, Trade, StartSit, BestBallPortfolio, SuperMessage) and Status (Pending, In Progress, Complete, Rejected), plus search.
- Empty state: "No Advice Yet" with a 2-column grid of **illustrated product tiles** (Team Review, Trade Question, Super Message, Start-Sit Question, Best Ball Portfolio Review). Each tile has its own gradient color.
- Each tile opens a **full-page purchase wizard** (`/purchase/trade-question`): header with icon/title, the builder UI in the middle (e.g. I Give / I Receive), side panels that prompt "Configure your league settings", and a sticky footer showing "From $5.00" with Back / Continue.

### Research pages
- **Trade Finder** (`/trade-finder`): a format chip bar (Redraft/Dynasty, 1QB/SF, Non/Half/Full PPR, team counts 8/10/12/14). Left: "Most Traded Players" ranked list with search. Top: a "⊕ Player FOR ⊕ Player" query builder. Main: feed of **Recent Trades** cards (format chips, timestamp, green value-balance bar, two sides with the winning side highlighted).
- **Predict / Range of Outcomes** (`/outcomes`): search, then a **horizontal carousel of player portrait cards** with position chips. Empty state shows the mascot and "↑ Choose a Player ↑". After you pick one: a selected-player chip with Remove, an Average/Total toggle, an Age dropdown, and a **grouped-column comparison table** (PPR Points, Rush Attempts, Receptions...). Each group shows "23 yo → 24 yo" with heat cells, comparing historical similar players.
- **Schedule** (`/strength-of-schedule`): tabs Upcoming schedule / Points Allowed. A dense **segmented-control filter bar**: Points (Total / Schedule adjusted), Scoring (PPR/Half/Standard), Pass TD (4/6 pt), Sample (Season / Last 5 / Last 3), Position (QB...DEF), Window (Next 3 / Next 5 / Rest of season / Playoffs / Custom). The grid is team rows × week columns, with opponent logo, rank and points in heat-colored cells, a BYE marker, and a "vs Avg" column on the right. Legend: Top 8 / 9–16 / 17–24 / Bottom 8.
- **Usage** (`/usage`): RB/WR/TE tabs, search, team dropdown, timeframe chips (2026 / Last 4 / Last 2 weeks), Top 125 / All. A sortable table with a highlighted **Usage score column (0–10)** and percentage columns (Carry %, RZ Carry %, Route %, Tgt Share...) tinted by tercile (legend: Top third / Middle / Bottom).
- **Prospects**: paywalled, opens the upsell modal.
- **Best Ball**: clicking it showed nothing visible in this session (probably gated).

### Subscribe — `/subscribe`
- Three **pricing cards**: Season Pass ($34.30/yr, "★ Most Popular", yellow theme with mascot art), Motherflocker annual ("Best Value", $8.11/mo billed annually, orange outline), and Motherflocker monthly ($24/mo).
- Each card has ✓ / ✗ feature lists (struck-through for excluded features), a 7-Day Trial pill and a Get started CTA. Footnotes are marked with † / *.

### Posts — `/posts` (titled "Draft Guides")
- Filter chips: Post Type (Article, Video, Database, Draft Guide, Tools), a Creator dropdown, and search.
- A **5-column card grid**: thumbnail (padlock if locked), "Featured" + type tags, title, creator avatar/name, date, view count and an excerpt. Featured cards get an orange border.
- Clicking a card opens a **modal article reader** with a deep link (`/posts?post=1207`): header image, author, views, rich text and embeds.

### Draft — `/draft` ("Mock Drafts")
- Left: a large **Public Drafts hero banner** ("Dynasty Startup") with draft configs listed (12 Teams, 2 Flex, Dynasty, PPR; variants 1 QB / Superflex / rookie picks with "N Left" seats).
- Right column: **Private Draft** and **Draft Simulation** banner buttons, and a **Draft History** card ("See All", with an empty state).

### Account — `/account`
- Profile card: avatar with edit, username, "Free" plan badge, email, and an **icon button row** (Payments, Orders, Password, Settings, Log Out).
- Season Pass promo card (gold, strikethrough price, -30% badge).
- Discord card: connection status and a "Join Our Discord" button.
- **Your Vouchers**: three voucher tiles (Trade Question, Start-Sit Question, Team Review).
- **Link Your League**: a grid of platform buttons (Sleeper, ESPN, Yahoo, MFL, FFPC, CBS) plus an ID input and Submit. Same platform-tab idea as the home import modal.
- **Promo Code**: input + Apply.
- Footer: support email and a red "Delete Account" text link.

---

## 3. Reusable component inventory

| Component | Where it appears | Notes for FantasyHoops |
|---|---|---|
| Icon rail nav + flyout submenu | Global | Keeps 12+ sections reachable without a top bar. |
| Title + subtitle page header | Every page | Cheap, consistent orientation. |
| Command-palette search modal | Global | Player search from anywhere. |
| Position chip (`RB 1`) + team chip | Everywhere | Basketball version: PG/SG/SF/PF/C colors. |
| Stacked positional strength bar | League cards, team rows | Good for showing roster balance by category (PTS/REB/AST...). |
| Tiered ranking table | Rankings | Tier header rows + sortable heat cells. |
| Heat-mapped stat cells | Rankings, logs, SoS, Usage, Outcomes | Green/amber/red by percentile, with a legend. |
| Segmented controls / chip filters | Everywhere | Format, scoring and timeframe switches. |
| Right drawer with Filters / Display Data tabs | Rankings, Start/Sit, Compare | Column-visibility toggles grouped by section. |
| Full-screen player modal with multi-player tabs + scroll-spy sections | Rankings (any player click) | Their richest component. |
| Two-sided trade builder + fairness bar + Roster Impact table | Trade Calculator, Advice wizard | |
| Trade feed card | Trade Finder, Trading History, Similar Trades | Format chips, value bar, highlighted winner. |
| Side-by-side comparison cards + "Start" winner tag | Start/Sit, Compare | |
| Matchup scoreboard + win-prob line chart + scoring event feed | Matchups | Maps directly to H2H categories/points. |
| Platform-tab import modal (theme changes per platform) | Home ⚙, Account | Relevant to our ESPN/Yahoo sync. |
| Value-source ("creator") picker | Home, Rankings, Waivers | One global switch that re-bases every value. |
| Skeleton loaders | All async panels | |
| Empty states with mascot/illustration + CTA | Outcomes, Advice, Draft history | |
| Upsell modal / lanyard promo / padlock overlay | Global | Aggressive. The promo re-fires on every navigation. |

## 4. Observations / takeaways
- **Strengths**: a consistent color grammar (position colors, heat cells, one orange accent). Heavy component reuse (Start/Sit = Compare; the trade card is used three times). Deep links for posts and filter state in URLs (`?format=year`). Rich player drill-down without leaving the page.
- **Weaknesses**: the promo overlay on every page load is intrusive. The UI is very dense and small-type, and desktop-first. Several Research items are gated with no inline preview. Clicking a calculator player silently switches the opposing team. Some features (Best Ball) gave no feedback when clicked.
