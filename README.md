# blink: S&P 500 value screener

Ranks S&P 500 stocks within each of the 11 GICS sectors on value metrics and analyst targets, picks the top 5 per sector, and publishes the results as an installable web app (PWA). It also includes a self-contained HTML snapshot, CSVs, and a console table. It can run once, or continuously every 15 minutes from 8:30 AM to 5:30 PM America/New_York on weekdays.

> **Not financial advice.** Data comes from free, unofficial sources. It may be delayed by about 15 minutes, incomplete, or wrong. Check anything important against a primary source before you rely on it.

## Setup

```bash
cd value-screener
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# optional, only needed for the headless PWA test: playwright uses an installed Chrome (channel="chrome")
# or run `playwright install chromium`
```
Requires Python 3.10+ (tested on 3.13). No API keys are needed.

## Run

```bash
python -m screener run                                  # one-shot, full S&P 500 (~3-4 min cold, seconds when cached)
python -m screener run --limit-per-sector 5             # quick run: 5 names per sector
python -m screener run --sectors "Technology,Energy" --top 10
python -m screener run --weights "forward_pe=2,upside_pct=0.5,dividend_yield=0"   # or --weights weights.json
python -m screener run --universe my_list.csv           # CSV with columns ticker,sector[,name]
python -m screener run --universe "AAPL,XOM,JPM"        # S&P tickers (sector looked up)
python -m screener run --force                          # ignore the fundamentals cache
python -m screener volume                               # refresh only the sector-volume overlay data
```

Outputs go to `output/`:

| File | What it is |
|---|---|
| `index.html` | The PWA shell. It renders `rankings.json` and `volume.json`. Serve it over HTTP. |
| `dashboard.html` | A self-contained snapshot with the data inlined. It opens straight from disk (`file://`) and reloads itself every 5 minutes. |
| `rankings.json` | All scored stocks, grouped by sector, plus run metadata. |
| `volume.json` | Data for the sector-volume overlay. |
| `rankings_top.csv` | The top N per sector. |
| `rankings_all.csv` | The full ranked universe. |
| `history.json` | The last 200 scheduler refreshes. |

## Continuous mode (scheduler + web app)

```bash
python -m screener schedule                       # every 15 min, 8:30 AM–5:30 PM ET weekdays, serves http://127.0.0.1:8765/
python -m screener schedule --interval 30 --start 08:30 --end 17:30
python -m screener schedule --interval 5 --any-hours --port 8080
python -m screener schedule --no-serve            # scheduler only
```

Default schedule: 8:30, 8:45, 9:00, … 5:30 PM ET, Monday–Friday (37 runs a day). The start, end and interval are configurable (`--start`, `--end`, `--interval`, or the control file / API). Times are clock-aligned, not “every N minutes from whenever the process started.” `--any-hours` refreshes around the clock at the same interval and alignment. Exchange holidays are not modelled.

What each cycle does:
- Re-fetches prices for the whole universe, using one batched Yahoo request per 100 tickers.
- Re-fetches any fundamentals or analyst targets older than `--fundamentals-ttl`. The default is 6 hours.
- Recomputes the scores and re-ranks the top 5 per sector.
- Rewrites `rankings.json`, `dashboard.html`, and the CSVs atomically (temp file + `os.replace`).

Other scheduled behavior:
- **Sector volume** refreshes daily at 18:30 ET on weekdays (`--volume-cron`), after FINRA posts its daily file. It also refreshes at startup if the data is more than 20 hours old.
- **Startup:** one refresh runs immediately, even outside market hours, so the dashboard is never empty.
- **Exchange holidays** are not modelled. On a holiday the scheduler simply re-fetches unchanged prices.

### Controls (pause, resume, interval)
The running scheduler checks `state/control.json` every 5 seconds. You can change it in any of three ways:

```bash
python -m screener control status
python -m screener control pause            # or: resume
python -m screener control interval 15      # minutes (live reschedule; default 15)
python -m screener control start 08:30      # window start, ET
python -m screener control end 17:30        # last run of the day, ET
python -m screener control any-hours        # or: market-hours
python -m screener control run-now
```

You can also call the HTTP API. `GET /api/status` is read-only and open. **Every `POST` needs the control token** in the `X-Control-Token` header. The token is generated on first start in `state/control_token` (mode 600), or you can set it with the `SCREENER_CONTROL_TOKEN` environment variable. The token matters because a tunnel makes the API public:

```bash
T=$(cat state/control_token)
curl localhost:8765/api/status
curl -X POST -H "X-Control-Token: $T" localhost:8765/api/pause      # /api/resume, /api/refresh
curl -X POST -H "X-Control-Token: $T" "localhost:8765/api/interval?minutes=15"
curl -X POST -H "X-Control-Token: $T" "localhost:8765/api/window?start=08:30&end=17:30"
curl -X POST -H "X-Control-Token: $T" "localhost:8765/api/market_hours?only=0"
```

The third option is the app itself. Open it once as `https://<host>/index.html?token=<token>`. The app stores the token in that browser's localStorage, removes it from the URL, and then shows Pause/Resume, an interval picker, and a refresh-now button in the header. Without the token, visitors see the rankings but no controls, and any POST gets a 401.

**Background start or restart:** `./start.sh`, or `./start.sh --tunnel` to also start a Cloudflare quick tunnel. Quick-tunnel URLs change every time the tunnel restarts.

### Logs and history
Each cycle appends a line to `logs/refresh.log` (rotating, 2 MB × 5). The line includes the ET timestamp, the reason, the duration, tickers fetched, fresh vs cached counts, the number scored, and errors (with the failing tickers). Skips (paused or market closed) and control changes are logged too. The full history is kept in `state/history.jsonl`, and the last 200 entries are mirrored to `output/history.json`.

### Cron alternative (no long-running process)
Run one-shot refreshes from cron and serve `output/` with any static server. The machine's timezone must be ET, or use `CRON_TZ=America/New_York` where supported.
```cron
CRON_TZ=America/New_York
*/15 8-17 * * 1-5  cd /path/value-screener && .venv/bin/python -m screener run --no-volume >> logs/cron.log 2>&1
30 18 * * 1-5      cd /path/value-screener && .venv/bin/python -m screener volume >> logs/cron.log 2>&1
```
The first line runs every 15 minutes from 8:00 to 17:45 ET; to match the 8:30–17:30 window exactly, use these three lines instead: `30,45 8 * * 1-5`, `*/15 9-16 * * 1-5`, `0,15,30 17 * * 1-5`. Start the static server with `python -m screener serve`.

## Live site (GitHub Pages, always on)

- **Live app:** https://powderrider78.github.io/value-screener/ (works in Brave, Chrome, Safari; on iPhone use Share → Add to Home Screen)
- **Repo:** https://github.com/PowderRider78/value-screener
- **Schedule:** a GitHub Actions workflow (`.github/workflows/refresh.yml`) refreshes the rankings **every 15 minutes, 8:30 AM–5:30 PM America/New_York, Monday–Friday**, then redeploys the site. It does not depend on any computer being on.
  - The cron is `*/15 12-22 * * 1-5` (UTC), which covers the window in both EST and EDT. `scripts/in_window.py` then lets only runs inside 8:30–17:30 ET through, so daylight-saving changes need no edits. Runs triggered by hand (workflow_dispatch) skip that check.
  - Runs never overlap (`concurrency` group, `cancel-in-progress: false`). The slow-changing data (fundamentals, analyst targets, FINRA files) is kept with `actions/cache`, so a 15-minute run mostly just refreshes prices and stays polite to Yahoo. Sector volume refreshes on the first run of the morning and the last run of the evening.
  - **GitHub does not guarantee scheduled runs on time.** Expect delays of a few minutes, sometimes 10–30 under load, and occasionally a skipped run. The “Last updated” time on the page is the truth. Scheduled workflows are also paused by GitHub after 60 days without repository activity.
  - **Self-chaining (the reliable trigger):** GitHub's cron turned out to fire only about every 2 hours on this repo (runs at 1:05 PM and 3:02 PM ET on Dec 2), and the box that hosted the fallback was suspended from 12:45 PM to about 4:15 PM ET. So every run now ends with a `chain` job (`scripts/next_slot.py`): it sleeps until the next :00/:15/:30/:45 ET slot and dispatches the workflow again with the built-in token (`workflow_dispatch` is allowed to start runs; needs `actions: write`). It stops after the 17:30 ET slot and on weekends, and skips dispatching when a newer run is already queued or running, so cron, manual and chained runs never fan out. The cron entry and the box fallback remain as ways to start the chain each morning (GitHub's cron or the box, whichever comes first; a run at 8:00-8:30 ET waits for 8:30). The `pages` concurrency lock is per job so the sleeping chain job does not block refreshes.
  - **Box fallback:** because GitHub's `schedule` trigger can be late or miss runs (and on a new repo it may not fire at all for a while), the box scheduler, after each in-window 15-minute cycle, checks `gh run list` for this workflow. If no run of any event was created in the last 12 minutes and none is queued or in progress, it runs `gh workflow run refresh.yml`. The workflow concurrency group still prevents overlapping deploys. Each skip or dispatch is logged in `logs/refresh.log` as `PAGES skip:` or `PAGES dispatch:`. This needs the box to stay up and `gh` to stay signed in; set `PAGES_FALLBACK=0` to turn it off. The live site therefore refreshes from whichever of GitHub's schedule or this fallback starts first.
  - A quality gate (at least 90% of tickers scored) stops a bad Yahoo response from replacing the last good site.
  - Pages caches files for up to ~10 minutes at its CDN; the app's service worker adds a cache-buster so open apps pick up new data within about a minute of it going live.
- **Manual refresh:** GitHub repo → **Actions** → “Refresh screener and deploy to GitHub Pages” → **Run workflow**. Or `gh workflow run refresh.yml -R PowderRider78/value-screener`.
- **Hidden in the static version:** the Pause/Resume, interval picker and Refresh-now controls, because Pages has no backend to receive them. Everything else is the same: sector tabs, composite ranks, analyst targets and upside, the volume intro overlay, offline mode, and the install banners.
- **Build locally:** `python -m screener run --no-volume && python -m screener build-site --dest site` produces the same static folder (it needs the dashboard password, see below).
- **Password protection (Dec 4, 2026).** The Pages site is public on the internet, so everything on it is encrypted:
  - **What is published:** a small login page (`index.html`, no data), then `app.enc` (the dashboard), `rankings.enc` and `volume.enc`, plus the generic service worker, manifest and icons. The plaintext JSON, the CSVs and the inline-data `dashboard.html` are **not** published (they stay in `output/` on the box).
  - **How:** AES-256-GCM, with the key derived from the password by PBKDF2-HMAC-SHA256 (600,000 iterations, fixed public salt). The browser derives the key and decrypts with WebCrypto after you type the password; the password never leaves the device. Code: `screener/vault.py` (build side), `screener/web/login.html` (unlock page), `decryptJson()` in `screener/web/index.html`.
  - **Remember me:** ticking it (the default) keeps the derived key, not the password, in the browser's localStorage, so the iPhone app doesn't ask again. Unticked, it lasts for the tab. The **Lock** button forgets the key. If the password changes, the stored key stops working and the login page comes back by itself.
  - **Where the password lives:** the GitHub Actions secret `DASHBOARD_PASSWORD` (used by the workflow's build step) and `state/dashboard_password` on the box (mode 600, gitignored; used by a local `build-site`). It is never committed or logged. To change it: update both, then run the workflow.
  - **Safety nets:** `build-site` refuses to run without a password, and `verify_protected()` fails the build (so nothing deploys) if any non-whitelisted file or any plaintext marker such as a ticker or `composite` is in the output. `tests/test_site_encrypt.py` and `tests/enc_site_check.py` cover this.
  - **Limits:** it is client-side encryption on a public host. Strength depends on the password (anyone can download the ciphertext and guess offline), the code in the repo is still visible while the repo is public, and the page title and icons are visible. Making the repo private needs a paid GitHub plan for Pages.

## Branding ("blink")

The header, the intro overlay, the page title, the manifest name and `apple-mobile-web-app-title` all say **blink**. The wordmark is a triangular three-blade mark redrawn as vector paths, followed by "blink" set in Saira Extra Condensed ExtraLight (SIL Open Font License 1.1, Omnibus-Type) converted to outlines. It is inlined in `index.html` (no webfont, no CDN, works offline and on Pages) and uses `currentColor`: white on the dark theme, black if you put it on a light background. `python tools/build_brand.py` regenerates `screener/web/brand/*` from `tools/SairaExtraCondensed-ExtraLight.ttf` (needs `fonttools`); `python tools/build_icons.py` re-renders the icons (needs playwright + Chrome).

## Sector pie charts (market volume page)

Two donut charts sit side by side (stacked on a phone) with the same color per sector:

- **Share of dollar volume**: each sector's share of S&P 500 dollar volume (shares traded x price) over the trailing 5 trading days, from `volume.json`. This is how much money changed hands, not net investment flows.
- **Share of total market value**: each sector's share of the sum of its constituents' market caps from the rankings data. Yahoo gives the company-wide cap for both share classes of some issuers (Alphabet's GOOG/GOOGL), so same-name rows with caps within 3% are counted once; classes with different caps (Fox, News Corp) are summed.

Hover or tap a slice or legend row to see its % and $ amount. Both charts re-render on every refresh.

## Buying vs selling (estimate) on the market volume page

Nobody publishes buy volume vs sell volume (every trade has a buyer and a seller), so `screener/flow.py` estimates buying/selling **pressure** from price direction, using free Yahoo 5-minute bars:

- **Method (tick rule on 5-minute bars):** a bar whose close is above the previous bar's close counts its dollars (volume x close) as buy-side, below as sell-side, unchanged splits 50/50; the first bar of a session is compared with its own open. Per stock and day the buy fraction is applied to that stock's consolidated daily dollar volume, so buy $ + sell $ = the dollar volume shown everywhere else (Yahoo's 5-minute bars hold only ~55-70% of the day's volume, which is why the fraction, not the raw bar volume, is used). Sectors are sums of their constituents. Net flow = buy $ - sell $.
- **Why the tick rule and not close-location value:** it is the standard up-volume/down-volume measure and is easy to explain. A close-location-value (Chaikin money-flow style) version is computed as a cross-check (`net_dollars_5d_clv_est` in `volume.json`) and the sector ETF is run through the same method (`etf_net_dollars_5d_est`). The two methods can disagree, especially in large-cap tech, so read the sign and rank, not the exact dollars (for the 5 days ending 2026-12-01 the tick rule and CLV agreed on direction in 8 of 11 sectors, and the tick rule agreed with the sector ETF in 9 of 11; Technology was -$2.5B on the tick rule but about -$50B on CLV).
- **Cadence:** complete trading days only, the same 5 days as the dollar-volume chart. Per-day buy fractions are cached in `cache/volume/flow_YYYYMMDD.json` and never re-downloaded, so a normal run only fetches 5-minute bars when a new trading day appeared (~15 s for ~514 symbols in batches of 100). It is part of the volume job (first run of the day, last run of the day, manual runs; 18:30 ET on the box scheduler), not of every 15-minute price refresh. Yahoo keeps ~60 days of 5-minute bars.
- **UI:** the left donut splits each sector slice into a solid sub-slice (buying) and a hatched sub-slice (selling) in the sector's own color, with buy $, sell $, net $ and buy % in the legend and tooltips. Sector cards stack daily buy (solid) and sell (hatched) bars with a 5-day net-flow arrow, with a toggle back to the institutional/retail view. A diverging "Net flow ranking" chart sorts sectors by 5-day net $ (green = net buying pressure, red = net selling pressure).
- **Limits:** price direction is not who initiated each trade, institutions slice orders, and this is not actual net investment or money moving in or out of a sector.

## Methodology and scoring

**Universe:** the S&P 500 constituents and their GICS sectors, scraped from Wikipedia and cached for 24 hours. Two sectors are renamed: "Information Technology" becomes Technology and "Health Care" becomes Healthcare. Use `--universe` to supply your own list.

**Metrics.** Each stock gets these per-stock metrics, all from Yahoo via `yfinance` `Ticker.info`:

| Metric | Better | Source / definition |
|---|---|---|
| Trailing P/E | lower | `trailingPE` |
| Forward P/E | lower | `forwardPE` (next-fiscal-year consensus EPS) |
| P/B | lower | `priceToBook` |
| P/S | lower | `priceToSalesTrailing12Months` |
| PEG | lower | `trailingPegRatio` (falls back to `pegRatio`). Treated as missing (unreliable) when below 0.1 or when the implied EPS growth (trailing P/E ÷ PEG) is under 2%. A negative PEG is still ranked worst. |
| Dividend yield | higher | `dividendYield` (Yahoo gives it in **percent**; checked against the cash dividends actually paid in the last 12 months). A missing value is **missing**, not 0%. Only a stock with an empty 12-month dividend history is scored as a 0% non-payer. If Yahoo claims far more than was actually paid (or its number looks like a fraction), the history wins. If Yahoo's regular rate is well below the trailing total (a special dividend, e.g. COST), Yahoo's rate is kept. |
| FCF yield | higher | `freeCashflow / marketCap` (%). Not scored for Financials or Utilities. |
| Implied upside | higher | `targetMedianPrice / price − 1` (the median analyst target; falls back to `targetMeanPrice`, marked †). Scored only with ≥5 price targets (distinct firms with a target in the last 12 months, from Yahoo's upgrades/downgrades feed; falls back to `numberOfAnalystOpinions` if that feed is unavailable), capped at +50%. See *How targets are used*. |

**Composite score:**
1. Each metric is turned into a **percentile rank within the sector** (0–100, where 100 is best). Multiples are ranked ascending and yields and upside descending.
2. **Negative or zero earnings** (EPS ≤ 0, or a non-positive P/E or PEG) score **0** on that metric. They are not treated as missing, which would flatter loss-makers.
3. **Missing data** (for example, banks have no P/S or FCF) is excluded, and the remaining weights are renormalized. A stock whose available metrics cover less than 50% of the total weight is left unranked.
   **Negative book equity** works the same way: P/B scores 0 (worst) and the row gets a `neg. book` flag, instead of being dropped and re-weighted.
   **Sector-appropriate metrics** (`SECTOR_EXCLUDED` in `config.py`): FCF yield is not scored for Financials or Utilities; P/E (trailing and forward) and PEG are not scored for Real Estate, because depreciation distorts GAAP earnings and FFO (the REIT measure) is not available from Yahoo. These are shown greyed in the table, left blank in the sector average/median rows, and coverage is measured against the weights that apply in that sector.
4. Composite = the weighted average of the percentiles. Default weights:
   - `forward_pe` 1.725, `fcf_yield` 1.725
   - `trailing_pe` 1.15, `price_to_book` 1.15, `price_to_sales` 1.15, `peg` 1.15
   - `dividend_yield` 0.75
   - `upside_pct` 0.45 (about 5% of the total, a tie-breaker)
   - Override them with `--weights`.
5. Stocks are ranked by composite within each sector. The top N (default 5) are highlighted.

**How targets are used** (changed Dec 4, 2026). Analyst price targets are a weak forecast of the actual price, but a useful way to rank stocks against their own sector peers, so blink treats upside as a tie-breaker:
1. **Median target.** The target and upside use Yahoo's median analyst target, which one outlier analyst can't drag around. If a stock has no median, the mean is used and the cell is marked †.
2. **At least 5 analysts.** With fewer, the upside is still shown but marked `n<5` and left out of the score. It is treated as missing, so the other metrics are re-weighted.
3. **Extreme upside is flagged and capped.** Upside over +50% gets a ⚠ badge ("Extreme upside — historically least reliable"), and the score uses at most +50%.
4. **Within-sector only.** Upside is turned into a percentile among the stocks in the same sector, like every other metric, never against the whole index.
5. **Weight about 5%.** Upside's weight went from 1.5 (16% of the total) to 0.45 (4.9%). The 1.05 it gave up was spread in proportion over forward P/E, trailing P/E, P/B, P/S, PEG and FCF yield (each ×1.15). Dividend yield is unchanged and the total is still 9.25.

| Metric | Old weight | New weight |
|---|---|---|
| Trailing P/E | 1.0 | 1.15 |
| Forward P/E | 1.5 | 1.725 |
| P/B | 1.0 | 1.15 |
| P/S | 1.0 | 1.15 |
| PEG | 1.0 | 1.15 |
| Dividend yield | 0.75 | 0.75 |
| FCF yield | 1.5 | 1.725 |
| Implied upside | 1.5 | 0.45 |

Why: Bradshaw, Brown & Huang (2013) found only 38% of 12-month targets were met at 12 months, with targets about 15% too optimistic on average, and that targets implying 70%+ upside were met less than a quarter of the time. Da & Schaumburg (2011) found that ranking stocks by target-implied upside *within each sector* does carry information. Sources:
- Bradshaw, Brown & Huang (2013), "Do sell-side analysts exhibit differential target price forecasting ability?", Review of Accounting Studies: https://papers.ssrn.com/sol3/papers.cfm?abstract_id=698581
- Asquith, Mikhail & Au (2005), "Information content of equity analyst reports", Journal of Financial Economics: https://doi.org/10.1016/j.jfineco.2004.01.002
- Brav & Lehavy (2003), "An empirical analysis of analysts' target prices", Journal of Finance: https://doi.org/10.1111/1540-6261.00593
- Bonini, Zanetti, Bianchini & Salvi (2010), "Target price accuracy in equity research", Journal of Business Finance & Accounting: https://onlinelibrary.wiley.com/doi/10.1111/j.1468-5957.2010.02209.x
- Da & Schaumburg (2011), "Relative valuation and analyst target price forecasts", Journal of Financial Markets: https://academicweb.nd.edu/~zda/TargetPrice.pdf
- FactSet, target accuracy: https://insight.factset.com/do-industry-analysts-believe-the-sp-500-will-close-above-8000-in-2026

Cached fundamentals written before this change have no median target, so the first run after upgrading re-fetches them once.

**Sector average and median:** each sector tab shows two summary rows under the table, labeled Sector average (n=…) and Sector median (n=…), for every numeric column. They are computed over the full S&P 500 sector, not just the top 5, and are stored in `rankings.json` (`sector_stats`) so they refresh with every run. Blanks are skipped. The average drops trailing/forward P/E at or below 0 or above 100, and PEG at or below 0 or above 10, so a few extreme multiples cannot pull the mean. The median uses every non-blank value and is the better guide when the distribution is skewed. FCF yield is left blank for Financials, where it is not a meaningful yardstick. Figures are equal-weighted (each stock counts once), not weighted by market cap. The upside average and median use only stocks with at least 5 analysts, and the upside average caps each stock at +50% (the median doesn't). A short footnote and a key for the ⚠, n<5 and † marks sit under the table. Overview cards also show the sector median for forward P/E, FCF yield (when meaningful) and implied upside.

**Fresh price, cached fundamentals:** fundamentals are cached, but prices refresh every cycle. Price-based ratios are rescaled by `fresh price / price when fundamentals were fetched`, so P/E and the yields stay consistent with the live price.

## Intro overlay: sector volume and institutional vs retail (estimate)

The overlay appears on each app launch. Dismiss it with **Skip** or **View rankings**, and reopen it with **Market volume** in the header. Add `?nointro` to the URL to suppress it. It contains:
1. **A headline card** for the largest sector by 5-day dollar volume. It shows the sector's share of S&P dollar volume, its share volume, % change vs the prior 5 days and vs the 20-day average, and the estimated retail share.
2. **11 sector cards** with daily bars for the last 5 trading days, stacked into institutional (est.) and retail (est.), plus % changes and the SPDR ETF cross-check.
3. **An ⓘ tooltip** that explains the methodology, its limitations, and the data lag.

Sector volume is the sum of constituent daily share volume, and dollar volume is shares × close. Both come from Yahoo. The SPDR ETF volume (XLK, XLV, XLF, XLE, XLY, XLP, XLI, XLB, XLC, XLU, XLRE) is shown as a cross-check. Note that the ETFs' own trading volume behaves differently from the sum of their constituents.

**Institutional vs retail is an ESTIMATE.** No free source reports it. The estimate is built like this:
- `retail_est = FINRA daily off-exchange volume × non-ATS share of off-exchange volume`. The non-ATS share comes from FINRA OTC Transparency (latest available week, NMS Tier 1).
- `institutional_est = consolidated volume − retail_est`

The inputs:
- FINRA Reg SHO daily files (`cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt`). `TotalVolume` is the volume reported to FINRA trade reporting facilities, which is off-exchange. Each file is posted around 6 PM ET the same day.
- FINRA OTC Transparency weekly ATS / non-ATS by symbol (`api.finra.org`, public, no key). Tier 1 is **published 2–3 weeks late**, so the split ratio lags.

Limitations:
- Retail wholesaler (internalized) flow concentrates in non-ATS off-exchange volume, but that bucket also holds institutional single-dealer and block trades. Read retail as an **upper-bound proxy**.
- Any retail flow on exchanges counts as "institutional."
- If a FINRA file is unavailable, that day's split shows **N/A**. Nothing is imputed.

## Web app (PWA)

The server is `python -m screener schedule` (or `serve`). It serves `output/` with these pieces:
- **Manifest:** `manifest.webmanifest`, with name, short_name, start_url, scope, `display: standalone`, theme and background colors, and icons. The icons are real PNGs rendered from the blink mark (`tools/build_icons.py`, committed under `screener/web/icons/`): 192, 512, a separate maskable 512 and the 180 px `apple-touch-icon`.
- **iOS meta tags:** `apple-mobile-web-app-capable`, `apple-mobile-web-app-status-bar-style`, `apple-touch-icon`, and the title.
- **Service worker (`sw.js`):**
  - Precaches the shell.
  - Serves `rankings.json`, `volume.json`, and `history.json` **stale-while-revalidate**. When the background fetch brings new data, it tells the page to re-render.
  - Navigations are network-first with a fallback to the cached shell, so when offline the app shows the **last fetched rankings and overlay** with their "Last updated" time and an **Offline** badge.
  - The page polls every 60 seconds, so each 15-minute scheduler cycle appears without a reload.
- **Install UI:**
  - On Chromium browsers (Chrome, Edge, and **Brave on desktop and Android**), the page catches `beforeinstallprompt` and shows an **Install app** button.
  - On iOS there's no install prompt in any browser. The page detects iOS (including iPadOS) when it isn't already running standalone, **whatever the browser** (Safari, Brave, and Chrome on iOS are all WebKit). It then shows a dismissible banner: "tap Share, then Add to Home Screen."

### Installing on iPhone (Safari or Brave)
iOS installs PWAs and runs service workers **only over HTTPS**, with `localhost` as the only exception. One-time steps:
1. **Host it over HTTPS.** Pick one:
   - **Cloudflare Tunnel:** `cloudflared tunnel --url http://localhost:8765` gives an `https://….trycloudflare.com` URL.
   - **ngrok:** `ngrok http 8765`
   - **Tailscale Funnel:** `tailscale funnel 8765`. This is a public HTTPS URL. With `tailscale serve`, it's reachable only on your tailnet.
   - **Static hosting:** sync `output/` to GitHub Pages, Netlify, Cloudflare Pages, or S3+CloudFront after each run. You lose the control API, but rankings still update whenever you sync.

   The tunnel options make the dashboard reachable by anyone with the URL. The control API only accepts what's listed above, but if you don't want others pausing it, keep the tunnel private (Tailscale serve) or use static hosting.
2. On the iPhone, **open the HTTPS link** in Safari or Brave.
3. Tap **Share**: the square with an up-arrow, in the toolbar in Safari or in the address-bar menu in Brave. Then tap **Add to Home Screen**, then **Add**.
4. **Launch it from the new home-screen icon.** It opens full-screen (standalone), and after the first load it works offline with the last rankings.

## Data sources, keys and rate limits

| Source | Used for | Key | Limits / notes |
|---|---|---|---|
| Yahoo Finance via `yfinance` | fundamentals, analyst median/mean target, prices, daily volume | none | Unofficial. `yfinance` handles the cookie/crumb that raw `quoteSummary` requires (it returns 401 without one). Undocumented throttling, so HTTP 429 is possible if you go too fast. This app caps per-ticker calls at **3 per second** with 3 worker threads and retries with exponential backoff. If a fetch fails, it falls back to stale cache. Prices are batched at 100 tickers per request, and tickers that drop out of a batch are retried once. |
| Wikipedia S&P 500 list | universe and GICS sector | none | Cached for 24 hours |
| FINRA Reg SHO daily files | off-exchange daily volume | none | Posted around 6 PM ET; cached on disk |
| FINRA OTC Transparency API | weekly ATS/non-ATS split | none (public datasets) | 2–3 week lag for Tier 1; cached per week |
| Finnhub (optional fallback) | P/E, P/B, P/S, dividend, FCF when Yahoo fails | `FINNHUB_API_KEY` env var (free) | Free tier is **60 calls per minute**. Price targets are premium on Finnhub, so the fallback leaves targets blank. *Untested here (no key).* |

**Rate budget:** a full S&P 500 cycle every 15 minutes is about 6 batched price requests. Fundamentals are re-fetched only once their 6-hour TTL expires, which is about 500 calls spread across one cycle every 6 hours. That's roughly 2.5–3 minutes at 3 per second. The volume job runs once a day: about 6 Yahoo batches, 5 FINRA files, and 2 FINRA API pages.

## Caveats
- Yahoo data is delayed and sometimes stale or inconsistent, for example a P/E based on an odd EPS period. Values that aren't available are shown as N/A or left blank, never filled in.
- Financials and REITs often lack P/S, FCF, or a meaningful P/B (and FCF / P/E are deliberately not scored for some sectors, see above). Their scores rest on fewer metrics, and the `coverage` column in the CSV shows how many.
- Alphabet's two share classes (GOOG and GOOGL) are both S&P constituents and are ranked separately.
- Value screens favor cheap stocks. Cheap can mean a value trap.
- The institutional/retail split is a rough estimate (see above).

## Round 1 fixes (Dec 4, 2026): what changed and why
From the team critique: sector-appropriate metrics (above); negative book equity penalized and flagged; missing dividend is missing; PEG sanity; price-target counting for the 5-target rule; flags on the dashboard (`peak?` forward EPS over 2x trailing or forward P/E under 5, `GAAP gap` forward EPS over 3x trailing GAAP, `neg. book`, `stale`, `held`); a stale-cache cap (a fallback record older than 24 h, or one that spans an earnings date, is not used, and a fresh record that spans an earnings date is refetched); fundamentals age per row (hover the ticker); a **rank buffer** (a challenger must beat the incumbent #5 by 1.0 composite point to enter the top 5; the previous top 5 is kept in `state/prev_top5.json` locally and in the Actions cache on the live site; the first run after a cache reset has no buffer); and dual share classes (GOOGL/GOOG, FOXA/FOX, NWSA/NWS) counted once (the first listed class is kept). yfinance is pinned to 1.8.0 because the field units and the upgrades/downgrades feed vary between versions. Not yet done: the quality, momentum and revisions blocks.

## Scoring v2 (built Dec 2026, OFF by default)
Switched on with `BLINK_SCORING=v2` (environment) locally, or the repo variable `BLINK_SCORING=v2` for the live site
(Settings -> Secrets and variables -> Actions -> Variables). Without it everything runs the v1 scoring above.
All weights and metric sets live in `config.py` (`V2_*`); the code is `screener/scoring_v2.py` and `screener/data_v2.py`.

**Blocks** (each metric is a percentile, 0-100, within the stock's GICS industry group when that group has at least
15 S&P 500 names, otherwise within its GICS sector; blocks average their metrics; composite = weighted mean of blocks):

| Block | Weight | Metrics (default) | Financials | Real Estate | Utilities |
|---|---|---|---|---|---|
| Value | 45% | EBIT/EV (EBITDA/EV if no EBIT), forward E/P, FCF yield | forward E/P, B/P (negative book = worst) | EBITDA/EV, approx. FFO yield | EBIT/EV, forward E/P |
| Quality | 30% | gross profit/assets, ROIC, accruals (low good), net debt/EBITDA (x0.5), interest cover (x0.5) | ROE, equity/assets | as default | as default |
| Momentum / revisions | 20% | 12-1 residual momentum (x2), 90-day % change in FY0/FY1 consensus EPS, 30-day revision breadth | same | same | same |
| Shareholder yield | 5% | (dividends + buybacks - issuance) / market cap, TTM | same | same | same |

- Yields rather than multiples (E/P, EBIT/EV) so negative earnings rank low without special cases.
- Trailing P/E, PEG, P/S, dividend yield and analyst upside are display columns only (0 weight).
- **Missing data:** a missing metric inside a block scores the 25th percentile, as long as the block has at least one
  real metric; a block with no real metric is missing. A stock needs 2 of the 3 main blocks (value, quality, momentum),
  otherwise it is unranked and flagged `thin data`. A missing yield block counts as 25.
- **Flags:** round-1 flags plus `distress` (Altman Z under 1.81 *confirmed* by weak debt service: interest cover under
  3x, net debt/EBITDA over 4x, or EBIT at or below 0; non-financials, and not Utilities or Real Estate, where the
  manufacturing-fitted model flags most healthy companies; an unconfirmed Z under 1.81 shows a display-only `low Z`) and `falling knife` (bottom 10% of the universe on
  raw 12-1 momentum). Distress names are shown but ranked after every non-distress name, so they never make the top 5,
  and the rank buffer never holds them.
- **Trailing-vs-forward gap, relative (display only, no score weight):** implied growth g = forward EPS / trailing
  EPS (= trailing P/E / forward P/E). `gap vs peers` when g is above the peers' 90th percentile or above 2x their
  median (and g >= 1.25); peers = GICS sub-industry with at least 8 valid names, else industry group, else sector.
  `gap vs history` when g is at least 1.5x the stock's median annual EPS growth over the last ~4 fiscal years and above
  its best year (needs 2+ year-on-year ratios with positive EPS). Daily g snapshots are kept in
  `cache/v2/g_snapshots.json` so a true trailing-vs-forward history builds up. The absolute `peak?` and `GAAP gap`
  flags stay, and every earnings flag's tooltip shows g, the peer median and 90th percentile, the stock's percentile and
  its own history. Research: La Porta (1996) J. Finance 51(5); Chan, Karceski & Lakonishok (2003) J. Finance 58(2);
  Bradshaw & Sloan (2002) JAR 40(1).
- **Residual momentum:** monthly returns over the last 36 complete months regressed on SPY; the score is the sum of the
  residuals for months t-12..t-2 divided by their standard deviation (the beta is estimated on the same window).
- **Estimate revisions:** from yfinance `eps_trend` (consensus EPS now vs 90 days ago) and `eps_revisions`
  (analysts revising up vs down in the last 30 days). No snapshots needed: Yahoo already gives the history.
- **Data cost:** statements (TTM income statement and cash flow, quarterly balance sheet) are cached 7 days and refetched
  after an earnings date; EPS trend/revisions 24 h; 40 months of daily prices once a day. The first v2 run fetches
  everything (~5 calls per ticker, about 15 minutes); the workflow timeout is 45 minutes.
- **Caveats (ESTIMATES):** all inputs come from Yahoo via yfinance (no point-in-time history, no restatement control);
  approximate FFO is NI + D&A + the cash-flow gain/loss adjustment, not Nareit FFO; the scoring is not backtested.

Sources: Novy-Marx (2013) "The other side of value", JFE 108(1); Asness, Frazzini & Pedersen (2019) "Quality minus
junk", RAST 24; Sloan (1996) accruals, Accounting Review 71(3); Piotroski (2000) JAR 38; Altman (1968) J. Finance 23(4);
Loughran & Wellman (2011) enterprise multiple, JFQA 46(6); Blitz, Huij & Martens (2011) residual momentum, J. Empirical
Finance 18(3); Jegadeesh & Titman (1993) J. Finance 48(1); Gleason & Lee (2003) revisions, Accounting Review 78(1);
Boudoukh, Michaely, Richardson & Roberts (2007) shareholder yield, J. Finance 62(2); Asness, Moskowitz & Pedersen (2013)
"Value and momentum everywhere", J. Finance 68(3); Damodaran (2009) valuing financial firms; Nareit on FFO.

## Paper-trading sim (Sim tab, Dec 7 2026 open to Mar 31 2027 close)
A hypothetical $1,000 portfolio run on blink's v2 rankings. No orders are ever placed. The frozen rules are listed on the
Sim tab and in `screener/sim.py` (`RULES`, `RULES_TEXT`). In short: 10 names, equal dollars, max 2 per sector; weekly
rebalance at the last close of each week; buys need rank #1-#20 and no distress/knife/stale/held/gap flags, no SO, and
no earnings in the buy week; sells on distress, rank below #30 (hysteresis) or a 5-point better challenger, at most 2
discretionary sales a week; no repurchase within 31 days of a loss sale; 5 bps slippage per side.

- `python -m screener sim freeze` writes `sim/strategy.enc` (rules + Monday picks, AES-GCM with the dashboard key) and a
  plaintext copy in `state/sim/strategy.json`. It refuses after Monday's open. Its sha256 is stamped into the state and
  shown on the page; a changed strategy makes the sim refuse to run.
- `python -m screener sim step` runs after every refresh (Actions step "Paper-trading sim", and the box scheduler as the
  fallback). It records what has become due (Monday opening prints, the weekly decision from rankings that started in the
  30 minutes before the close, close fills 20 minutes after the close) into `sim/state.enc` with a fast-forward push to
  main (a second writer is rejected, re-reads and finds nothing to do), then writes `output/sim.json`, published only as
  `sim.enc`. Ledger, FIFO tax lots, wash sales, checkpoints, benchmarks and the equity curve are replayed from those two
  files plus Yahoo bars every time, so a missed refresh is backfilled automatically.
- After the Mar 31 close is recorded the finished page is saved as `sim/final.enc` and served unchanged.
- Tax panel: lot-level FIFO, realized short-term gains/losses split into tax years 2026 and 2027 at Dec 31, unrealized
  short-term, wash-sale detection (loss disallowed and added to the replacement lot), and an estimate at a rate you type
  (kept in your browser only). Estimates only: confirm with a CPA.

## Tests
```bash
python -m screener schedule --interval 1 --any-hours --limit-per-sector 3 &   # short-interval scheduler
python tests/test_sector_stats.py                                             # sector average / median unit tests
python tests/test_site_encrypt.py                                            # published site is ciphertext only
python tests/enc_site_check.py                                                # headless Chrome: unlock, remember me, offline, lock
python -m pytest tests                                                     # unit tests incl. tests/test_round1_fixes.py and tests/test_sim.py (dev: pip install pytest)
python tests/test_target_scoring.py                                           # analyst-target rules: median, 5+ analysts, 50% cap, weights
python tests/pwa_check.py http://127.0.0.1:8765/                               # headless Chrome PWA/offline/mobile checks
```
Screenshots are saved to `output/screenshots/`.

## Layout
```
screener/
  __main__.py   CLI (run | schedule | serve | volume | control | build-site | sim)
  config.py     sectors, metrics, default weights, TTLs, rate limits
  universe.py   S&P 500 / CSV / ticker-list universe
  data.py       yfinance fetch, cache, rate limit, retries, Finnhub fallback
  vault.py      password encryption of the published site (AES-GCM / PBKDF2)
  scoring.py    metric derivation + within-sector percentile composite
  stats.py      sector average and median over the full sector universe
  volume.py     sector volume + FINRA-based institutional/retail estimate
  output.py     CSV / JSON / console / HTML snapshot / PWA assets
  scheduler.py  APScheduler loop, control file, refresh log + history
  sim.py        paper-trading sim: frozen rules, weekly decisions, replay, FIFO tax lots, wash sales
  server.py     static server + control API
  icons.py      PNG icon generation
  web/          index.html (shell + overlay), sw.js, manifest.webmanifest
tests/pwa_check.py
```
