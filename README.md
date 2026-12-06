# gamethumbs-warmer

Pre-generates [game-thumbs](https://github.com/sethwv/game-thumbs) channel logos and programme art used in a [Dispatcharr](https://github.com/Dispatcharr/Dispatcharr) guide, so they are already in the game-thumbs cache when Dispatcharr or your IPTV clients request them.

On a schedule it:

1. Downloads Dispatcharr's XMLTV guide.
2. Collects every channel `<icon>` and programme `<icon>` that points at game-thumbs, whichever tool put it there (Teamarr, [EPG Alligator](https://github.com/zwar098/EPG-Alligator), your provider). Programme art is limited to shows that haven't ended and start within `LOOKAHEAD_HOURS`.
3. Requests each image with limited concurrency, so game-thumbs renders and caches it.

Images that are already cached come back instantly, so re-running every hour is cheap.

## Setup

1. Download [`docker-compose.yml`](docker-compose.yml) to your server.
2. Set `EPG_URL` and `GAMETHUMBS_URL` to your own URLs.
3. Start it:

```bash
docker compose up -d
```

4. Watch the logs:

```bash
docker logs -f gamethumbs-warmer
```

Example run:

```
Found 14 channel logo(s) and 23 programme image(s) within 24h; warming with concurrency 6
  generated in 1.7s: /nhl/Buffalo Sabres/Columbus Blue Jackets/thumb.png?style=1
  ...
Done in 5s: 11 generated, 26 already cached, 0 failed
```

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `EPG_URL` | *(required)* | Dispatcharr XMLTV URL, e.g. `https://dispatcharr.example.com/output/epg/Default?cachedlogos=false` |
| `GAMETHUMBS_URL` | *(required)* | game-thumbs base URL **as it appears in the guide**. Only images under this URL are warmed. If different tools (e.g. Teamarr and EPG Alligator) use different addresses for the same game-thumbs, list them all, comma separated. |
| `GAMETHUMBS_INTERNAL_URL` | *(empty)* | Optional. Send every request here instead, e.g. `http://game-thumbs:3000`, to skip the reverse proxy. Applies to all `GAMETHUMBS_URL` entries. |
| `RUN_AT_MINUTES` | `25` | Minute(s) past each hour to run, comma separated (e.g. `25,55`). |
| `RUN_ON_STARTUP` | `true` | Also run once when the container starts. |
| `CONCURRENCY` | `6` | Simultaneous requests to game-thumbs. Keep this modest so game-thumbs' queue doesn't grow long enough for requests to time out. |
| `LOOKAHEAD_HOURS` | `24` | Only warm programme art for shows starting within this window. |
| `REQUEST_TIMEOUT` | `120` | Seconds to wait for one image. |
| `MAX_RETRIES` | `3` | Retries for timeouts and server errors. A 404 or other 4xx except 408/429 isn't retried. |
| `CACHED_THRESHOLD_MS` | `500` | Responses faster than this are counted as "already cached" in the summary. This is only a guess based on timing; game-thumbs doesn't report cache hits. |
| `TZ` | `UTC` | Timezone for log timestamps. |

## Things to know about game-thumbs

- **The cache key is the exact path and query string.** The hostname isn't part of it, which is why `GAMETHUMBS_INTERNAL_URL` warms the same entries. Encoding does matter: the warmer sends spaces as `%20`, as browsers and most clients do.
- **Rate limiting.** game-thumbs allows `RATE_LIMIT_PER_MINUTE` uncached requests per IP (default 30). When it returns HTTP 429, the warmer pauses all requests until the limit resets and then continues. To avoid the slowdown on busy days, raise `RATE_LIMIT_PER_MINUTE` on the game-thumbs container.
- **The cache is cleared on restart.** game-thumbs deletes its cache when the container starts. The warmer's startup run and hourly runs repopulate it.

## Building locally

```bash
docker build -t gamethumbs-warmer .
```

Or run it without Docker (Python 3.9+, standard library only):

```bash
EPG_URL=... GAMETHUMBS_URL=... python warmer.py
```

## License

[GPL-3.0](LICENSE)
