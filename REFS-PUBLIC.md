# REFS-PUBLIC.md - Public References

> Record external public repositories, datasets, documentation, APIs, or other
> public resources that this repository utilizes or depends on.
> This file is tracked and intentionally kept free of private or local-only details.

## Public Repositories

- No fixed external code repository is the main upstream; the repo renders
  local scheduler manifests and also provides a portfolio web portal.

## Public Datasets and APIs

- https://accounts.spotify.com/ and https://api.spotify.com/ — OAuth and Web
  API endpoints used by the optional Spotify playlist and playback integrations
- https://accounts.google.com/, https://oauth2.googleapis.com/, and
  https://www.googleapis.com/youtube/v3/ — OAuth and YouTube Data API endpoints
  used by the optional playlist synchronization
- https://openlibrary.org/ and https://covers.openlibrary.org/ — book search,
  catalog metadata, and cover images used by the library pages
- https://api.tvmaze.com/ — episode metadata used by the show guide
- https://api.themoviedb.org/ and https://query.wikidata.org/ — optional film
  and television metadata used by the media catalog
- https://archive.org/ and https://export.arxiv.org/ — public reading and Atom
  sources used by the reading list
- https://torrents-csv.com/, https://nyaa.si/, and https://apibay.org/ —
  optional public release-search sources used by the media workflow
- https://html.duckduckgo.com/html/ — paced public-web lookup used to find
  allowlisted list-item destinations
- https://www.amazon.com/, https://www.walmart.com/, https://www.target.com/,
  https://www.ebay.com/, https://www.bestbuy.com/, https://www.kroger.com/,
  and https://www.instacart.com/ — US shopping and grocery search destinations
  offered by list lookup
- https://www.amazon.co.jp/, https://search.rakuten.co.jp/,
  https://shopping.yahoo.co.jp/, https://www.yodobashi.com/, and
  https://lohaco.yahoo.co.jp/ — Japan shopping and grocery search destinations
  offered by list lookup
- https://www.themoviedb.org/, https://www.imdb.com/, and
  https://www.justwatch.com/ — movie search destinations offered by list lookup
- https://open.spotify.com/, https://music.apple.com/, https://bandcamp.com/,
  and https://www.youtube.com/ — music/video link and search destinations used
  by list pages

## Documentation and Specifications

- https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html - systemd service-unit reference
- https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html - systemd timer reference
- https://man7.org/linux/man-pages/man5/crontab.5.html - cron syntax reference used by the cron renderer
- https://flask.palletsprojects.com/ - Flask documentation for the local web UI
- https://developer.spotify.com/documentation/web-api/ — Spotify Web API
  reference for the playlist and playback integrations
- https://developers.google.com/youtube/v3 — YouTube Data API reference for
  playlist synchronization
- https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service — Wikidata query
  service reference for media metadata
- RIFE interpolation: network from https://github.com/HolyWu/vs-rife (MIT), after https://github.com/hzwer/Practical-RIFE ; weights https://github.com/HolyWu/vs-rife/releases/download/model/flownet_v4.25.pkl , sha256 `6615790efd627772917205db291f51cd392528a157ecbb2ecaeec3bff8eb6de2`

## Notes

- clockwork is a local render/install tool. The durable external references are the scheduler specifications it targets, not any upstream service API.
