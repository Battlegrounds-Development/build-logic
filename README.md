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
| Build & test | `./gradlew build --continue` (compile, tests, checkstyle, plugin.yml validation, JaCoCo), failed-test annotations, plugin jar uploaded as an artifact on **every** run (PRs 7 days, `main` 14 days), then SonarCloud. Renders the build dashboard (below) | **Yes** — make this the required check. Sonar inside it is advisory unless `sonar-blocking: true` |
| Dependency security | Snyk (`high`+, `runtimeClasspath` only) and GitHub dependency review on PRs | No, unless `security-blocking: true` |
| Dependency graph | Dependency graph submission (push to `main` only) | No, unless `security-blocking: true` |
| CI dashboard | Combined overview of every check in its job summary (every run), and on same-repo PRs **one** sticky comment edited in place. Can never fail CI | No |

Sonar runs only when `SONAR_TOKEN` is present **and valid**: a preflight calls SonarCloud's `api/authentication/validate`, so an expired or revoked token shows as "⏭️ skipped (no valid SONAR_TOKEN)" with a fix hint instead of a scanner stack trace. It never runs on fork/Dependabot PRs (no secrets). Snyk is skipped without `SNYK_TOKEN`. Advisory failures show as warning annotations, in the job summary and as ⚠️ in the PR comment.

#### Dashboards: no log reading

Every check is rendered as Markdown in the run's **Summary** page, and the important parts are repeated in the PR comment. Where it shows up:

| Check | Job summary (run page) | Sticky PR comment |
|---|---|---|
| Overview | One table per job, plus the combined table in **CI dashboard** | One table, every check, ✅ / ⚠️ / ❌ / ⏭️ |
| Build failure | Failing Gradle task, `javac` errors linked to file:line, Gradle's "What went wrong" | Same, collapsible |
| Tests | Totals, per-class table (tests / failed / skipped / time), each failure with message, stack trace and a link to the failing line | Failures (collapsible) |
| Coverage | Line / branch / method / class, 15 lowest-covered packages; on PRs **coverage of the changed lines** and per changed file | Changed-file coverage (collapsible) |
| Checkstyle | Count by rule, top files, every violation linked to the line at this commit (warnings never fail the build) | Count by rule (collapsible) |
| plugin.yml | Name, version, api-version once `validatePluginYml` passes; its error if it fails | Row in the table |
| SonarCloud | Quality gate, new-code bugs / vulnerabilities / hotspots / smells / coverage / duplication, failed conditions, dashboard link | Row + gate summary |
| Dependency review (PRs) | Vulnerable / denied / mislicensed dependencies with severity and advisory links | Findings (collapsible) |
| Snyk | Severity, `package@version`, issue link, fixed-in, number of paths | Findings (collapsible) |
| Artifact | Jar name, size (and delta vs the latest release), SHA-256, download link, retention | Download link at the top |
| Dependency graph (`main`) | Submitted / failed with the fix hint | — |

The renderer is [`.github/scripts/bgs_report.py`](.github/scripts/bgs_report.py) (Python 3 standard library only). A reusable workflow runs in the **caller's** checkout, so each job downloads the script from `job.workflow_repository` at `job.workflow_sha`, which is the exact build-logic commit the caller's `@v2` resolved to. Workflow and script therefore never drift apart. If GitHub ever leaves those contexts empty, it falls back to `Battlegrounds-Development/build-logic@v2`. Missing reports render as "not run", and every reporting step is `continue-on-error`, so dashboards can never fail CI. Output is truncated well below GitHub's limits (1 MiB per summary, 65,536 characters per comment).

Try it locally from a Gradle project after `./gradlew build`:

```bash
GITHUB_STEP_SUMMARY=/tmp/summary.md python3 path/to/build-logic/.github/scripts/bgs_report.py build
```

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

- The auto-generated release notes are followed by a **Build report** section (version, commit, tests, coverage, jar SHA-256, attestation link). The same report goes into the job summary.

Inputs: `java-version`, `project-dir`, `publish` (false), `jar-glob` (`build/libs/*.jar`), `tag`, `dry-run` (testing).

#### Release-note categories

[`.github/release.yml`](.github/release.yml) sorts the auto-generated notes by PR label: Features, Fixes, Dependencies (Dependabot's `dependencies` label), CI / Build, Docs, then Other. GitHub reads this file only from **each repository's own** default branch. Unlike issue templates, it is not inherited from the org `.github` repo, so **copy it into every plugin repo** next to the workflow callers.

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
