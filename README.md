# magpie-epg

Tiny, provider-agnostic EPG aggregator powered by GitHub Actions + GitHub Pages.

- Automatically refreshes every **12 hours** from public `epgshare01.online` XMLTV feeds (`US`, `US_SPORTS`, `CA`, `UK`, `IN`, `AU`, `MY`).
- Emits ultra-compact `.json.gz` bundles (current + next 72 hours) with region-preserving normalized lookup keys.
- Zero IPTV credentials, zero servers, zero cost.
