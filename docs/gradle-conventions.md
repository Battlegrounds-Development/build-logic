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
- `testImplementation` on MockBukkit (`org.mockbukkit.mockbukkit:mockbukkit-v1.21`, pinned to the last release built for Paper 1.21.8). Opt out with `bgs.mockbukkit=false` in `gradle.properties`. See [Writing tests](#writing-tests).
- JUnit 5 (BOM plus the launcher Gradle 9 needs), JaCoCo XML/HTML after `test`.
- Checkstyle, using `config/checkstyle/checkstyle.xml` when the project has one, otherwise the shared BGS rules.
- Expands `${version}` in `plugin.yml` / `paper-plugin.yml`.
- `validatePluginYml` (part of `check`) fails the build when `plugin.yml` lacks `name`/`version`/`main`/`api-version`, when the version wasn't expanded, or when `main` doesn't point to a compiled class.

`me.remag501.bgs.java-library` adds the same base conventions, plus:
- `java-library` with `paper-api` as `compileOnlyApi`.
- Sources and javadoc jars.
- A `maven` publication to `https://maven.pkg.github.com/<this repo>`.

## Writing tests

Every plugin built with `me.remag501.bgs.paper-plugin` already has JUnit 5, `paper-api` and [MockBukkit](https://docs.mockbukkit.org/) on its test classpath. You don't need to add anything to `build.gradle`. Put tests in `src/test/java` and `./gradlew build` runs them.

### Plain unit tests

Logic that doesn't touch Bukkit (parsers, math, config mapping) only needs JUnit:

```java
class GreeterTest {
    @Test
    void greetsByName() {
        assertEquals("Hello from Sample", Greeter.greet("Sample"));
    }
}
```

### Plugin tests with MockBukkit

MockBukkit starts a fake Paper server in memory. It loads your real `plugin.yml` (with `${version}` already expanded), runs `onEnable`, and lets you add players, run commands, fire events and advance the scheduler.

```java
import org.mockbukkit.mockbukkit.MockBukkit;
import org.mockbukkit.mockbukkit.ServerMock;
import org.mockbukkit.mockbukkit.entity.PlayerMock;

class MyPluginTest {

    private ServerMock server;
    private MyPlugin plugin;

    @BeforeEach
    void setUp() {
        server = MockBukkit.mock();               // fake server
        plugin = MockBukkit.load(MyPlugin.class); // reads plugin.yml, calls onEnable
    }

    @AfterEach
    void tearDown() {
        MockBukkit.unmock();                      // always: resets the static Bukkit server
    }

    @Test
    void enables() {
        assertTrue(plugin.isEnabled());
    }

    @Test
    void commandReplies() {
        PlayerMock player = server.addPlayer();
        assertTrue(player.performCommand("greet"));
        assertEquals("Hello from MyPlugin", player.nextMessage());
    }
}
```

`test-fixtures/sample-plugin/src/test/java/me/remag501/sample/SamplePluginTest.java` is a working copy of this test. Self-test runs it on every build-logic PR.

Some things to watch for:

- **The main plugin class must not be `final`.** MockBukkit 4 loads plugins through a generated subclass. A `final` main class fails with `Cannot subclass ... final types`.
- **Plugins listed in `depend:` must be loaded first.** For example, BGSCore is a `compileOnly` API with no runtime plugin. You can load a stub with `MockBukkit.createMockPlugin("BGSCore")` before `MockBukkit.load(...)`, or test the classes behind the plugin directly. If `onEnable` needs real services from another plugin, test those classes with JUnit instead of loading the whole plugin.
- Use `player.nextMessage()` / `nextComponentMessage()` to read chat. `assertSaid` is deprecated for removal.
- `server.getScheduler().performTicks(n)` runs scheduled tasks. `server.getPluginManager().assertEventFired(...)` checks events.
- The MockBukkit version moves together with the Paper API pin and is never bumped by Dependabot. If you need MockBukkit somewhere it isn't wanted (for example a module without Bukkit), set `bgs.mockbukkit=false`.

### How coverage shows up in CI

`test` is always followed by `jacocoTestReport` (XML + HTML under `build/reports/jacoco/test/`). The `@v2` CI workflow picks those reports up automatically:

- **Build & test job summary.** It shows the test count and any failures, and overall line/branch coverage. On PRs it also shows coverage for each changed file and for the changed lines.
- **The sticky "BGS CI" PR comment** gives the same coverage figures in one line, plus a collapsible table of changed-file coverage.
- **SonarCloud** reads the same JaCoCo XML for overall and new-code coverage, shown in its PR decoration and on the project dashboard.
- Locally, open `build/reports/jacoco/test/html/index.html`.

Coverage is advisory (Sonar never blocks). Failing tests do fail `ci / Build & test`.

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
