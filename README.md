# build-logic

Shared CI/CD for Battlegrounds-Development Gradle plugins.

## Reusable workflows

Pin callers to the major tag (`@v1`). Breaking changes ship as `v2`.

### `ci.yml` — every PR and push to `main`

```yaml
# <plugin>/.github/workflows/ci.yml
name: CI
on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: write
  pull-requests: read
jobs:
  ci:
    uses: Battlegrounds-Development/build-logic/.github/workflows/ci.yml@v1
    secrets: inherit
```

| Job | What it does | Blocks? |
|---|---|---|
| Build & test | `./gradlew build` (compile, tests, checkstyle if applied, JaCoCo), coverage table in the job summary, snapshot jar artifact on `main` | **Yes** |
| SonarCloud | Analysis + PR decoration, project key `Battlegrounds-Development_<repo>` | No, unless `sonar-blocking: true` |
| Dependency security | Snyk (`high`+), GitHub dependency review on PRs, dependency graph submission on `main` | No, unless `security-blocking: true` |

Inputs: `java-version` (21), `project-dir` (`.`), `sonar`, `sonar-blocking`, `security`, `security-blocking`, `snapshot-retention-days` (14).

### `release.yml` — tags

```yaml
# <plugin>/.github/workflows/release.yml
name: Release
on:
  push:
    tags: ["v*"]
permissions:
  contents: write
  packages: write
jobs:
  release:
    uses: Battlegrounds-Development/build-logic/.github/workflows/release.yml@v1
    secrets: inherit
```

- `vX.Y.Z` → GitHub Release; `vX.Y.Z-rc.N` → pre-release.
- Gradle receives `-Pversion=<tag without v>`, so keep the dev version in `gradle.properties`, not `build.gradle`.
- `publish: true` also runs `./gradlew publish` (GitHub Packages) once the project defines a publication.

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
