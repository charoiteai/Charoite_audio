# Contributing to Charoite

***English** · [Русский](docs/ru/CONTRIBUTING.md) · [中文](docs/zh/CONTRIBUTING.md)*

Thanks for your interest! Charoite is a fully local meeting assistant —
contributions that keep it local-first are very welcome.

How the project is maintained day to day — the AI-maintainer pipeline,
review gates, and who answers for what — is documented in
[MAINTENANCE.md](MAINTENANCE.md).

## Ground rules

- **Local-first is non-negotiable.** No cloud calls, no telemetry, no
  accounts. The only network targets are localhost (Ollama or
  `mlx_lm.server`, the optional STT stream server and memory companion) — the
  opt-in cloud layer
  (the Claude CLI and the cloud chat engine) is the exception, stays off by
  default, and every exit that can carry meeting data asks `src/privacy.py`.
  The two requests that are not the cloud layer — the version check and
  model downloads — are named in [PRIVACY.md](PRIVACY.md); a new one needs
  its line there.
- **Russian first, three interface languages.** The app speaks Russian,
  English and Chinese: the language is `sufler.language`, and each UI string
  is written where it is used, as a triple — `L.t(ru, en, zh)` takes all
  three. Meeting documents (hints, minutes, graph values) follow the same
  key — Russian, English or Chinese; STT is strongest in Russian (GigaAM),
  English goes through Parakeet or Whisper, Chinese through SenseVoice or
  Whisper. Identifiers are English;
  comments and commit messages in this repository are mostly Russian, and
  English is just as welcome.
- **A test must be able to fail.** Not "covers the lines" — fails when the
  behaviour breaks. Check it by hand: put the defect back and make sure the
  test turns red. Coverage does not catch this: a test with no assertion at
  all covers the code fully and stays green, while the green check reads as
  proof the place is guarded. The crude cases are caught by
  `scripts/check_test_assertions.py` (CI and pre-commit): a test with no
  `assert`/`pytest.raises`/`raise ...Error`, and assertions placed after a
  `return`, where execution never arrives. The subtle ones — a tautology, a
  mock that replaced the very logic under test — no static check will find;
  only a restored defect will.
- **When in doubt about a test, break the code.**
  `CHAROITE_ROOT=$PWD scripts/mutate_check.py --range main...HEAD` puts
  defects back into the changed lines and demands that the tests go red. The
  mutator names its data root like every other entry point: the meeting lock
  it yields to and its own `logs/mutation.lock` live there. In a plain clone
  the clone is the data root; if your data lives elsewhere (the app's data
  folder), name that folder instead, or the lock misses the night. Without
  `CHAROITE_ROOT` it refuses with code 5 and the recipe. A surviving mutant is a
  behaviour change nobody noticed: either the test for that place exists but
  holds nothing, or there is no test at all. Only lines from the diff are
  mutated — a whole-file pass means thousands of mutants and hours instead of
  minutes. The mutation lands in a separate copy of the repository — a local
  clone checked out at the head of the range — so test subprocesses see the
  same broken code the imports do. The range is resolved to commit hashes once,
  before the plan, and the copy never writes to the source repository: a
  `git worktree` registry lives in the shared `.git`, and parallel runs broke
  each other's `add` and `remove`. Each mutant is judged by the tests
  that reach its module: `import X`, a subprocess running `X.py`, or a load
  by path (`spec_from_file_location("X", …)`, the `_load("X")` helper). A
  module no test reaches that way is judged by the whole suite — slow in CI,
  and locally the baseline may not fit the time limit, so the run refuses.
  An equivalent mutant (a threshold
  that both code and test read from one constant) need not be fixed — but is
  worth a look: on 20.08 one such survivor revealed that behaviour exactly at
  the threshold was tested by nobody.
  A mutant whose text does not parse back into the mutated tree is reported
  as NOT APPLIED with its reason, never as killed. Changed lines with nothing
  to mutate end with `unmutable` (code 8) and print the plan counters — files,
  lines, module constants, AST nodes, unreadable files; an empty range stays
  `nothing` (code 6).
  `--budget-s N` caps the whole run, counted from start: before each baseline
  suite the run needs 4 × `--timeout` left, before each mutant the measured
  duration of its suite, and no run may start whose ceiling would overshoot the
  budget by more than 4 × `--timeout`. A baseline suite's ceiling is
  8 × `--timeout`; a mutant's is 4 × `--timeout` but never below twice its
  suite's baseline. A baseline suite that does not finish within its ceiling,
  with no suite failing, stops the run with "база не уложилась в потолок"
  ("baseline did not fit its ceiling", code 2, no mutant judged) — catch up
  locally with `--only-critical` and a larger `--timeout`; a mutant that hits
  its ceiling counts as killed and is printed as "убит (потолок N с)";
  `--resume` judges such a mutant again. Short of it, the run stops with the
  tool's own line
  `прервано: бюджет` ("interrupted: budget"; `--force` does not lift it) and
  ends as `partial`, or as `unjudged` (code 9) when not a single mutant of a
  non-empty plan was judged — in CI that one is red. `--report` is rewritten
  after every mutant, so a job killed at its ceiling still leaves what was
  checked.
  Only product code is mutated: `src/` and the scripts the product launches
  (`layout_map.mutation_area` over the head revision); benchmarks, tooling and
  `tests/` are not. The plan is sampled with `--max` (default 60, `all` — the
  whole plan): every mutant in a critical zone, the rest filling the sample up
  to `--max` but never below 15, round-robin across files within a layer, and within a file by the hash of the
  mutant's identity (path, function, description, canonical node text — no line
  number). Editing a test or shifting lines does not change the sample.
  PRs use `--only-critical` to keep every critical mutant before sharding.
  Local runs and the nightly job use the mixed sample by default. The sample is the plan: what it leaves out is
  policy, not "not everything was checked".
  Critical zones are `mutation_critical` in `docs/design/layout.json` (a module,
  a script path or `module::function`): sound written to disk or lost, data
  leaving the machine, owner data written or deleted. The list is the union of
  the range's base and head. A `module::function` entry also covers what that
  function reaches by a name mention in the same module — a call, a value, a
  decorator or a default, a class (defined in the function, in an enclosing
  function, in the enclosing class or at module level) with all of its methods
  and the methods of its bases named in the module, a module-level variable
  (everything mentioned in the values assigned to it) — and the same again from
  there. Shadowing is not resolved: an extra name in the zone is the price, a
  missed one is a defect. Annotations (of parameters, of the return value,
  `AnnAssign`) are not a mention. `self.X` pulls only the method `X` of the
  nearest class and its bases, not all of its methods. A function defined more
  than once under one name (`if`/`else`, `try`/`except ImportError`,
  `@x.setter`) pulls in what every definition mentions. Nested definitions were
  already covered. Extracting the body into a helper (the irreversible call, or
  only the condition that decides it; private or not) does not leave the zone,
  and the helper is not added to the list: the closure is read off the tree
  being mutated. One step into another module: a product symbol that the door
  module imports (`from x import y`, `as`, relative, `import x` with `x.y`) and
  its closure mentions becomes the entry `x::y` at the same revision, unless
  `x` (or `x::y`) is listed in `mutation_not_critical` in both the base and the
  head of the range (a single revision without a left end has no such list). A
  module-level `x` there does not stop the step from a `module::function` door
  when `x` itself has `x::…` entries in `mutation_critical` (decided per
  function); from a whole-file door it always does. It does not go further
  across modules, nor follow
  `from x import *`, re-exports, `getattr` on a string, `globals()`, a registry
  filled at runtime, or an attribute of a value whose class is unknown
  (`hub.drop(...)`).
  A module in the area that imports a network library or the `safe_write` door
  must be listed in `mutation_critical` or in `mutation_not_critical` with a
  reason — `layout_map --check` guards it. A survivor in a critical zone is red;
  outside them it is green and listed.
  On PRs the critical sample is split across four shards: `--shard K/N` keeps every N-th
  mutant of the sample (`i % N == K-1`), and each shard writes its facts
  `<report>.json` beside the report (format version, `K`, `N`, `M` — its
  mutants, `P` — the sample, `full` — the whole plan, judged and not applied,
  survivors with their zone, the run key). A separate verdict job merges them
  with `--merge-shards DIR`; its table lives in the `merge_shards` docstring,
  and the outcome comes from the same judge `verdict_code` as a single run. In
  short: red when the files do not cover the sample (one per shard, keys 1..N,
  ΣM = P, one sample, zones and revisions, readable format), when a mutant in a
  critical zone survived or the check itself broke, or when the sample was not
  judged in full (unjudged critical mutants are named separately and are caught
  up before the merge with `--only-critical`); at `P = 0` the note "nothing to mutate" or the blind-spot
  warning, both green.
  Every run writes a journal of judged mutants `logs/mutation_run-<key>-<k>.jsonl`
  under the data root and prints the key; `--resume <key>` judges only those not
  in it (a foreign key or an expired journal is refused with its reason).
  Locally `--jobs N` (1–4) splits the sample the same way on one machine: the
  parent starts N ordinary mutators with `--shard k/N` and the same `--max` on
  the range resolved to hashes once and judges them with `merge_shards`, codes
  0/1. Parallel runs are allowed: the mutation lock is shared, and four shares on
  one `.git` found the same survivors 3.3× faster (193 s → 59 s).
  With `--jobs` greater than one, SIGINT or SIGTERM stops the workers.
  The parent prints the signal and exits with 130 or 143, respectively.
  With `--report`, it also saves the confirmed count, the remaining count,
  known survivors and the resume key when available. If the workers have
  yet to publish a consistent plan, the report marks progress as unknown.
  To resume, keep the original journals and pass `--resume <key>`.
- **Decisions live in pure functions, loops only apply them.** The live
  contour (`stt_loop`, the heartbeat loop) is a closure inside
  `daemon.main()` — no unit test reaches it, and a mutation run on 21.08 put
  a number on that: 53 of 53 mutants in `daemon.py` survived while the
  policies already extracted to `src/stt_runtime.py` killed 14 of 15. So
  every threshold, hysteresis and branch choice of the live contour is a
  named function in `stt_runtime` with an invariant in
  `tests/test_stt_runtime.py` (`progress_throttled`, `lag_transition`,
  `diarization_plan`, `live_input_young_enough`, …); the loop calls it and
  does nothing else. Boundary tests take a non-zero `last`: with zero,
  `now - last` and `now + last` are indistinguishable — the mutator showed it.
- **Tests run sealed.** Autouse fixtures in `tests/conftest.py` give every
  test a temporary data root, so no run touches the owner's live data, and
  close the network: a request fails the test with `pytest.fail` (which an
  `except Exception` around the call cannot swallow). "Ollama is down" is
  the default answer of that guard, not a stubbed method; a test that needs
  models declares `@pytest.mark.ollama_отвечает("model", …)`, and a test that
  truly needs a socket asks for `сеть_разрешена`. A crash in a background
  thread fails the run (`filterwarnings` in `pyproject.toml`), and each test
  has a 120-second ceiling. The ceilings assume ordinary cores: on macOS the
  full suite under `taskpolicy -c background` ran 7–13 times longer and turned
  red on timeouts, not defects (`-c maintenance` and `-b` slow a CPU probe 5–6
  times), so under any of the three the harness refuses the run before
  collection with exit code 17 (`EXIT_BACKGROUND_QOS`), and
  `scripts/mutate_check.py` and `scripts/preflight.sh` refuse to start the same
  way. preflight asks again before every heavy step and ends a refusal
  with the last line `отказ — фоновый режим процесса` ("refused — background
  process mode"); the mutator does not count a run that failed while the
  process got throttled.
- **No pattern blacklists.** Classification decisions go through the
  local model, not through hardcoded word lists — patterns rot, models
  understand context.

## Workflow

1. Fork, branch from `main`: `feat/…`, `fix/…`, `docs/…`.
2. Conventional commits (`feat(app): …`, `fix(daemon): …`).
3. Before review, `scripts/preflight.sh` (see the last section): ruff, the
   layout guard, privacy markers, the full pytest set, Swift when `app/` is
   touched, the mutation check on the changed lines. For app changes that
   means `swift build` clean and `swift test --filter '^CharoiteAppTests\.'`
   green (live probes run only by hand); the config-write tests need a
   python with PyYAML — `.venv` of the repo or `python3` in PATH
   (preflight puts its python first); run `scripts/memory_bench.py` if you touch search
   or prompts.
4. **Update docs in the same PR** — CI blocks a PR that changes code
   (`src/`, `scripts/`, `app/`, `app-ios/`, `app-android/`) and leaves the
   documentation untouched: `docs/`, `README.md` (root or of those folders),
   `PRIVACY.md`, `SECURITY.md`, `ROADMAP.md` or `CONTRIBUTING.md`.
   `CHANGELOG.md` does not count — release-please owns it. Label
   `skip-docs` for purely technical changes; dependency bumps
   (`libs.versions.toml`, the Gradle wrapper, `Package.resolved`) are exempt
   by themselves.
5. The PR title is a conventional commit — with squash merge it becomes the
   commit on `main` ([RELEASING](docs/RELEASING.md)). PR description (the
   template asks for it): the intent, the invariants that must not break,
   the area of impact, and how it was checked — for screen or sound, what
   you looked at and listened to on a real device.

### What CI checks

| When | What |
|---|---|
| every push and PR | `lint`: ruff, byte-compile, "a test must be able to fail", shellcheck, semgrep, mypy (advisory), example config keys · `pytest (src/)`: the full python suite in four processes (`-n 4 --dist loadgroup`), then the layout gate · `pytest macOS (src/)`: the same suite on macOS, the product platform (`-n 3`), in parallel |
| pushes to `main` and every PR | CodeQL (`analyze`, also weekly) · supply chain: zizmor on the workflows and the public-format de-identification check |
| every PR only | critical mutations of changed lines in four shards (`mutation (changed lines)`) and their verdict (`mutation verdict`) · docs guard · conventional PR title · dependency review (high severity fails) |
| when `app/`, `app-ios/` or `app-android/` change | Swift app build and deterministic tests with SwiftLint, iOS build · Android unit tests, lint and debug build |
| nightly | the same python and Swift tests on macOS plus **iOS tests in the simulator** · mixed mutation sample over the last 48 hours of changes on the default branch (Linux, `mutation-nightly` artifact) |

Only `lint` and `pytest (src/)` block a merge; why the rest is advisory is in
[RELEASING](docs/RELEASING.md), "Branch protection". A red advisory check is
still read before merging.

Lint rules live in one place, `[tool.ruff.lint]` of the root `pyproject.toml`;
CI, pre-commit and `scripts/preflight.sh` call `ruff check <paths>` without flags, and
a test keeps it that way. Besides errors (`E9`, `F`), a broad `except Exception` or
`except BaseException` that swallows the error (no `raise` in the handler) is gated:
narrow the class, or mark it `# noqa: BLE001 — <reason>`; a bare `except:` is not
allowed. Preflight runs the ruff version pinned in CI (from the venv when it matches,
otherwise via pipx or uvx); if that engine cannot start, the step is reported as
skipped, not as failed.

iOS tests live in the nightly run on purpose: the simulator takes a while
to boot, and keeping that in the fast PR check would teach everyone to wait.
At night there is time.

The scenarios tap Russian labels while the runner lives in an English locale,
so UI tests launch the app with `-ui.language ru` — the same key a person uses
to pick the language in settings. Not by changing the simulator's locale: this
way the test checks the app rather than the runner image, and stays honest on a
machine with any language. Unit tests compare against `L.t` instead of Russian
literals: the test is about behaviour, not about the interface language.

### The layout guard

`docs/design/layout.json` is the single source of truth for how `src/` is laid
out: which layer a module belongs to, which import edges point the wrong way,
which files are entry points, and which modules may derive the data root
themselves. `docs/design/layout.md` is a generated map of the same facts — it is
never edited by hand.

The bottom of the stack is split in two. **base** holds pure helpers that know
nothing about the machine they run on (`frontmatter`, `redirects`, `safe_write`,
`model_seam`, `exit_codes`, `media_meta`, `vocabulary`, `file_locks`,
`task_line`); **runtime** holds the application's environment — data and code
roots, config, the live gate, privacy, the interpreter recipe (`charoite_paths`,
`config_loader`, `live_gate`, `privacy`, `deps`). The runtime layer is not
named in the guard: it is whichever layer holds the roots canon
(`src/charoite_paths.py`). The **graph** layer may import only base, so the
graph search can be installed without the app; `graphs`, the door that
assembles the cache directory and the night window from the environment, lives
in **meeting**. llm, cloud and audio see base and runtime; meeting and app see
everything below them.

**The environment gate.** A module of a layer that `allowed` does not give the
runtime layer (today: base and graph) has no edge into runtime — `allowed_edges`
cannot excuse one — and none of the environment shapes of `ROOT_SHAPES` with
scope `layer`: any environment access (`os.environ`, `getenv`, `expandvars`,
`tempfile` without `dir=`, which reads `TMPDIR`), `Path.home()` / `expanduser`,
`__file__` (and `__spec__`, `inspect.getfile`), any touch of `sys.path` at
import (`site.addsitedir` included), a dynamic import. A name is resolved
through the module's imports (`import sys as s`, `from importlib import
import_module as im`), and any mention counts, not only a call
(`loader = importlib.import_module`); `tempfile` is judged at the call. Matching
by name segment is conservative on purpose: a namesake such as `self.home` is a
reason to rename. `root_exemptions` cannot excuse these shapes — the artifact is
rejected at load — and runtime reached through a neighbour (graph → an
`allowed_edges` debt → runtime) is as red as a direct edge. The tables of this
grammar are pinned by an approved copy in `tests/test_import_boundaries.py`.
It is a grammar, not every possible way, like the root rule's `_env_reads`:
binding by assignment (`S = sys`), `getattr`, `exec` and implicit readers other
than `tempfile` (`getpass.getuser`, `shutil.which`) are not recognised. What the
grammar cannot see, the package probe below sees by behaviour. The fix is
derived from the same `allowed`: the path comes in as a parameter, and the
caller from a layer that sees runtime assembles it — the way
`graphs.open_search` does — never "go to the roots canon". The graph package is
the union of the import closures of its declared entries, `package_entries` in
`layout.json` (today three: `graph_search`, `embed_door` and the command line `cli`), not "all of base plus graph"; `tests/test_entry_points_contract.py`
copies that closure into a temporary directory and runs a search over the demo
graph in a separate process with `HOME`, `CHAROITE_ROOT`, `SUFLER_GRAPH_DIR`,
`CHAROITE_GRAPH_DIR` and `TMPDIR` pointing into a trap and an audit hook that
fails on reading the trap or writing outside `data_dir`. A deterministic fake
embedder makes the package write its vector cache and read it back, so the
write path is exercised, not only the lexical search. After the run the probe
compares `sys.modules` and `sys.path` with the state before the import, so a
dependency leak or a change to the import path is caught in any spelling. The probe's self-check
builds one leaky package per element of the probe's own tables — each poisoned
variable, each file-system mutation event, each variable the isolation drops —
so a new element without its case turns the test red; the tables themselves
are pinned by an approved copy from the task, so shrinking one is red too.

If a PR turns that check red, the message names the fix. The usual cases:

| Message | What it means |
|---|---|
| new edge against the arrows | the import crosses a layer boundary — untangle it, or add it to `allowed_edges` **with a ticket** |
| `allowed_edges` holds X → Y, but that edge is gone | the debt was paid, remove the entry |
| field X is not declared in `_SCHEMA` | the artifact's fields are declared in code, each with a class — `measured`, `seed` or `decision`; add the declaration (and its snapshot `APPROVED_FIELDS` in `tests/test_import_boundaries.py`) instead of writing the key into the JSON |
| file derives the root itself | take it from `src/charoite_paths.py` instead of re-parsing `CHAROITE_ROOT` or walking up from `__file__` |
| file remembers the canon's answer at import | ask on call (`def _root(): return resolve_root(__file__)`), don't freeze it in a module constant or a class field — the value would be taken before the entry point names the root |
| edge into the environment layer / module of layer X touches the environment | layer X has no environment: pass the path or setting in as a parameter and assemble it in a door on a layer that sees runtime (like `graphs.open_search`); `allowed_edges` cannot excuse it and `root_exemptions` refuses these shapes at load |
| package X pulls module Y | the closure of an entry in `package_entries` reached a layer with the environment — cut the import, the package must install without the app |
| map is stale | run `.venv/bin/python scripts/layout_map.py` |
| `✗ scripts/layout_map.py: …` instead of `✗ docs/design/layout.json: …` | the defect is in a table of the guard's own code (`ROOT_SHAPES`, the scope table `SHAPE_SCOPES`, `PROBLEM_KINDS`), not in the artifact — fix the code |

```bash
.venv/bin/python scripts/layout_map.py           # regenerate the map
.venv/bin/python scripts/layout_map.py --check   # what CI runs, as an exit code
.venv/bin/python scripts/layout_map.py --regen   # allowlist from the measurement
.venv/bin/python scripts/layout_map.py --report  # the seams, for planning work
```

Every entry that grants an exception — an edge against the arrows, a manual
entry point, a module allowed to derive the root — requires a ticket or a
written reason, and the guard compares the artifact with the code **in both
directions**: an entry that no longer matches reality is just as red as a
violation that is not declared. The list can only shrink by itself; it grows
only through a diff a human wrote and a reviewer read.

**The folder-name guard.** The storage schema is one value:
`charoite_graph.graph_schema.GraphSchema` declares the folder names, section
heads and raw-file markers with invariants, and `src/charoite_schema.py` holds
the single `CHAROITE = GraphSchema(…)` value as literals. The guard in
`scripts/layout_map.py` reads the field list from the class annotations and the
values from that call, looks for copies of those names among the string literals
of the graph package (the same closure the package probe copies) and holds each
copy as `folder_literals` debt with a ticket; `folder_literal_exemptions` forgives
one copy with a written reason. A hit without a ticket, or a declared hit the
measurement no longer finds, is red. The boundary debt is zero: the
package asks the schema's role predicates and keeps no name constants, and
`tests/test_graph_schema_roles.py` rotates the schema (every name of `CHAROITE`
becomes an ASCII token) and requires the same observable behaviour of search,
dossier and node index — a literal that survived shows up as a mismatch there
before the guard even runs. One copy and one registry per hit: a hit that is
both debt and forgiven is refused at load. The schema module is an ordinary
member of the entry closure: the search takes the schema as a parameter.

The `KINDS` table in the guard is pinned by a copy inside the test on purpose —
the comment there explains why. Changing the policy means changing two files,
and that is the point.

## Where to start

- [ROADMAP.md](ROADMAP.md) — what we plan next
- Issues labeled `good first issue`
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — how the daemon,
  diarization and the graph pipeline fit together

## Releases

release-please manages versions from conventional commits — no manual
version bumps in PRs, please.

## The de-identification guard

This repository is the public product; a private project sits behind it, and
nothing personal from there may leak in — names, employer, internal systems,
paths. `scripts/check_private_markers.py` runs as a pre-commit hook and blocks
a commit that adds any of them.

The marker list itself is private and lives outside git
(`~/.config/charoite/private_markers.txt`) — a list of what must not be
published is sensitive on its own. Without the file the hook fails closed
outside CI and skips in CI (`CI` set). Outside CI it also refuses a commit
whose `git config user.email` is not the maintainer's address — the public
repository is committed to under one identity. Both checks run on any machine
that installed the hook, so a contributor who cannot have the list is stopped
by this hook locally; pre-commit's own `SKIP=private-markers` lets such a
commit through, and the CI check below still runs on the pull request.

**The second line in CI goes by format, not by name.** The hook guards only
the machine where it is installed: a commit through the web UI, a fresh clone
without `pre-commit install` or someone's fork passes it by. So CI runs
`check_private_markers.py --public-only`: it looks for internal hosts, emails
on non-public domains, personal paths and surnames with initials — formats
that give nothing away by themselves but catch the most common leak, a pasted
piece of config, log or path from a work machine.

A colleague's name in a comment is caught **only by the local hook**. Install
it — `pre-commit install`, once per clone.

**On the maintainer's machine the guard also knows the people.** Names of the
people nodes of the local meeting graph are a second private source: the
guard sends the lines it checks to the local gate
`~/.config/charoite/check_brief.py --people-scan`, which finds a name in any
grammatical case, word order, across a line break or with invisible
characters, and answers with the record, the line and the matched name; the
guard uses the name only for the label rule below and never prints it. A people node whose name is a bare
diarization label ("Speaker N", by the product rule in
`src/charoite_graph/graph_names.py`, read from the local `main` branch, never from the
working copy; a clone without a local `main` refuses once a name is found) is not a person; a name with any bracket is. The check fails closed: no gate, an older gate, a partly read graph or an
answer that does not match the request refuses the commit or the push.
The check is switched on by the private marker list, not by the graph:
without the list (contributors, CI) it never runs.

**Every pushed commit is checked, not only the final state.** An intermediate
commit of a public repository is published for good, even if the next commit
removes the leak. `pre-commit install` also sets up a pre-push stage
(`private-markers-push`, run it again after this file changes): it checks each
outgoing commit — added lines, file names, commit message, author — against the
public formats, and against the private list where it exists. pre-commit hands
the hook one pair of refs, so in a push of several branches only the first one
is checked. `SKIP=private-markers-push` lets a push through; CI still runs.
The maintainer's clone uses its own hook instead
(`check_private_markers.py --install-hooks`, run in the main checkout on
`main`): it judges every branch of the push, also requires the maintainer's
address on every commit, and runs the guard from the main checkout, so a branch
cannot weaken the gate it is pushed through. `--range BASE..HEAD` runs the same
per-commit check by hand. Media files (images, audio, PDF) are judged by name
only: text inside their metadata (EXIF, PDF author, audio tags) is not checked.
A file counts as media only when git treats it as binary and both its suffix
and its first bytes say so; a
document renamed to `.jpg` is not media, and text under a picture name is read
as text. Any other file git treats as binary (archives, office documents,
`.icns` icons, a text file with a NUL byte) and text that is not UTF-8 (cp1251
and other code pages are not guessed; a PDF without a NUL byte counts here)
cannot be checked and are refused; the maintainer lets a
specific version through by adding its blob hash, which the refusal prints, to
`~/.config/charoite/blob_allow.txt`. Two prices of judging media by its first bytes:
an mp3 without an ID3 tag and an `.onnx` model whose first byte is not `0x08` are refused
the same way. Binary files have no added lines, so their content is judged only by the
per-commit check at push. CI (`--public-only`) has no hash list: it warns about a text file that
is not UTF-8, still runs the patterns on it with the bytes replaced and prints what they find as warnings (PR annotations), without failing — CI has no way to let such a file through; the local hook judges it. With the bytes replaced only ASCII formats are visible (e-mail, host, a Latin path); a binary file that is not UTF-8 is not judged in CI at all. A file name that is not UTF-8 is refused
everywhere: rename the file. The maintainer's hook does not fetch: when
the server has commits the clone has not seen (a squash merge on GitHub), a
refusal adds `git fetch <remote>` — fetch and push again.

The hook checks **two** things: the lines a commit adds, and the whole tracked
tree. The second one matters because a marker added to the list *later* leaves
its earlier occurrences untouched forever — the diff of every following commit
is clean, and the leak lives on in `main`. Two such lines were found this way.
A full scan on demand:

```bash
python3 scripts/check_private_markers.py --all   # prints places, never the marker
```

For already-published files the report is `path:line` without the text: that
output ends up in CI logs and other people's terminals, and it should not become
another copy of what we are hiding.

Markers of four characters or fewer are matched on word boundaries: a
three-letter abbreviation otherwise matches inside ordinary words, and a guard
that cries wolf is a guard people learn to bypass.

## Run contracts and preflight: checked by running, not by reading

Every executable file — `scripts/layout_map.py` knows which ones: python with a
real `__main__` guard, shell scripts — carries a **run contract** in
`docs/design/layout.json` (`run_contracts`). `help`: `--help` with an isolated
data root exits 0. `refuse`: started without a named data root it refuses with
`exit_codes.EXIT_ROOT_UNNAMED` and prints the recipe — the code is deliberately
not 2, which argparse uses for a bad flag. `none`: there is no safe probe (a
stdio server, a daemon without argparse, a shell script); the file is not run,
and the record carries the tracker card in its own `ticket` field (`№…` at the
start, a note may follow the number) — debt with an owner, not a coverage
figure. `docs/design/layout.md` lists that debt by card, together with the
upward edges. `tests/test_entry_points_contract.py` runs each entry point as a process
and checks the contract — in CI and under the mutation check alike. A new
executable gets its contract from `scripts/layout_map.py --regen` when the code
proves one (`parse_args` → `help`, the root constructor → `refuse`); `none` is
never written by the machine — a human writes it, with the card. Run `--regen`
first when you add an entry point: the layout guard is red until the contract
exists.

`scripts/preflight.sh [base]` (range `base...HEAD`, `origin/main` by default)
is the local summary before a review round and before accepting a
contributor's (or a sandboxed executor's) work: the machine is busy (a live
meeting, a debrief, the nightly cycle or a running mutator stops it with exit
code 3; `PREFLIGHT_FORCE=1` only with the owner's consent), ruff at the version
pinned in CI, the layout guard, privacy markers (`--all`), the full pytest set,
SwiftLint plus `swift build`/`swift test` when `app/` is touched, and the
mutation check on the changed lines. The last line is the machine verdict:
`ok` when every step ran and passed, `FAIL: <steps>` (with the names of
failed tests above it), or `неполный — пропущены: …` ("incomplete —
skipped") when a step could not run — a skip is said out loud, never counted
as a pass.
`PREFLIGHT_SKIP=mutation,swift` skips steps on a re-run. The full pytest set
runs in `PREFLIGHT_JOBS` processes (4 by default) when pytest-xdist is
installed, the same mode as CI; without it the set runs sequentially and the
step says so with the install command — a slower run, not a skipped one. It
works inside a git worktree: the owner's data root comes from the main
checkout, so the busy guard still sees a live meeting.

Why this exists: five review findings in a row were claims about process
behaviour ("exits with code 2", "the app shows the recipe") that nobody had
run. What closes that class is a test that runs the process — not a comment
that describes it, and not a shell step that nothing runs.
