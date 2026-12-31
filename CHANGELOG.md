# Changelog

Every release is an annotated git tag `vX.Y.Z` on `main`; see "Releasing" in
the README. The server logs the tag or commit it runs from as its first line
on stderr at every start, so a Claude Desktop or Claude Code log can always be
matched to an entry here.

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versions: [Semantic Versioning](https://semver.org/spec/v2.0.0.html), where
a MAJOR change alters what a tool does or removes one, MINOR adds a tool or
a behaviour, PATCH fixes one.

## [Unreleased]

## [1.0.11] - 2026-12-31

### Security

- `opentelemetry-api` 1.45.2 replaces 1.44.0 in the lockfile, whose trace
  header parsing can be made slow (GHSA-mf5v-w3w3-f6cg, GHSA-xcq7-p3pf-p88h).
- `PyJWT` 2.15.0 replaces 2.14.0 in the lockfile (GHSA-42vr-xj54-vc7v,
  GHSA-x33g-cr3x-6449); this server does not use it.

## [1.0.10] - 2026-12-31

### Security

- `certifi` 2026.11.20 replaces 2026.7.22 in the lockfile, whose bundle still
  trusts a root with compromised intermediate keys (GHSA-6q48-6c7w-9gw2).

## [1.0.9] - 2026-12-23

### Fixed

- Two server processes no longer spend the same refresh token, which could
  report a lost login: a file lock covers reading, refreshing and saving it,
  in the server and in `pocketcasts-mcp-auth`. A refused token is tried once
  more if a newer one has been stored meanwhile (#48).

## [1.0.8] - 2026-12-21

### Changed

- Pin CI checkout to v7.0.1 and write formatted shell files during pre-commit
  (#46).

## [1.0.7] - 2026-12-12

### Fixed

- `move_to_front` on the episode now playing (position 1) leaves the queue
  as it is instead of demoting that episode; it reads the queue first and
  sends nothing when the episode is already first (#20).
- `resolve_podcast` refetches the subscription list on a miss or weak
  match, at most once per `TITLES_REFETCH_MIN_INTERVAL_SECONDS`, so a show
  subscribed after the title cache was filled is found rather than an
  older show with a similar title (#14).
- `scripts/install-desktop-config.sh` points Claude Desktop at the server
  in the checkout it runs from (or `PROJECT_DIR`), not one hard-coded
  path (#24).

### Removed

- The unused `TITLES_TTL_SECONDS` constant (#40).

## [1.0.6] - 2026-12-10

### Fixed

- The version line at start-up no longer hangs the server when git hangs:
  `git describe` gets no stdin and a 5 s limit, and gives `unknown` on a
  timeout. git is looked up in /usr/bin first, then on PATH, so a git
  installed elsewhere is found (#25).

## [1.0.5] - 2026-11-30

### Fixed

- `remove_from_up_next` and `move_to_front` no longer report failure, or
  say the episode was lost, when the write was applied and only the queue
  read after it failed. They return null `episodes` and `count` with a
  `warning` saying what is known; a move whose first `play_next` cannot
  be checked stops there, without removing the episode (#29).
- A podcast title that matches several subscriptions equally well is
  refused with an error naming the candidates and asking for the uuid,
  instead of resolving to the first one in API order (#16).
- A 429 or 5xx from the podcast list is reported as a Pocket Casts HTTP
  error instead of refreshing the token and asking you to log in again.
  Only a 401, or an error with no status, triggers the refresh, so a 403
  no longer does (#18).
- Up Next tools no longer fail when podcast titles cannot be fetched
  after the queue call succeeded: `get_up_next` and the write tools
  return the queue with null `podcast_title` and a `warning` key naming
  the error (#19).
- An empty or blank `podcast` argument is refused instead of resolving to
  the first subscription, and a name of one or two letters is no longer
  matched as a substring of any title (#15).
- Adding or moving an episode whose `/user/episode` reply has a null
  `duration` or `fileType` no longer fails; the lookup reads only the five
  fields the queue needs (#21).
- Error messages quote at most 200 characters of an api-pocketcasts
  error, so a 5xx HTML page or a failed validation no longer puts
  kilobytes into a tool error or the `NotLoggedIn` message (#26).
- A write whose Up Next reply uses the legacy `order` + `episodes{}` shape
  no longer reports an empty queue; every up_next reply is normalised, not
  only `get_up_next`'s (#22).
- `move_to_front` no longer sends `play_next` again when the re-add was
  accepted but the queue could not be read afterwards; it reads the queue
  once more instead, and sends it again only if that read shows the
  episode missing (#32).

## [1.0.4] - 2026-11-20

### Fixed

- `move_to_front` adds the episode before it removes the old copy, so a
  failed add can no longer leave the episode out of Up Next (#13).
- Access-token refresh is serialised across parallel tool calls, so two
  calls no longer refresh with the same refresh token and break the
  session (#13).
- A newly subscribed show is no longer resolved to an older subscription
  by a stale title cache; the list is refetched first, and a failed
  refetch keeps the cached titles (#13).
- A transient token-refresh failure (HTTP 5xx or 429, a network error or
  an unreadable reply) raises `RefreshUnavailableError` ("try again
  shortly; the stored login is untouched") instead of `NotLoggedIn`. Only
  a 400 or 401 from `/user/token` means the refresh token was refused and
  asks you to run `pocketcasts-mcp-auth` again; `pocketcasts-mcp-auth
  --check` reports the same distinction (#17, #27).

## [1.0.3] - 2026-11-02

### Changed

- The pre-commit shellcheck hook passes `-x`, as dev-toolchain's template
  does, so a staged script whose sourced file is not staged no longer fails
  SC1091 (dev-toolchain#43).

## [1.0.2] - 2026-10-29

### Added

- MIT licence (`LICENSE`); the repository is now public.

## [1.0.1] - 2026-10-29

### Changed

- CI follows dev-toolchain's template: push runs on `main` only and a
  newer push to a PR cancels its older run, so a PR runs once;
  `actions/checkout` v7 and `astral-sh/setup-uv` pinned to v10.3.0 by commit,
  with its cache off on the self-hosted runner.

## [1.0.0] - 2026-10-26

### Added

- Local MCP server over stdio for the Pocket Casts Up Next queue, wrapping
  the unofficial web-player API via `api-pocketcasts`. Tools: `get_up_next`,
  `list_subscriptions`, `list_episodes`, `list_new_releases`,
  `list_in_progress`, `add_to_up_next` (`next` or `last`),
  `remove_from_up_next` and `move_to_front` (emulated as remove + play-next;
  the API has no reorder call). Position 1 of the queue is the episode
  currently playing.
- `pocketcasts-mcp-auth`: logs in once and keeps only the refresh token and
  account email in the macOS Keychain (service `pocketcasts-mcp`); `--check`
  verifies the stored session, `--logout` removes it.
- `scripts/install-desktop-config.sh`: adds the server to Claude Desktop's
  config with a timestamped backup, refusing while the app is running.
- The server logs `pocketcasts-mcp <version>` to stderr at start-up, where
  the version is `git describe --tags --long --dirty --always` on the
  checkout (`REPO_VERSION` in the environment overrides it, `unknown` when
  git cannot answer); the install script logs the same line.
- Hermetic test suite (fakes for the keychain and the Pocket Casts API) and
  `tests/ci.sh`, the whole CI as one script.

[Unreleased]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.11...HEAD
[1.0.11]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.10...v1.0.11
[1.0.10]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.9...v1.0.10
[1.0.9]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.8...v1.0.9
[1.0.8]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.7...v1.0.8
[1.0.7]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.6...v1.0.7
[1.0.6]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.5...v1.0.6
[1.0.5]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.4...v1.0.5
[1.0.4]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.3...v1.0.4
[1.0.3]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.2...v1.0.3
[1.0.2]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/JJBalisan/pocketcasts-mcp/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/JJBalisan/pocketcasts-mcp/releases/tag/v1.0.0
