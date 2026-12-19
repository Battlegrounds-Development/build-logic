# Versioning

> Status: **accepted 2026-12-19** (maintainer chose the recommended option for decisions A to D). The major-version guard is enforced by `release.yml` from build-logic v2.4.0.

## Where things stand (2026-12-19)

| Repo | Latest release | Unreleased commits on `main` | core-api it builds against | CHANGELOG.md says |
|---|---|---|---|---|
| core (BGSCore + core-api) | v1.0.0 | 3 | n/a (it *is* core-api 1.0.0) | 2.1.0 ⚠️ |
| perks | v1.3.0 | 3 | 1.0.0 | 1.2.1 ⚠️ |
| reputation | v1.2.0 | 5 | 1.0.0 | 1.1.2 ⚠️ |
| adventure | v1.3.0 | 4 | 1.0.0 | 2.0.1 ⚠️ |
| items | v1.2.0 | 3 | 1.0.0 | 1.1.2 ⚠️ |
| armor | v1.3.0 | 4 | 1.0.0 | 1.2.0 ⚠️ |
| bunker | v1.4.0 | 6 | 1.0.0 | 1.3.0 ⚠️ |
| slop (pilot) | v1.0.0 | 3 | none | none |

What is already right:

- **Every plugin and core is on major 1.** The Maven-era `v`/`v2.x` tags are under `archive/*` and play no part.
- **Versions come only from tags.** `vX.Y.Z` → release `X.Y.Z`; anything else → `X.Y.Z-N-g<sha>-SNAPSHOT` from `git describe`. No version lives in a file, so nothing can go stale in the build.
- `plugin.yml` gets the version injected (`version: '${version}'`), so the server shows the real version.
- Every plugin pins `me.remag501:core-api:1.0.0` and convention `2.3.0`, and calls the workflows at `@v2`.

What is wrong or confusing:

1. **CHANGELOG.md files have drifted.** All seven are behind or ahead of the real tags (core and adventure still show Maven-era 2.x numbers). GitHub Release notes are generated from PRs and are accurate; the hand-written files are not.
2. **A stray `core-api` version `2.2.0-rc.1` is on GitHub Packages** next to `1.0.0`, left over from the Maven era. Nothing uses it, but it's the "highest" version a tool or person would see.
3. **Every repo has unreleased work on `main`** (convention 2.3.0, PR title check, PlaceholderAPI 2.12.3). That's fine, but no rule says when to cut a release.
4. **Jar naming is inconsistent**: `slop-1.0.0.jar` vs `BGS<Name>-X.Y.Z.jar` everywhere else.
5. **Two version streams look alike.** build-logic (tooling) is on `v2.3.0`, while plugins are on `1.x`. They're unrelated, but a `2.x` next to plugin versions reads like misalignment.

## Strategy

### 1. Plugins: independent SemVer, one shared major

- Each plugin (and core) keeps its **own** `MAJOR.MINOR.PATCH`. Releasing perks doesn't force a bunker release.
- **The major is shared and means "compatible with core-api MAJOR"**. Today that's `1` everywhere. A plugin at `1.x` runs with any BGSCore `1.x`.
- A major bump happens **for the whole fleet at once**, only when core-api makes a breaking change or the server moves to a Minecraft version that breaks the API. Then core releases `2.0.0` and every plugin moves to `2.0.0` on its next release.
- Within the major, bump from the conventional-commit PR titles that are already checked:

  | Merged since last tag | Bump | Example |
  |---|---|---|
  | only `fix:`, `deps:`, `perf:` | patch | 1.3.0 → 1.3.1 |
  | any `feat:` | minor | 1.3.0 → 1.4.0 |
  | `feat!:` / `BREAKING CHANGE` | **not allowed in a plugin**: needs a fleet-wide major (above) | |
  | only `ci:`, `docs:`, `chore:`, `build:`, `test:` | no release needed | |

- Pre-releases stay `vX.Y.Z-rc.N` (not marked latest).

*Decision A (accepted)*: independent versions with a shared major. Lockstep was rejected because it forces empty releases.

### 2. core and core-api: one version

core-api is published from core's tag, so `BGSCore-1.4.0.jar` and `me.remag501:core-api:1.4.0` are always the same version. Plugins pin the **lowest** core-api version they need (`1.0.0` until they use something newer), and their release notes already state the BGSCore version they were built against.

### 3. build-logic: its own stream, clearly labelled

build-logic is tooling, not a plugin, so its `v2.x` stays independent: callers pin `@v2`, and the convention plugin version matches the tag. To stop it reading like plugin misalignment, its README and the fleet report label it "tooling version". (Renumbering it to 1.x would break every `@v2` caller for no gain.)

*Decision B (accepted)*: build-logic keeps its own `v2` stream.

### 4. Enforcement (small, in `release.yml`)

`release.yml` has a `major` input (default `"1"`; build-logic itself passes `"2"`):

- fails a release whose major isn't the configured one (default `1`) with a clear message;
- picks "latest" only among tags on that major.

*Decision C (accepted)*: the guard is on. A check that the `core-api` pin has the same major as the tag was left out for now; revisit when core-api 2.0 is planned.

When the fleet moves to a new major, set `major: "2"` in every caller's `release.yml` in the same PRs that bump the core-api pin.

### 5. Changelogs

*Decision D (accepted)*: CHANGELOG.md in each repo is a short pointer to GitHub Releases. Release notes are generated from PR titles and labels, which the PR title check keeps accurate. Maven-era history stays in each repo's git history.

### 6. When to release

- Cut a release whenever `main` has a `feat:` or `fix:` that should reach the server. `ci:`/`docs:`/`build:`-only changes wait for the next real release.
- Optional: a weekly "unreleased changes" line in the fleet report (it already lists commits since the last tag) so nothing sits unreleased by accident.

## Clean-up done with this decision

| Item | Action | Where |
|---|---|---|
| `core-api 2.2.0-rc.1` on GitHub Packages | delete that package version | done |
| CHANGELOG.md drift | pointer to Releases | PR per repo |
| `slop-1.0.0.jar` name | `base.archivesName = "BGSSlop"` | slop PR |
| Guard | `release.yml` `major` input, build-logic v2.4.0 | this PR |
