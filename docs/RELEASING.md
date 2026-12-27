# Releasing

***English** · [Русский](ru/RELEASING.md) · [中文](zh/RELEASING.md)*

Versions and `CHANGELOG.md` are automated by
[release-please](https://github.com/googleapis/release-please). You never edit
the changelog by hand — write `fix:`/`feat:` conventional commits, and the rest
happens on merge to `main`.

## How it works

1. Every push to `main` runs the `release-please` workflow.
2. It collects `fix:`/`feat:` commits since the last release into a **release
   PR** titled `chore(main): release X.Y.Z`, updating `CHANGELOG.md`,
   `.github/.release-please-manifest.json` and the iPhone companion's
   `MARKETING_VERSION` in `app-ios/project.yml` and the version in
   `pyproject.toml` (`extra-files` entries in
   `.github/release-please-config.json`).
3. Merging that PR tags the commit (`vX.Y.Z`) and creates a GitHub Release —
   as a pre-release until the owner signs it (see the gate below).

The current version lives in `.github/.release-please-manifest.json` — not in
a `version.txt` in the repo root. Git tags are the source of truth.

The docs guard lets a release PR through by the content of its diff, not by
its branch name: a diff made only of `CHANGELOG.md`, the manifest, `app-ios/project.yml` and
`pyproject.toml` needs no documentation. A test checks that every
`extra-files` entry is in that list.

## Squash merges: the PR title IS the commit

With squash merge, `main` receives exactly one commit whose subject is the
**PR title**. If that title is not a conventional commit (`fix: …`,
`feat: …`), release-please does not see the work at all: no release PR, no
CHANGELOG entry, no version bump. This bit us four times in one day
(#83–#86 all merged as `Fix/<branch name>`), leaving a day of shipped
fixes invisible to the changelog.

Rules:

1. Edit the title in the merge dialog to conventional form before
   confirming the squash.
2. One PR with several user-visible changes: add extra plain
   `fix(scope): …` lines to the squash **body** (no `* ` bullets —
   bulleted lines are not parsed) — release-please registers each line
   as its own entry.
3. Already merged with a bad title: push a carrier commit whose message
   holds the missed conventional lines (an empty commit from a
   maintainer's machine, or a small real change through a PR).

## One-time setup: RELEASE_PLEASE_TOKEN

The release PR must be created by a **personal access token**, not the built-in
`GITHUB_TOKEN`. GitHub deliberately does not run CI on branches created by the
built-in token (loop protection), so the release PR would sit `BLOCKED` with no
required checks. A PAT makes the branch "human", and the required `lint` and
`pytest (src/)` run normally.

To set it up (repo owner, once):

1. Create a **fine-grained PAT** scoped to this repo with:
   - **Contents: Read and write** (tag + changelog commit)
   - **Pull requests: Read and write** (open the release PR)
2. Add it as a repository secret named **`RELEASE_PLEASE_TOKEN`**
   (Settings → Secrets and variables → Actions → New repository secret).

The workflow falls back to `GITHUB_TOKEN` when the secret is absent, so nothing
breaks meanwhile — the release PR just needs a manual "Approve and run" until
the PAT is in place.

## App bundle on every release

`release-app` builds `Charoite.dmg` (the installer for a first install),
`Charoite.app.zip` (what the installed app updates from) and a `.sha256` for
both — without a published checksum the in-app update refuses to install
what it downloaded. It builds them on a `macos-26` runner (the same SDK as
`swift-tests`: the live dictation draft needs SDK 26) and attaches them to
the release. The job ceiling is 90 minutes: notarization waits for Apple
twice, up to 35 minutes each (`scripts/notarize.sh`), and a bad day should
end with Apple's log, not with the runner cutting the job. Three triggers:

- `workflow_run` after the `release-please` workflow — the main path.
  release-please publishes releases with `GITHUB_TOKEN`, and GitHub's
  recursion guard means such events do NOT fire `release: published`
  in other workflows (v0.19.0 initially shipped without the bundle —
  that's how we learned). The job only proceeds when release-please
  **succeeded** (`completed` also arrives after a failed run).
- `release: published` — kept for human-created releases. With
  `RELEASE_PLEASE_TOKEN` (a PAT) in place, release-please's own releases
  fire it too, so one release produces two runs: `concurrency` serialises
  them and the second one sees all four uploaded release assets
  (`Charoite.dmg`, `Charoite.dmg.sha256`, `Charoite.app.zip`,
  `Charoite.app.zip.sha256`, each in state `uploaded` with positive size)
  and exits with `build=false`. `released` is listened to as well — a
  pre-release turned stable (by the signing script or by hand in the web UI)
  is re-checked by the gate below; after signing, a complete six-asset
  release (four build assets plus valid `.manifest` and `.manifest.sig`) is
  a short no-op run.
- `workflow_dispatch` with a `tag` input — manual rebuild and recovery for
  any release (see the v0.19.0 postmortem below). Manual runs hide the
  release as pre-release first (verifying the state change), remove any
  stale `.manifest`/`.manifest.sig` pair, and rebuild with `--clobber`; run
  manual recovery only when no concurrent `sign_release_manifest.py` is in
  flight. Historical releases that were never signed stay pre-release for
  good (nobody is affected, they are not latest).

Automatic runs (`workflow_run`, `release`) only perform an initial build
when **none** of the six macOS target files exist on the release (assets
belonging to other platforms are ignored). Four valid build files with no
signature files stay pre-release (`build=false`), and six present valid
files are skipped (`build=false`; CI only checks asset presence, state
`uploaded` and positive size — cryptographic verification belongs to the
app and `scripts/sign_release_manifest.py`). Partial uploads, invalid/
zero-size/non-`uploaded` entries, or a lone signature fragment fail
explicitly with a recovery hint instead of silently overwriting assets.
Before an automatic upload, `Attach` re-verifies that the release is still
pre-release with zero of the six target files, uploads without `--clobber`,
never deletes signatures, and verifies all four uploaded assets afterwards;
`gh` errors, invalid/dash-prefixed/control-character tags, or unreadable
responses fail closed.

The order inside the job is deliberate: the **first** step resolves which
tag needs an asset and whether one already exists — before anything is
built. `release-please` completes on every push to `main`, usually without
creating a release, so most chained runs must end in seconds at the
resolve step, not after a full macOS build. A chained run has no tag in its
event and takes the newest release, drafts excluded: a draft has a tag name
but no git tag, and checking it out would fail the run for as long as the
draft exists.

The build checks out `refs/tags/<tag>` — **the code of that release, not
the tip of `main`**. `make_app.sh` stamps the version from `git describe`,
which on a tag checkout is exactly the tag, so `CFBundleShortVersionString`
matches the release. A full checkout (`fetch-depth: 0`) is required for
`git describe` to see tags. The release job pins its actions by commit SHA
and restores no build cache: what it builds is signed and shipped to every
user, and a restored cache would be foreign artifacts in that delivery
(zizmor: cache-poisoning). A few extra minutes once per release are cheaper.

The embedded CPython that ships inside the bundle
(`scripts/build_embedded_python.sh`) is downloaded from
python-build-standalone with a pinned version and build tag, and its sha256
is verified against the release's published `SHA256SUMS` before unpacking —
a mismatch (including a poisoned local cache) fails the build instead of
shipping an unverified interpreter. The runtime packages are installed only
from `requirements-runtime.lock` with `--require-hashes`, and the build does
not upgrade pip from PyPI: the signed bundle holds exactly what the
repository records, transitive packages included. After changing the
dependencies in `pyproject.toml`, rebuild the lock with
`.venv/bin/python scripts/lock_runtime_deps.py` — `tests/test_runtime_lock.py`
fails while the lock lags behind `pyproject.toml`, before the release build
would fail with a bare "no hash".

Validation after changing any of this: download the asset, `ditto -x -k`,
`codesign -dv`, check `CFBundleShortVersionString` matches the tag.

## Signing and notarization

`release-app` signs and notarizes when — and only when — the secrets below
exist. Without them it builds ad-hoc exactly as before and prints a notice;
with the certificate but without notary secrets it prints a warning (a signed
but un-notarized bundle still trips Gatekeeper). Nothing turns red just
because the secrets are missing.

| Secret | What |
|---|---|
| `APPLE_DEVELOPER_ID_P12` | the *Developer ID Application* certificate with its private key, exported from Keychain Access as `.p12`, base64-encoded: `base64 -i developer-id.p12 \| pbcopy` |
| `APPLE_DEVELOPER_ID_P12_PASSWORD` | the password set on export |
| `APPLE_NOTARY_KEY_P8` | App Store Connect API key (`AuthKey_XXXXXXXXXX.p8`, Users and Access → Integrations → App Store Connect API → *Team keys*, role Developer is enough), base64-encoded |
| `APPLE_NOTARY_KEY_ID` | its Key ID |
| `APPLE_NOTARY_ISSUER_ID` | the Issuer ID shown on the same page |

Settings → Secrets and variables → Actions → New repository secret. The
certificate lands in a temporary keychain with a random password for the
duration of the run and is deleted in an `always()` step; the API key lives
in `$RUNNER_TEMP` and is removed the same way. The identity name («Developer
ID Application: <owner> (<team>)») is registered as a log mask and handed to
the build scripts through a file in `$RUNNER_TEMP` (`CHAROITE_SIGN_IDENTITY`
in their environment) — CI logs are public, and `spctl -vv` would otherwise
print the owner's name in them. It stays readable in the signature itself.

What the pipeline does with them (`app/make_app.sh`, `scripts/make_dmg.sh`,
`scripts/notarize.sh`):

1. every Mach-O inside the embedded python — found by header magic, not by
   file name or executable bit, so a `libfoo.so.1` with mode 644 is not
   missed — is signed one by one, libraries and wheel utilities first, then
   `bin/*`, with hardened runtime and a secure timestamp; the interpreter gets
   `app/Resources/entitlements/embedded-python.entitlements` (audio input,
   unsigned executable memory, library validation off). A single signing
   failure fails the build: an unsigned `.so` is a Gatekeeper rejection on
   the user's Mac, not a warning;
2. the bundle is signed with `app/Resources/entitlements/Charoite.entitlements`
   (audio input, calendars) and verified `--deep --strict`;
3. `Charoite.app.zip` is submitted with `notarytool submit --wait`, the ticket
   is stapled to the `.app`, and the zip is rebuilt from the stapled bundle
   (that zip is what the in-app updater installs — it must work offline);
4. `Charoite.dmg` is built, signed with a timestamp, notarized and stapled
   separately, then both `.sha256` files are recomputed — stapling changes
   the DMG, and the updater checks the published sums;
5. `spctl --assess` on the app and the DMG — the check Gatekeeper runs on
   the user's Mac.

A rejected notarization prints Apple's log: it names the file and the reason
(unsigned binary, no hardened runtime, no timestamp).

Why hardened runtime needs the python entitlements: notarization requires
hardened runtime on *every* executable in the bundle, and under it a child
process inherits nothing from the app — the daemon that reads the microphone
would get silence without a single error. Verified on a signed build:
`Contents/Resources/python/bin/python3` with `audio-input` records sound.
The first signed release still deserves a manual microphone check in the app.

The bundle must stay byte-for-byte what was notarized. The only thing that
used to write into it at runtime was the embedded python's `__pycache__`;
`AppDelegate.keepBundleSealed()` points `PYTHONPYCACHEPREFIX` at
`~/Library/Caches/ai.charoite.app/pycache` before the first child process
starts (regression test `BundleSealTests`). Check after any change that runs
python from the bundle: `codesign --verify --deep --strict` on an installed
copy that has been used — it must still pass.

Two things to know before adding the certificate:

- the owner name of the certificate is public — `codesign -dv` on the
  downloaded app shows «Developer ID Application: <name> (<team>)», and so do
  some system dialogs. An individual Apple Developer account puts a person's
  name there; an organization account puts the organization's;
- ad-hoc signed builds carry a designated requirement of `cdhash H"…"`, so
  every rebuild is a different app to macOS and permissions (microphone,
  system audio, calendar) are lost. Developer ID makes the requirement
  «identifier + team» — permissions survive updates.

Local builds behave the same: `app/make_app.sh` picks the Developer ID from
the login keychain if there is one, ad-hoc otherwise; `CHAROITE_SIGN_IDENTITY`
overrides the choice. A Developer ID build needs the network — every
signature fetches a timestamp from Apple; offline, build ad-hoc with
`CHAROITE_SIGN_IDENTITY=- app/make_app.sh`. The signing mode of each release
is appended to its release notes by the workflow — that is the line the
README refers to.

## Postmortem: the v0.19.0 double

Two defects met on one release:

1. v0.19.0 shipped without a bundle (the recursion-guard lesson above).
2. The first fix resolved the tag as `gh release list --limit 1` but built
   the **current `main`** — the checkout had no `ref`. By the time the fix
   itself was merged, `main` was already ahead of the `v0.19.0` tag, so a
   build of newer code was attached to the old tag. Users downloading
   "0.19.0" got a bundle whose code was newer than the release, with
   `Info.plist` claiming 0.19.0 all along — `git describe` on `main`
   still resolved to the last tag.

The invariant that fell out of this — *an asset is built from the code of
its own tag* — is now enforced by `tests/test_workflows.py`, and the
workflow checks out the tag explicitly.

**Re-uploading a correct 0.19.0 asset:** Actions → release-app →
Run workflow → `tag: v0.19.0`. The manual run rebuilds from the
`v0.19.0` tag and replaces the wrong asset (`--clobber`). Then validate
as above: the unzipped app must report `CFBundleShortVersionString`
0.19.0.

## Branch protection: what blocks a merge, and why

Required checks on `main` are **`lint`**, **`pytest (src/)`** and
**`pytest macOS (src/)`**. The layout
gate (`scripts/layout_map.py --check`) is a step of `pytest (src/)`, so it
blocks too; it runs even when pytest is red, so a broken test collection does
not hide its verdict. Advisory checks include `analyze`, the docs guard,
the PR-title check, the supply-chain jobs, the Swift and iOS builds
and the Android job. Mutation
testing runs asynchronously in `nightly.yml` (nightly and via manual dispatch)
so it does not block PR delivery. Two
deliberate choices behind that short list:

**Tests block merges now.** They did not before — required checks were
`lint` and `analyze`, so a red `pytest` merged without complaint. All 123
tests were advisory, including the guards that hold the privacy promises.

**`analyze` (CodeQL) is advisory, not required.** It runs on
`pull_request`, and GitHub creates no merge ref for a PR that conflicts
with `main` — so no `pull_request` workflow starts at all. The required
context then never arrives and the PR hangs forever on *"Expected —
Waiting for status to be reported"*, unfixable by re-running anything.
That was the whole story behind the "phantom checks" that used to be
cured by recreating the branch from `main`. `lint` and `pytest` also run
on `push`, so their contexts exist even on a conflicted PR. The same holds
for every job that runs on `pull_request` only —
the docs guard, the PR-title check, dependency review — so they stay
advisory as well; a red one is still read before merging.

**`strict` (require branches up to date) is off.** With four releases in
a day, every merge into `main` pushed every open PR into BEHIND, and
`required_linear_history` made the fix a rebase — new SHAs, all checks
re-run from scratch, fresh chance of conflict. It buys protection against
semantic conflicts, which nothing here implements anyway.

**`swift test (app)`, `build (app-ios)` and the Android job
(`test, lint, assemble`) stay advisory** while their workflows keep a
`paths:` filter. A required check that never starts on PRs which touch no
Swift or Kotlin would hang them exactly like `analyze` did.

## Manual acceptance before a release (screen and sound)

CI reproduces neither live devices nor the competition with a large local
model (20+ GB of weights on the full profile), so a release that changes the
live loop or the UI does not go out without a short manual check on a real
machine:

1. Start recording → 2 minutes of live speech in both channels → the feed
   runs, speaker labels are sensible, the timer ticks.
2. Ask one question aloud → the ⚡ hint arrives.
3. Stop → the minutes are assembled, the recording files are in place, the
   notification arrived.
4. `tail -40 <data>/logs/daemon.err.log` — no new errors and no
   `stt-health state=stalled`.

What exactly was checked goes as one line into the release PR description.
Changes that touch neither screen nor sound (docs, pipeline, scripts) need no
acceptance.

## Signing the update manifest (after every release)

The updater refuses any build whose manifest is not signed with the owner's
key — an anchor independent of GitHub: the checksum sits next to
the archive, and whoever could replace the archive could replace the checksum
too. The key never enters CI.

After a release is published (release-please + release-app), one command on
the owner's machine (`gh` ≥ 2.28 — the `--latest` flag; the GitHub token is
read from `~/.config/charoite/gh_token`). Set `EXPECTED_SHA256` to the
SHA-256 recorded when reviewing the exact release archive:

    .venv/bin/python scripts/sign_release_manifest.py vX.Y.Z --expected-sha256 "$EXPECTED_SHA256"

Without the private key the script refuses with exit code 2 and signs
nothing. `--file <path>` signs a local file instead (the signature lands next
to it as `.sig`, no `gh` involved, and no archive pin or app-anchor check).

Before reading the release state or changing it, the script requires a
64-hex archive pin and checks the signing key's public half against the unique,
valid raw ed25519 constant `manifestKeyBase64` in the tracked
`UpdateAuthenticity.swift`. Missing or invalid pins and mismatched keys cause
no remote changes. It then reads the release state and downloads
`Charoite.app.zip`. Its actual bytes must match the pin before unpacking,
codesign or signing; a mismatch leaves the release pre-release. Use the digest
from the reviewed archive, rather than trusting an unchecked checksum beside
the current release asset.

The script unpacks the archive and VERIFIES the bundle signature
(codesign --strict, team AR7PDJQNR4) — an archive swapped before signing is
refused, not signed; so is an archive whose
`Charoite.app` is a symlink (codesign would follow it and vouch for the link's
target, such as the installed app). `Info.plist` must contain a string
`CFBundleShortVersionString` exactly equal to the tag without its leading `v`;
a missing, malformed or different version is refused before signing. It then builds the
manifest `<version>  <sha256>` ITSELF (the signed file carries the version —
a bare hash allowed replaying an old honest triple under a new tag), signs
its raw bytes (raw ed25519 → base64) with
`~/.config/charoite/update_manifest_ed25519.pem`, verifies the actual signature
with that same app anchor (including if the key changed after preflight), attaches
`Charoite.app.zip.manifest` + `.manifest.sig` to the release and, as the last
step, clears the pre-release flag (`gh release edit --prerelease=false`, plus
`--latest` when the tag is not older than the current latest).

### The gate: an unsigned release is never latest (PR #375)

The updater asks `/releases/latest`, and GitHub never returns a pre-release
there. So a release stays pre-release until the owner has signed it — enforced
from two sides:

- **release-please** creates every release as a pre-release
  (`"prerelease": true` in `.github/release-please-config.json`) — no window
  at all. release-please's rule is `prerelease && (version suffix || major ==
  0)`: it works by itself on 0.x and stops at 1.0.0; the tripwire test
  `test_release_gate_tripwire_pre_major_versions_only` fails on the first
  version ≥ 1.0 so that this is decided deliberately (the CI gate remains,
  with a window equal to Actions latency) rather than lost silently.
- **release-app** (CI) backs everything else. At the start of a run any
  stable release missing either a complete four-asset build set or a valid
  `.manifest`/`.manifest.sig` pair (each `uploaded` with positive size) is
  turned back into a pre-release and verified; the trigger also listens to
  `released` to catch a flag cleared in the web UI. Automatic runs never
  overwrite existing assets or delete signatures; explicit `workflow_dispatch`
  rebuilds hide the release first, remove the stale `.manifest`/`.manifest.sig`
  pair, upload all four files with `--clobber`, and verify all four assets
  (run only without concurrent signing). CI does not upload `.manifest`:
  unsigned, it is useless to the app.
- **The signing script** acts on the release state. Pre-release and unsigned
  — the normal path. Stable and signed — a re-sign: the release is hidden as
  pre-release while the pair is replaced (two uploads are not atomic; in
  between the updater would see a manifest with a foreign signature). Stable
  and NOT signed — the gate failed: the script still signs (users are blocked
  anyway) but shouts to stderr and exits with code 3 — find out where the
  release came from. `--latest` is set only when the tag is not older than
  the current latest and carries no version suffix: signing a historical
  v0.57.0 after v0.58.0 must not roll `/releases/latest` back, and
  v0.58.0-rc.1 must not overtake v0.58.0.

Until the owner signs, users stay on the previous release; if the signature
upload or the flag change fails, the release stays pre-release and the script
prints the command to retry with the same `--expected-sha256` pin. A manual `gh release edit --latest` around the
script is exactly what the gate protects against: don't (CI restores
pre-release on the next event, but the window until then is yours).

A lost private key stalls updates for everyone: the owner generates a new
pair, the public half goes into `UpdateAuthenticity.swift` (constant
`manifestKeyBase64`), and a new release is published.
