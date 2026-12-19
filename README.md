# build-logic

Shared CI/CD for Battlegrounds-Development Gradle plugins.

## Reusable workflows

Pin callers to the major tag (`@v2`). Breaking changes ship as a new major.

> **v1 → v2:** callers must grant more permissions (below). v2 also resolves BGS artifacts from
> GitHub Packages, so every Gradle invocation gets `GITHUB_TOKEN`/`GITHUB_ACTOR` in its environment.

### `ci.yml` — every PR and push to `main`

```yaml
# <plugin>/.github/workflows/ci.yml
name: CI
on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: write       # dependency graph submission on main
  packages: read        # resolve BGS artifacts from GitHub Packages
  pull-requests: write  # sticky CI summary comment
  checks: write         # test result annotations
jobs:
  ci:
    uses: Battlegrounds-Development/build-logic/.github/workflows/ci.yml@v2
    secrets: inherit
```

| Job | What it does | Blocks? |
|---|---|---|
| Build & test | `./gradlew build` (compile, tests, checkstyle if applied, JaCoCo), failed-test annotations, coverage + test tables in the job summary, plugin jar uploaded as an artifact on **every** run (PRs 7 days, `main` 14 days), then SonarCloud | **Yes** — make this the required check. Sonar inside it is advisory unless `sonar-blocking: true` |
| Dependency security | Snyk (`high`+, `runtimeClasspath` only) and GitHub dependency review on PRs | No, unless `security-blocking: true` |
| Dependency graph | Dependency graph submission (push to `main` only) | No, unless `security-blocking: true` |
| PR summary | One sticky comment per PR (updated in place): build result, test counts, line coverage, jar download link, Sonar / dependency review / Snyk status. Same-repo PRs only; can never fail CI | No |

Sonar runs only when `SONAR_TOKEN` is available (not on fork/Dependabot PRs) and then checks out full history; otherwise a shallow clone is used. Snyk is skipped without `SNYK_TOKEN`. Advisory failures show as warning annotations, in the job summary and as ⚠️ in the PR comment.

Inputs: `java-version` (21), `project-dir` (`.`), `jar-glob` (`build/libs/*.jar`), `sonar`, `sonar-blocking`, `security`, `security-blocking`, `snapshot-retention-days` (14), `pr-retention-days` (7).

### `release.yml` — tags

```yaml
# <plugin>/.github/workflows/release.yml
name: Release
on:
  push:
    tags: ["v*"]
permissions:
  contents: write       # GitHub Release
  packages: write       # resolve from / publish to GitHub Packages
  id-token: write       # build provenance attestation
  attestations: write
jobs:
  release:
    uses: Battlegrounds-Development/build-logic/.github/workflows/release.yml@v2
    secrets: inherit
```

- `vX.Y.Z` → GitHub Release; `vX.Y.Z-rc.N` → pre-release.
- Gradle receives `-Pversion=<tag without v>`, so keep the dev version in `gradle.properties`, not `build.gradle`.
- Order: build → **draft** release with the jars → provenance attestation (`gh attestation verify <jar> -R <owner>/<repo>`) → `./gradlew publish` (if `publish: true`) → un-draft. If anything fails after the draft is created, the draft is deleted (the tag stays) so no public release exists without its package; fix and re-run.
- Only the highest final `vX.Y.Z` tag in the repo is marked **Latest**; patching an older line or an RC never steals it.

Inputs: `java-version`, `project-dir`, `publish` (false), `jar-glob` (`build/libs/*.jar`), `tag`, `dry-run` (testing).

## Plugin build requirements

- Gradle wrapper committed and executable (`git update-index --chmod=+x gradlew`).
- `version` in `gradle.properties`.
- On Gradle 9+: `testRuntimeOnly "org.junit.platform:junit-platform-launcher"`.

## Quality gates (SonarCloud)

Sonar is advisory until a repo has meaningful tests. Gate on **new code** (New Code definition = reference branch `main`), so legacy code with no tests never fails a PR. When a repo is ready, set `sonar-blocking: true` and make the check required in its ruleset.

## Testing changes to this repo

`self-test.yml` runs actionlint and both reusable workflows against `test-fixtures/sample-plugin` on every PR.

Locally (needs Docker; on Apple Silicon use arm64 — amd64 emulation breaks `setup-java`):

```bash
actionlint
act push -W .github/workflows/self-test.yml -P ubuntu-latest=catthehacker/ubuntu:act-latest --container-architecture linux/arm64 -s GITHUB_TOKEN="$(gh auth token)"
```

## Releasing build-logic

Merge to `main`, then tag and move the major tag:

```bash
git tag v1.0.0 && git tag -f v1 && git push origin v1.0.0 && git push -f origin v1
```
