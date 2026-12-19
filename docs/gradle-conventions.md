# BGS Gradle conventions

build-logic publishes, with every release `vX.Y.Z`, to GitHub Packages:

| Artifact | Coordinates | Use |
|---|---|---|
| Paper plugin conventions | plugin id `me.remag501.bgs.paper-plugin` | Paper server plugins |
| Library conventions | plugin id `me.remag501.bgs.java-library` | Published libraries (core-api) |
| Version catalog | `me.remag501.bgs:catalog` | `libs.*` aliases (`gradle/libs.versions.toml`) |

Plugin versions and catalog versions always match the build-logic release.

## What the plugins do

`me.remag501.bgs.paper-plugin`:
- Java 21 toolchain, UTF-8, `--release 21`, reproducible jars.
- Repositories: Maven Central, PaperMC, and BGS GitHub Packages. The last is limited to `me.remag501*` groups, so it's only contacted for BGS artifacts.
- `compileOnly` + `testImplementation` on the pinned `paper-api` (1.21.8).
- JUnit 5 (BOM plus the launcher Gradle 9 needs), JaCoCo XML/HTML after `test`.
- Checkstyle, using `config/checkstyle/checkstyle.xml` when the project has one, otherwise the shared BGS rules.
- Expands `${version}` in `plugin.yml` / `paper-plugin.yml`.
- `validatePluginYml` (part of `check`) fails the build when `plugin.yml` lacks `name`/`version`/`main`/`api-version`, when the version wasn't expanded, or when `main` doesn't point to a compiled class.

`me.remag501.bgs.java-library` adds the same base conventions, plus:
- `java-library` with `paper-api` as `compileOnlyApi`.
- Sources and javadoc jars.
- A `maven` publication to `https://maven.pkg.github.com/<this repo>`.

## Consuming them

`settings.gradle`:

```groovy
pluginManagement {
    repositories {
        maven {
            url = uri("https://maven.pkg.github.com/Battlegrounds-Development/build-logic")
            credentials {
                username = providers.environmentVariable("GITHUB_ACTOR").orElse(providers.gradleProperty("gpr.user")).getOrElse("bgs")
                password = providers.environmentVariable("GITHUB_TOKEN").orElse(providers.gradleProperty("gpr.key")).getOrNull()
            }
        }
        gradlePluginPortal()
    }
}

rootProject.name = "my-plugin"
```

`build.gradle`:

```groovy
plugins {
    id "me.remag501.bgs.paper-plugin" version "2.0.0"
}

group = "me.remag501"

dependencies {
    // compileOnly "me.remag501:core-api:2.1.0"   // BGS dependencies resolve from GitHub Packages
}
```

`gradle.properties` (no `version`; see Versioning):

```properties
org.gradle.caching=true
org.gradle.configuration-cache=true
```

`src/main/resources/plugin.yml` uses `version: '${version}'`.

## Versioning

Git tags are the **only** place a version lives. There's nothing to bump in files.

| Build | Version | Example |
|---|---|---|
| Release (tag `v1.2.0` → `release.yml`) | from the tag via `-Pversion` | `1.2.0`, `1.3.0-rc.1` |
| Local or CI build exactly on a tag | the tag | `1.2.0` |
| Any other commit | `git describe` + `-SNAPSHOT` | `1.2.0-3-gabc1234-SNAPSHOT` (3 commits after v1.2.0) |
| No release tag yet | short sha | `0.0.0-gabc1234-SNAPSHOT` |

Rules: SemVer, `vMAJOR.MINOR.PATCH`, with release candidates as `-rc.N`. Bump MINOR for features, PATCH for fixes, and MAJOR only for breaking API changes (core-api).

## Credentials

GitHub Packages requires a token even for public packages.

- **CI:** the reusable workflows export `GITHUB_ACTOR` / `GITHUB_TOKEN`. The caller must grant `packages: read`.
- **Locally:** create a classic PAT with `read:packages` (or use `gh auth token` if your gh login has that scope) and add it to `~/.gradle/gradle.properties`, never to the repo:

  ```properties
  gpr.user=<your GitHub username>
  gpr.key=<token>
  ```

  Or run builds with `GITHUB_TOKEN=$(gh auth token) ./gradlew build`.

## Changing a version

Edit `gradle/libs.versions.toml`, open a PR (self-test builds the fixtures against the change), merge, tag `vX.Y.Z`. Consumers then bump the plugin version, which Dependabot proposes.
