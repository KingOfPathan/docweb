| Best choice | Where | Cost |
|---|---|---|
| Extend [DocWeb’s SVG bars](../ftc/web.py#L144-L154) and [existing CSS](../ftc/static/app.css) | Home first run and System conversion history | No new dependency or script |
| Borrow [Tabler](https://preview.tabler.io/) card layouts | Home status and Problems | Small changes to Python and CSS |
| Keep the [local icons](../ftc/static/icons.svg). Add a [Tabler Icons](https://github.com/tabler/tabler-icons) clock only if useful | Night OCR | One optional SVG symbol plus its MIT notice |

# Free dashboard designs for DocWeb, 18 December 2026

Keep search as the centre of Home. The [current page](../docs/images/05-home.png) already has a dark blue menu, a wave behind search and coloured collection cards. A second row of permanent totals would repeat the ready count and compete with those cards. Show extra detail while work is pending. Put history beside the controls on [System](../docs/images/13-system.png).

## What fits

The [project rules](../CLAUDE.md), [offline promise](../README.md) and [page header](../ftc/web.py#L380) rule out remote assets, tracking and inline code. The [page shell](../ftc/web.py#L441-L442) loads local files. [app.css](../ftc/static/app.css) is 28,648 bytes, [app.js](../ftc/static/app.js) is 7,425 and [icons.svg](../ftc/static/icons.svg) is 2,768. Keep the two local font weights and their [OFL notice](../ftc/static/atkinson-OFL.txt).

The tables link to project documentation and file listings. Sizes are examples of one minified stylesheet as listed, before transfer compression, excluding scripts, fonts, maps, images and plugins. They are lower bounds for full dashboards. Package links are research references only. For individual icons I use a suggested size budget based on the [existing symbols](../ftc/static/icons.svg), since each path differs.

Fit and effort are my assessment from those sources and [DocWeb’s code](../ftc/web.py), without installing or running demos. Low means one local component, medium means several states or a query, high means replacing shared layout or controls. A conditional fit needs changes before use. Even local CSS can refer to blocked images. Check every import, font and image URL, including embedded data URLs, against [default-src](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/default-src) and [style restrictions](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/style-src).

### Dashboard templates

| Free project and licence | CSS size | Build and JavaScript | Offline policy and effort | Idea worth keeping |
|---|---|---|---|---|
| [Tabler](https://github.com/tabler/tabler), MIT | [1.4.0, 536 kB](https://app.unpkg.com/@tabler/core@1.4.0/files/dist/css) | [Prebuilt files](https://github.com/tabler/tabler/blob/dev/core/README.md), Bootstrap 5, bundled JS for interactive parts | Static cards possible locally after URL checks. Reject full kit, high | A number, short label and action per Home card |
| [AdminLTE 3.2](https://github.com/ColorlibHQ/AdminLTE/tree/v3.2.0), MIT | [3.2.0, 1.33 MB](https://cdn.jsdelivr.net/npm/admin-lte@3.2.0/dist/css/) | Download ready, [Bootstrap 4 and jQuery](https://adminlte.io/docs/3.2/dependencies.html) | Local files possible but required libraries fail the brief. High | [Small boxes](https://adminlte.io/docs/3.2/components/boxes.html) for problem counts |
| [CoreUI Free Bootstrap](https://github.com/coreui/coreui-free-bootstrap-admin-template), MIT | [Core CSS 5.5.0, 315 kB](https://app.unpkg.com/@coreui/coreui@5.5.0/files/dist/css) | Template uses npm tooling and CoreUI JS. [Compiled CSS available separately](https://coreui.io/bootstrap/docs/getting-started/download/) | Local static subset conditional on URL checks. Full template fails tooling and library limits. High | Group System activity and actions under clear headings |

### CSS kits

Each has ready CSS with no required JavaScript or local build. Avoid loading a second global stylesheet. DocWeb already sets [type, spacing, focus and status colours](../ftc/static/app.css#L1-L28).

| Project and licence | CSS size | Offline policy and effort | Idea worth keeping |
|---|---|---|---|
| [Pico CSS](https://github.com/picocss/pico), MIT | [2.1.1, 83.3 kB](https://app.unpkg.com/@picocss/pico@2.1.1/files/css) | [Local CSS](https://picocss.com/docs) conditional on replacing embedded control images where blocked. Medium | Group Browse filters with visible labels |
| [water.css](https://github.com/kognise/water.css), MIT | [2.1.1, 22.14 KB](https://cdn.jsdelivr.net/npm/water.css@2.1.1/out/) | Local classless rules work for plain text. Check control images and global width. Medium | Quiet document typography |
| [Simple.css](https://www.jsdelivr.com/package/npm/simpledotcss), MIT | [About 10 KB](https://simplecss.org/) by project estimate | Local plain CSS fits basic pages. Global layout needs review for split view. Medium | Clear headings and tables for daily reports |
| [Bulma](https://github.com/jgthms/bulma), MIT | [1.0.4, 662.04 KB](https://cdn.jsdelivr.net/npm/bulma@1.0.4/css/) | [Single CSS file](https://www.jsdelivr.com/package/npm/bulma) works locally for static layouts. High to switch classes and remove conflicts | Wrapping tags for search filters |

### Icons and charts

| Option and licence | Size to add | Build and JavaScript | Offline policy and effort | DocWeb use |
|---|---|---|---|---|
| [Tabler Icons](https://github.com/tabler/tabler-icons/blob/main/packages/icons/README.md), MIT | Budget 1 KB for one 24 by 24 outline | Neither for SVG | Yes, local symbol. Low | Clock for deferred OCR. The 2 pixel stroke suits the menu |
| [Heroicons](https://github.com/tailwindlabs/heroicons), MIT | Budget 1 KB for one 24 by 24 outline | Neither for raw SVG | Yes, local symbol. Low | Page or file marker in Search |
| [Lucide](https://github.com/lucide-icons/lucide), [ISC plus MIT for inherited work](https://github.com/lucide-icons/lucide/blob/main/LICENSE) | Budget 1 KB for one simple clock | Neither for [static SVG](https://lucide.dev/guide/packages/lucide-static) | Yes, local symbol. Low | Activity marker on System |
| [Charts.css](https://github.com/ChartsCSS/charts.css), [MIT](https://github.com/ChartsCSS/charts.css/blob/main/LICENSE) | [1.1.0, 76.2 kB](https://app.unpkg.com/charts.css@1.1.0/files/dist) | Neither for compiled CSS | [Examples](https://chartscss.org/components/orientation/) put values in style attributes. Blocked as written. Medium to move fixed ranges into CSS classes | A table that doubles as a chart. Rounding values to classes loses precision |
| [Native SVG rectangles](https://developer.mozilla.org/en-US/docs/Web/SVG/Reference/Element/rect), original DocWeb code under [MIT](../LICENSE) | 0 library bytes, seven rectangles per weekly chart plus labels | Neither | Yes, numeric geometry and local classes as in [bar()](../ftc/web.py#L144-L154). Medium | Exact daily conversion counts |
| [HTML progress](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/progress), original code under [MIT](../LICENSE) | 0 library bytes, one element and label per collection | Neither | Yes, native value and max attributes. Low | First scan with unknown total. Omit value until the total is known |

**Licence decision.** [DocWeb is MIT](../LICENSE). The [MIT terms](https://opensource.org/license/mit) allow reuse, changes and distribution with the copyright and permission notice. Ship the complete licence from each exact release copied, including its copyright lines, alongside the application. For Lucide keep the entire linked file with both notices. These terms can coexist with DocWeb’s MIT licence. Check bundled assets separately. A template’s licence alone does not clear demo photos, fonts or plugins. Drawing our own cards and bars adds no third-party notices.

## Changes worth making, in order

1. **[Home status](../ftc/web.py#L711-L730).** Keep the [empty start](../docs/images/02-first-start.png) simple. During discovery say “Finding documents”. Once the scan has a reliable total, show “18 of 24 ready, 4 waiting, 2 need attention” with the [Folders bar](../docs/images/04-folders.png). Link counts to filtered lists. Count only allowed collections, as on [reader Home](../docs/images/16-reader.png). Keep pause and disk alerts above the cards. Reuse the [existing refresh safeguards](../ftc/static/app.js#L1-L12).
2. **[System](../docs/images/13-system.png).** Keep controls visible. Split waiting into queued, retrying and waiting for night OCR using [document states](../ftc/web.py#L45-L80). Count deferred scans once. Explain the [night schedule](../docs/WALKTHROUGH.md#b4-watch-it-work). Below the controls draw seven bars for the last seven complete local days. Group [converted events](../ftc/worker.py#L658) by day. A repeat conversion counts again. The [report](../ftc/worker.py#L1120-L1128) uses a rolling 24 hours. Label the time zone, show zero on known quiet days and mark missing history unavailable. Skip scaling when all counts are zero.
3. **[Problems](../docs/images/12-problems.png).** Give each group a count and one next action from the [walkthrough](../docs/WALKTHROUGH.md#d1-once-a-week-problems). Separate warnings that need checking against the original from failures that can be retried. Leave scheduled OCR out.
4. **[Browse](../docs/images/11-browse.png).** Keep the folder path visible. Put active filters and a clear link above the list. Reuse [status pills](../ftc/web.py#L139-L142) beside filenames. Let long names wrap.
5. **[Search results](../docs/images/06-search.png).** Make the linked sentence the strongest text. Put collection and page number on a quieter line. Keep the highlighted match readable on a [phone](../docs/images/14-phone.png).
6. **[Document view](../docs/images/07-document.png).** Mark the current page in the jump links and keep Copy path and [Side by side](../docs/images/08-side-by-side.png) together. Preserve both reading columns. Keep charts on System.

## Checks before shipping any design

- Follow [WCAG 2.2](https://www.w3.org/TR/WCAG22/) for keyboard access, visible focus, text contrast of at least 4.5 to 1 for normal text and reflow at 320 CSS pixels. Pair colour with words. Give the chart a caption and [table of dates and counts](https://www.w3.org/WAI/tutorials/images/complex/). Hide decorative SVG from assistive technology as [DocWeb already does](../ftc/web.py#L171). Announce meaningful state changes once.
- Test [Arabic pages](../docs/images/09-arabic.png), mixed filenames, digits and highlighted snippets. Use [dir="auto"](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Global_attributes/dir) per unknown text block, explicit RTL and Arabic language for known Arabic paragraphs and [bdi](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/bdi) around inserted names. Use [logical spacing](https://developer.mozilla.org/en-US/docs/Web/CSS/CSS_logical_properties_and_values) and check Arabic glyphs on an offline client.
- With outside access blocked and cache cleared, inspect requests and the policy console on all six pages. Require only same-origin requests, no tracking and no policy errors. Repeat with scripts disabled, then with a restricted reader. Verify that totals and links reveal no hidden collections and that refresh preserves typing and focus.
