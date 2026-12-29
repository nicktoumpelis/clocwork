# clocwork

Run `clocwork` inside any git repository and get a dashboard of its whole
history: lines per language and type (code, comment, blank) at every commit,
which commits an AI agent co-authored and when each model first appeared, and,
when the repository was worked on with Claude Code, Codex CLI, Copilot CLI,
Gemini CLI, Kilo Code, OpenCode, Qwen Code or Antigravity, what that work cost in tokens,
dollars and electricity. Every commit is measured with `cloc --git --diff`, cached per
file, and reconciled against a `cloc` snapshot of HEAD so drift is visible
rather than silent.

<!-- To regenerate: run clocwork on this repository with `--locale en-GB`,
open index.html in headless Chrome at 1200x1300 CSS px and a device scale
factor of 2 (the charts load from a CDN), once with prefers-color-scheme
light and once dark, capture from the top to 24 px below the Code Lines Over
Time card, and quantise with Pillow's `Image.quantize(256)`. -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/nicktoumpelis/clocwork/main/.github/dashboard-dark.png">
  <img alt="The top of the clocwork dashboard for clocwork's own history: counts of commits and lines, then a chart of code lines at every commit, with each commit coloured by agent and a dashed line where each model first appeared" src="https://raw.githubusercontent.com/nicktoumpelis/clocwork/main/.github/dashboard.png">
</picture>

The top of the page clocwork writes for its own history. Each point on the
chart is a commit, coloured by the agent that co-authored it (grey when none
did), and each dashed line marks the first commit of a new model. The page
comes in Solarized Light and Solarized Dark: the switch at its top right picks
one, or follows the system, and the browser remembers the choice.

The output is one `index.html` (its charts load Chart.js and its plugins from
a CDN) plus a `commit_bodies.js` sidecar for the full commit messages, written
to a **workspace** next to the repository, never inside it.

## Requirements

The Homebrew formula below brings its own Python and cloc, so with Homebrew
only `git` is needed.

- Python 3.11 or later (standard library only)
- [`cloc`](https://github.com/AlDanial/cloc) 2.06 or later on `PATH`. On
  macOS, `brew install cloc` gives a current release. Linux distributions
  often package an older one (Ubuntu 24.04 has 1.98). clocwork refuses an
  older cloc, because earlier releases list file extensions in a form it
  misreads. If yours is older, save `cloc-<version>.pl` from the
  [cloc releases](https://github.com/AlDanial/cloc/releases) as an
  executable named `cloc` on `PATH`.
- `git`

## Installing

With [Homebrew](https://brew.sh), which also installs cloc and the manual
page:

```bash
brew install nicktoumpelis/tap/clocwork
```

Installing by the full name, as above, trusts the formula. The
[tap's README](https://github.com/nicktoumpelis/homebrew-tap#installing)
covers a bare `brew install clocwork`, which needs `brew trust` first, and a
`Brewfile` entry, which trusts it with `trusted: true`.

From PyPI:

```bash
pipx install clocwork          # or: pip install clocwork
```

pip does not install the manual page; `man/clocwork.1` is in the repository
and in the source distribution.

Each release also carries `clocwork.pyz`, the whole command in one file, which
runs with no install step:

```bash
curl -LO https://github.com/nicktoumpelis/clocwork/releases/latest/download/clocwork.pyz
chmod +x clocwork.pyz
./clocwork.pyz ~/code/foo
```

Or run it from a clone:

```bash
git clone https://github.com/nicktoumpelis/clocwork.git ~/code/clocwork
cd ~/code/foo && ~/code/clocwork/clocwork
```

Both run under the first `python3` on `PATH`, which must be 3.11 or later;
an older one is refused with a message naming it. On macOS,
`/usr/bin/python3` comes from Apple's developer tools and can be older
(Xcode's is 3.9); name a newer interpreter instead, as in
`python3.13 clocwork.pyz`.

For development, `pip install -e ~/code/clocwork` installs the `clocwork`
command from the clone.

## Running

Run `clocwork` inside the repository to analyse, or pass its path. The first
run over a long history measures every commit with `cloc`, running one
`cloc` process per CPU core (`--jobs N` chooses the number). On a 10-core
machine the 289 commits of [spf13/cast](https://github.com/spf13/cast) take
14 seconds (113 seconds with `--jobs 1`), and a repository of 3,800 commits,
2,700 of them non-merge, takes about four minutes, plus one `git blame` per
file at HEAD for the page's opening figure. Results are cached, so
later runs take seconds. `--max-commits N` caps one run and a later run
continues from where it stopped.

## Commands

```
clocwork [REPO]          analyse, archive tokens, render, open the dashboard
clocwork tokens [REPO]   archive agent token logs only
clocwork render -o DIR   re-render the dashboard from existing workspace data
```

`REPO` is the repository or any directory inside it; the default is the
current directory. A first argument that is not a subcommand is taken as
`REPO`, so `clocwork ~/code/foo` works.

`tokens` is a separate command because the two halves of the pipeline have
opposite economics. The `cloc` pass is slow and fully regenerable. The token
archive is cheap and irreplaceable: coding agents delete their logs (Claude
Code after roughly 30 days), and a day that is not archived while its logs
exist is gone for good. `clocwork tokens` is what to run from cron.

`render` needs no repository, only a workspace; it exists so the page can be
iterated on without re-analysing.

Options (`clocwork run --help`):

```
  -q, --quiet       print nothing but errors
  -v, --verbose     also print each phase's details and the per-language table
  --config PATH     explicit clocwork.toml
  --locale TAG      region locale for the page (default: $CLOCWORK_LOCALE,
                    else the machine's region)
  --no-open         do not open the dashboard in a browser
  -o, --output DIR  workspace directory (default: <repo-parent>/<repo-
                    name>-stats)
  --branch REF      ref to analyse (default: the checked-out branch)
  --max-commits N   measure at most N uncached commits this run
  -j, --jobs N      cloc processes to run at once (default: one per CPU core)
  --no-tokens       skip the agent log scan
  --cache-dir DIR   cache location (default: $XDG_CACHE_HOME/clocwork, else
                    ~/.cache/clocwork; wins over both)
```

`tokens` takes only `-o`, `-q` and `-v`: it writes no page. `render` takes
the page options, `-q` and `-v`, and its `-o` is required. `--version`
prints the version.
The same reference is a manual page: `man clocwork` after a Homebrew install,
`man ./man/clocwork.1` from a clone.

On a terminal, a run prints one line per phase (tokens, history,
dashboard), with a live progress bar while `cloc` measures (only the counts
on a terminal narrower than 60 columns), then a short summary and the page's
path. `-v` adds each phase's details and the per-language table; `-q` prints
only errors. Anything else (a pipe, a log file, cron) gets plain lines
without colour or redraws, one fact per line and a progress line every 50
commits, and so does a terminal when `NO_COLOR` is set to anything but the
empty string, or `TERM` is `dumb`.

The page formats every number, date and unit for a region locale. The
generator records it, because browsers expose only the language list: the
`CLOCWORK_LOCALE` environment variable wins (a BCP 47 tag such as `en-SE`),
then the macOS Language & Region setting, then `LC_ALL`, `LC_NUMERIC` and
`LANG`; `--locale` overrides all of them for one run.

## The workspace

Output goes to a sibling of the repository: `~/code/foo` produces
`~/code/foo-stats`. It is deliberately not inside the repository, because the
tool would then be measuring its own output and dirtying the working tree of
the repository it reports on. Pass `-o DIR` to put it elsewhere.

```
foo-stats/
  clocwork.json           which repository this workspace belongs to, its root commit, and where its sessions ran
  clocwork.toml           optional configuration (see below)
  token_usage.json        the token archive, per day, agent, model and effort; cannot be regenerated
  token_usage.v<N>.json   the archive as it was before the first save that converted it, N being its version; kept once, and there only after a conversion
  full_commit_data.json   the analysis, with the clocwork build that made it
  index.html              the dashboard
  commit_bodies.js        full commit messages, loaded when a row is expanded
```

The workspace is meant to be committed to its own repository: that is the
backup for `token_usage.json`. `clocwork.json` is an identity guard. On every
run the target repository is compared against it, by remote URL first and
absolute path second, and a mismatch is refused with an error naming both
repositories, so no ordinary mistake can overwrite one repository's token
archive with another's. The exception is a repository that was renamed: its
remote, its folder or both differ, but its root commits, which
`clocwork.json` records, are the ones the workspace was made for (the same
set: a repository that absorbed another's history is not it renamed). That
workspace is the repository's own: the run takes over its new remote, path
and name, and says so. A workspace from before root commits were recorded
goes by the first commit in `full_commit_data.json` instead; one with neither
is refused as before. A fork shares its root commit too, and nothing
offline tells it from a rename: once the checkout a fork's workspace records
is gone, pointing `-o` at that workspace is accepted the same way. Rename the
workspace with the repository (`foo-stats` to `bar-stats`), or pass `-o`
with the old one: a run whose default workspace does not exist yet stops,
naming the old one, when a sibling
`*-stats` workspace has the same root commits and its recorded repository
path is gone, or is this repository's. A repository that moved keeps its
name and has its recorded path updated. The recorded path follows only a
repository whose old path is gone: a second clone or a linked worktree run
against the workspace with `-o` leaves it as it is (and, with no remote to
compare, is refused as before). A workspace named elsewhere with `-o` is made
as asked. It also keeps `session_paths`: the directories the
repository's agent sessions can have run in, each with the UTC days it
belonged to the repository. They are its current path, open-ended (run
from a linked worktree, the main checkout too), and every linked worktree
`git worktree list` has shown on any run, from the day it was created, or
first seen when that cannot be told. A path a run no longer finds, whether
the repository's own after a move or a removed worktree's, is closed on
that run's day: sessions there up to that day count, later ones do not, so
a path reused by something else adds nothing once a run has seen it go.
The exception is the repository moving back to a path it left: the path
reopens for every day, the days it was away included. A workspace made
before the list existed starts it with the path last recorded, closed on the
first run if the repository has moved since.
Sessions in those directories on those days count (see Claude Code below).

The `cloc` cache lives outside the workspace, in
`$XDG_CACHE_HOME/clocwork/<name>-<hash>/` or `~/.cache/clocwork/`, keyed by
the repository's absolute path. A checkout with no cache of its own (the
repository at a new path after a move or rename, a linked worktree, or a
second clone run with `-o`) takes a copy of the newest cache of another path
in `session_paths` on its first full run, rather than measuring the whole
history again. It
holds per-file rows rather than
per-language totals, so changing the language table or the test-path rules
below re-reads the cache instead of re-running `cloc`.

`cloc` is run with no time limit on the passes of a diff. By default it gives
each pass over a pair of files ten seconds, and when one runs out it reports a
wrong count, as much as all the code and comments of the new file as added,
and, run quietly as clocwork runs it, says nothing. Its other limit, on taking
the comments out of one file, still applies: when that runs out `cloc` counts
the file's code as comment: its net lines stay right, though the lines it
shows as added and removed can be as much as the whole file. Without the limit
a diff takes as long as it takes: a very long file of repeated lines, a lock
file for one, can take minutes where `cloc` used to cut a pass off after ten
seconds and count the file wrong. A commit that changes more than 1,000 files is
measured in runs of at most 1,000, with both names of a renamed file in the
same run: `cloc` joins its archives of the changed files with `tar -A`, which
the `tar` of macOS does not have, so there it leaves out the files past the
first 1,000 on either side, before or after. Such a commit stays in one run
when one of its file names cannot be listed for `cloc`: a name with a
control character, a quote or a backslash, among others. Its row is then
cached as `cloc` gave it, and on macOS the warning below shows the files it
lost when they come to more than its tolerance.

Ordinary printable UTF-8 file names, including non-ASCII ones, are measured
without changing your git configuration: clocwork supplies
`core.quotePath=false` only to the git processes cloc starts. Names with a
double quote or backslash remain a limit of cloc's git mode: a double quote
can produce incorrect rows, and a backslash can make the commit fail to be
measured. A file name containing invalid UTF-8 bytes is also unsupported
when reading git history.

A cache written before these two rules is checked on the next run rather than
discarded. A row is kept when its commit changes no more than 1,000 files and
its net lines per language equal git's own count of the commit; the others are
measured again, and rows of commits outside the analysed history are dropped.
The check is on net lines, so a row whose added and removed lines are wrong by
the same amount passes it.

The commits' sum is then held against a `cloc` count of the tree at the
analysed commit. The two differ where a merge commit holds lines of its own or
two branches made the same change, since merges are not measured, and git's
own count of the same commits says by how many lines. Drift beyond that is a
warning when it is more than one line and more than one line in a thousand of
a language's lines: `cloc` counted some commit differently from git. `-v`
prints the drift per language beside the part left unexplained, and under the
warning it names up to five of the commits where the two counts differ in the
languages warned of, the largest differences first. A difference between line
types alone, a line counted as a comment in one place and as code in the
other, is shown and never warned of, because git does not tell the types
apart. Files in no known language, `Other`, are not held against git either,
which counts every such file where `cloc` counts only those it knows by their
content: drift of theirs beyond the same tolerance is warned of with nothing
taken out for merges, in a line of its own that says so, and the table shows
`n/a` for the part unexplained.

## Configuration

Optional. Searched in this order, first hit wins: `--config PATH`, then
`<workspace>/clocwork.toml`, then `<repo>/.clocwork.toml`. The last is read and
never written, so a repository can commit its own settings while someone
analysing it can still override them from their workspace.

```toml
title = "MyApp"                         # page heading; default is the repository's directory name

[tests]
include = ["integration/**", "e2e/**"]  # added to the built-in test-path rules
exclude = ["tests/fixtures/**"]         # applied last, wins over everything
replace = false                         # true drops the built-ins entirely

[agents]
extra = [{ match = "Jules", name = "Jules" }]   # a name in a Co-Authored-By trailer, and what to report it as
```

Globs match the whole path from the repository root: `**` matches across
directories, `*` within one, `?` one character. `*.py` therefore matches only
top-level files; `**/*.py` matches at any depth.

### What counts as test code

Built in, by directory: `test`, `tests`, `__tests__`, `testdata` (any
case); `spec` and `specs` for Ruby, JavaScript, TypeScript and CoffeeScript
files only, so a `specs/` directory of design documents is not counted; a directory named `*Test` or
`*Tests` (Xcode, JVM); the `src/test/`, `src/androidTest/` and
`src/integrationTest/` layouts. By filename: `*_test.go`; `test_*.py`, `*_test.py`, `conftest.py`; `*.test.*`
and `*.spec.*` for JavaScript and TypeScript; `*Test.*` and `*Tests.*` for
Java, Kotlin, C# and Swift; `*_spec.rb`, `*_test.rb`, `*_test.dart`,
`*_test.exs`. Inline test code (Rust's `#[cfg(test)]`, Go examples in a
non-test file) is not detectable from paths.

The run summary prints the test share of HEAD. A share that is obviously wrong
is the signal to add a rule; the fix costs a config line and a re-read, not a
re-measure.

### Which commits are AI-assisted

Attribution comes from `Co-Authored-By:` trailers only, so a commit that
merely mentions an agent is not counted. Any Claude model is recognised and
normalised (`Claude Opus 4.6`, `Claude Opus 5 (1M)`), and Copilot, Cursor,
Codex, Devin, aider, Antigravity, OpenCode, Qwen Code, Gemini and Gemini
Code Assist are recognised by name. Anything else stays unmatched rather than guessed
at; `[agents].extra` names the rest.

An agent's name has to be a **whole word** in the trailer's display name or
in the address's local part, or a **whole label** of its domain. So
`Antigravity AI`, `AGY <noreply@antigravity.dev>` and `opencode-go/mimo-v2.5`
are all recognised, while `Jane Doe <jane@antigravity-drones.example>` is a
person at a company whose name happens to start the same way, and stays
unattributed — the domain is the strict one because that is where the name of
whoever owns the address sits, and a domain written in a note beside the
address is judged the same way. Only the trailer's own address counts: in
`Jane <jane@example.com> (was jane@opencode.ai)` the second address is
someone else's, and says nothing about who wrote the commit. A note naming
an agent in words still counts, as in `Someone <s@example.com> (via Codex)`.
A dotted version such as `gemini-2.5-pro` is a word, not a domain, because a
domain ends in a label of letters. An extra is matched by the same whole-word
rule, which is also what bounds a short `match`: `code` reaches no OpenCode
trailer, because it is no whole word of `opencode`. The built-in names are
tried before a workspace's own, so `[agents].extra` names agents the table
does not know rather than renaming the ones it does. Neither `match` nor
`name` may be blank, and whitespace around a `match` is ignored; a `match`
with a dot in it (`jules.google`) matches a domain only as whole labels, so
`x@jules.google-mirror.example` is not it.

Antigravity writes no trailer of its own (agy 1.2.8 commits with the message
it was asked for and nothing after it), and the ones people add agree on
nothing but the word itself, so a trailer naming "Antigravity" — in its
display name or its address, by the rules above — counts as Antigravity. It
is matched before Gemini,
because such a trailer often names the Gemini model that ran
(`Antigravity CLI (Gemini 3.8 Flash)`) or uses a `gemini@google.com`
address.

A Claude model named anywhere in a trailer wins over every vendor, so
`Antigravity (Claude Sonnet 4.5)` and `Cursor (Claude Sonnet 4.5)` are both
read as `Claude Sonnet 4.5`: the page charts the model rather than the tool
that ran it, and such a commit can carry Claude Code's tokens for the day.
A commit crediting several agents in separate trailers goes to the first one
recognised, whichever agents those are.

### How much of the code is AI

The page opens with four figures: the share of the code at HEAD that came
from AI-assisted commits, the share of commits that are AI-assisted, the
share of pull requests that hold one, and the tokens measured. Each carries
its count and a sparkline of the same share per month. They are code lines
over every language, and do not move with the Language and Line type
selectors.

**Code at HEAD.** Every line, code, comment or blank, of every file cloc
counted at HEAD is credited to the commit that last touched it, with one
`git blame` per file, run in parallel and cached by blob and path in
`blame_cache.json` beside the cloc cache, so a later run blames only the
files that changed. The commit's agent, by the rules above, is the line's.
Blame credits the last commit to touch a line, so a human reformat takes an
agent's lines and vice versa, and lines edited while resolving a merge are
the merge's; a line from a commit outside the analysed history (a shallow
clone's boundary) is counted but credited to no one. When the blame pass
fails the run says so and the page shows the share of code lines *added* in
AI-assisted commits instead, labelled as such, as it does for a workspace
analysed by an earlier release.

**Commits.** AI-assisted commits over non-merge commits, so merges inflate
neither side.

**Pull requests.** A pull request is read from the history as below, and
holds the commits its merge brought in: those reachable from the merge's
other parents but not from its first, found in one walk down the branch's
first-parent chain. A squash merge is one commit and holds itself. A pull
request is AI-assisted when any commit in it is. A merge off that chain
(main merged into a feature branch, or a pull request merged into another
before that one landed) belongs to the pull request that brought it and
has no commits of its own.

**Tokens.** The tokens the agents' logs hold plus, for the days they do
not cover, the estimate from lines changed described under
[Token usage](#token-usage): the same ceiling that section reports, shown
coarsely and marked "at most". The line beneath splits the two, gives the
measured tokens per commit that was given any, and prices the whole at API
list prices. With every day measured there is no estimate and
the figure is exact.

### Activity per month

Below the charts, the page shows the most and the fewest commits in a
calendar month, each with its month, and the average per month; the same
three for pull requests when the history has any. The months run from the
earliest commit's to the latest's, by author date. The most is taken over
every month. The fewest and the average are taken over full months only,
counting a month without commits as 0: the first month is left out unless
the history starts on its 1st, and the last unless it ends on its last day,
so a history's opening days do not pass for its quietest month. When no
full month remains, every month counts. A tie goes to the earlier month.

Pull requests are read from the history, not from a host: a commit whose
subject starts `Merge pull request #N` (GitHub's merge commit) or ends
`(#N)` (GitHub's squash merge) is pull request N, and each number counts
once, in the month it first appears. A rebase merge, another host's merge
commit and a pull request merged outside git leave neither, so they are not
counted, while a direct commit whose subject ends with an issue reference
such as `(#42)` is.

### Token usage

The token section appears when the workspace's token archive holds at least
one day. Each run reads the logs coding agents keep on the machine and
archives per-day totals, per agent, model and effort, into `token_usage.json`.

| Agent | Logs read | Override |
|---|---|---|
| Claude Code | `~/.claude/projects/`, the directory named after the repository's path, and those named after its `session_paths` (worktrees, earlier paths) | none |
| Codex CLI | `~/.codex/sessions/` and `~/.codex/archived_sessions/` | `CODEX_HOME` replaces `~/.codex` |
| Copilot CLI | `~/.copilot/session-state/`, one `events.jsonl` per session, and `~/.copilot/session-store.db` beside it | `COPILOT_HOME` replaces `~/.copilot` |
| Gemini CLI | `~/.gemini/tmp/` and `~/.cache/.gemini/tmp/`, sessions started in the repository or a directory it tracks | `GEMINI_CLI_HOME` replaces `~` |
| Qwen Code | `~/.qwen/projects/*/chats/`, one JSONL file per session from 0.4.0 (an archived one moves to `chats/archive/`), and the Gemini-format sessions under `~/.qwen/tmp/` that earlier releases wrote | `QWEN_HOME` replaces `~/.qwen`; `QWEN_RUNTIME_DIR`, and the `advanced.runtimeOutputDir` setting in any of Qwen Code's settings files, add the directory they name |
| OpenCode | `~/.local/share/opencode`, on macOS and Windows as well: its `opencode*.db` databases and the file stores older releases wrote | `XDG_DATA_HOME` replaces `~/.local/share`; `OPENCODE_DB` adds the database it names |
| Kilo Code | `~/.local/share/kilo`, on macOS and Windows as well: its `kilo*.db` databases, an `opencode-*.db` left there by the fork's rename, and the file stores its 1.0.x releases wrote | `XDG_DATA_HOME` replaces `~/.local/share`; `KILO_DB` adds the database it names |
| Antigravity | `~/.gemini/antigravity-cli/conversations/`, one SQLite database per conversation, placed by the CLI logs beside it, then `history.jsonl`, then `conversation_summaries.db`, then the conversation's own record of its workspace; the IDE's `~/.gemini/antigravity-ide`, and `~/.gemini/antigravity` and `~/.gemini/antigravity-backup`, are read the same way | none |

For any repository not worked on with these agents on this machine, the
section and the commit table's Tokens column are simply absent. That is the
normal case, not an error.

#### What is kept, and how it reaches commits

Only dates, model names, efforts, and token and turn counts reach the
archive, and for Claude Code the hashes and author times of the commits its
turns led to (see [Claude Code](#claude-code)); prompts and replies are never
kept. A day's record is kept per agent and, within it, per model and per
effort, the effort setting a turn ran at. Only Claude Code's transcripts
record it: every other agent's tokens, and any Claude Code turn that names
none, are filed as `unrecorded`. Where a Claude Code turn splits its cache
writes by how long the cache keeps them (five minutes or an hour), the
archive keeps the two parts beside the total.

The archive keeps the larger record for each day and agent, because agents
delete their logs and a day not archived in time is gone. A scan that holds
more tokens replaces the archived record. One that holds the same replaces it
only if it ties at least as many of them to commits, so a day converted from
an older archive takes its efforts from the logs while they still hold all its
tokens, and a scan of the same turns that ties fewer leaves the ties already
archived alone.

A commit's tokens are the tokens tied to its own session, met by its hash
or, for a commit rewritten since, by its author time where that time is one
archived tie's alone and one commit's that no hash met, plus its share of
the rest of its agent's day. Only Claude Code's records hold ties (see
[Claude Code](#claude-code)). The rest of the day is what the agent's record
holds beyond the ties met in the history, and it goes model by model: each
model's tokens go, by lines changed, to that day's commits of the agent
whose trailer credits that model, or to all of them when none does. A tied
commit gets its tied tokens whatever its trailer says, a commit with no
trailer included; that does not change whether it counts as AI-assisted. The
scan ties tokens only to commits that are not merges, so a merge gets them
only in the rare case that it was made at the author time of a tied commit
rewritten since. The rest of a day goes only to the commits of the agent
whose logs measured it, and only to those that changed lines. Days here are
UTC days, because that is how every agent's logs are archived: a commit made
at 00:30 in UTC+2 takes its share from the previous UTC day, though the page
lists it under its author's local date. An AI-credited commit that no tie
names carries no token figure when:

- its agent's logs are not read (Cursor, Devin, aider, Gemini Code Assist or
  any other),
- they cover no day on which that agent's commits changed lines, so there is
  no rate to estimate it at,
- it changed no lines, or
- it was made on a day its agent's logs measured, and every token of that day
  went to other commits: tied to them, or of models that only other commits
  of the day credit.

A tie gives its tokens to the commit it names, whichever of these it is. A
commit of the first two kinds is never priced at another agent's rate. When
the repository has token data, the run summary counts the AI-credited
commits of those two kinds, tied or not, and names their agents. Gemini Code
Assist is the name for `gemini-code-assist[bot]`, which GitHub credits when
one of its review suggestions is accepted.

A day the archive does not cover for an agent, but on which that agent's
commits changed lines, is estimated commit by commit; a record that holds no
tokens covers nothing. Each commit is estimated from the tokens per line
changed that the commits giving the same name in their trailer were given on
the measured days, model by model, effort by effort and counter by counter.
The name is matched as written, so `Claude Opus 4.7` and
`Claude Opus 4.7 (1M)` are two names. A name whose commits were given
nothing there, or that has no commit there, such as an older model's or a
`(1M)` name's, borrows the rate of the commits on the measured days whose
names give a model of its family (all Opus models together, whatever their
version or context), when those were given any, with the tokens of the model
each of them names put under its own model; failing that, it takes the rate
across all the agent's commits. A rate measured over few lines says little,
so a name's own rate counts in proportion to the lines its commits changed
on the measured days: it is blended with the rate of the other names of its
family, or, for a name that gives no model or whose family's other names
were given none, with the rate across all the agent's commits, as if that
had been measured over 1,000 lines more, or a hundredth of the lines all the
agent's commits changed there if that is more. Below that many lines it
leans mostly on the wider rate, and well above it, it is nearly its own. A
family's rate is blended with the rate across all the agent's commits in the
same way. Every rate of an agent is scaled by one factor, so that the rate
across its commits is its measured tokens over the lines its commits changed
on the measured days: tokens tied to a commit with no trailer, and a day's
tokens that reached no commit, were still spent on the work. The run summary
gives the rate across every agent that has one, per AI line on measured
days.

The result is priced at API list prices: each measured day at the prices in
force on it, and each estimated commit model by model, at the prices in force
on its own day, as the models its rate holds. A name's own rate holds the
models its own commits were given, and a blended rate also those of the rate
it is blended with. A family rate holds the tokens of the model each lending
commit names under the estimated commit's own model, priced at that model's
list prices, and the tokens of any other model, such as a sub-agent's Haiku,
under their own ids and prices. So the main tokens of an older model whose
commits were given nothing on the measured days are priced at its own list
prices as far as its rate comes from commits naming a model of its family
that were given tokens there, and otherwise as the models whose tokens the
agent's commits were given on the measured days, of which the rate across the
agent's commits is made: a model whose tokens reached none of those commits
is not among them, and when no token reached any, they are every model the
archive recorded.
Estimated tokens of a model the price table does not know, which is every
Claude 3 model today, are left out of the cost and counted as
`unpriced_estimated_tokens`.
The lifetime cost is the measured cost plus what the priced estimates cost,
and each commit carries the cost of its own tokens. Its electricity is
estimated too.

A cache write costs more the longer the cache keeps it, so each is priced by
its lifetime: on a Claude model, 1.25 times the input price for five minutes
and 2 times for one hour. Where the log does not say how long a write lives
(every agent's but Claude Code's, and any Claude Code turn that does not
split its writes), the write is priced at the share of that model's recorded
writes that live five minutes, else that of its family (Opus, for Opus 4.8),
else that of the agent's whole archive, and at the one-hour price when none
is recorded. Haiku 5.5 is priced at its rate for prompts up to 100,000
tokens, because the archive holds daily sums, not the size of each prompt, so
its figure is a lower bound where its prompts ran longer.

Under the token chart, the table "Tokens by model and effort" gives a row
per model and effort (per agent too, when there are several): its tokens,
measured and estimated, how many of them are estimated, the tokens in a
response where the log counted responses, and the cost at list prices.
Tokens whose effort was not recorded are divided across efforts in the
proportions the same model's recorded tokens show, else its family's, else
those of all its agent's, counter by counter, and counted as estimated; an
agent that records no effort keeps one row per model, its effort shown as a
dash. The effort has no price, so this moves no cost and gives no commit
another token. In the commit table, the Tokens cell's tooltip says how many
of a commit's tokens are tied to its own session and how many are its share
of the day, and what they cost.

The archive is version 3. An older one is read and converted in memory
without changing a count: version 1, which holds Claude Code's only, is read
as Claude Code's, and the tokens of versions 1 and 2 are filed as
`unrecorded`, with no cache-write lifetimes. The file is replaced the next
time a scan finds usage in an agent's logs, and that first save keeps the old
one beside it as `token_usage.v1.json` or `token_usage.v2.json`; a copy
already there is left alone. The kept copy is a snapshot of the archive at
the moment it was converted, so going back to an older clocwork by copying it
over `token_usage.json` discards everything archived since. A save that would
lower any agent's total for any day is refused with an error and writes
nothing. An archive of a version this clocwork does not know is refused with
an error rather than read or overwritten, so an older clocwork refuses a
version 3 archive. So is a damaged one, from a hand edit or a bad merge: a
file that is not JSON, a record with no models, a tie to a commit with no time
or no models, or a model whose counters are missing or are not integers below
10^200 gives one line naming the file and, for a record, its date and agent.

The `tokens` block of `full_commit_data.json` carries a `method`, which a
release raises when it changes what the same archive adds up to; it is 3
now. Beside the totals, the block holds the table's rows (`by_model`), the
tokens tied to commits and how many commits hold a tie (`tied_tokens`,
`tied_commits`), and the estimated tokens no price covers
(`unpriced_estimated_tokens`); each commit carries its tied tokens
(`tokens_tied`) and its cost (`cost_usd`). A run that replaces an output
written under an older method, or under none, prints a token review once,
after its summary: the archive it read, how much of it records the effort
and the cache lifetime, how many commits are tied to their sessions and with
how many tokens (when any are), and the estimated tokens, the measured and
lifetime cost estimates and the unpriced tokens before and after, followed by
the estimated tokens no price covers when there are any. The first run after
an upgrade prints it, and a `-q` run consumes it without printing it, since it
writes the output all the same. `tokens` and `render` neither print nor
consume it, and a workspace with no earlier tokens block to compare with, or
no measured tokens before or after, has nothing to review.

The sections below say, for each agent, which sessions count, how their
tokens are read, and which commits they land on.

#### Claude Code

**Sessions.** Claude Code keeps a directory of transcripts per working
directory, named after its absolute path with every character other than an
ASCII letter or digit replaced by a hyphen. clocwork reads the one named after the
repository and those named after its `session_paths`, each for the days it
was the repository's: its linked worktrees, including one removed after a
run saw it, and the paths it had before it moved, where a run saw it there
or the workspace was made there. A worktree removed before any run saw it is not read,
and neither is a session started in a subdirectory, which Claude Code files
under that subdirectory's name.

**Tokens.** Each session's transcript is read, and so is each of its
sub-agents', which Claude Code writes under the session's `subagents/`
folder rather than into the session's own transcript: every
`agent-*.jsonl` there, including those of the agents a workflow starts,
under `subagents/workflows/<run>/`. A resumed or forked session
replays its earlier turns into the new transcript, so each assistant turn is
counted once, by its message id, or its request id or record id where it has
none. A turn's effort is the one its record names, and where its usage splits
the cache writes by lifetime the two parts are archived too.

**Tokens per commit.** Claude Code makes a commit in a shell tool call, so
the transcript holds the moments just before and after it. clocwork finds
the commit made in that interval by its author time, and by its subject
where the interval holds several, and archives the tokens of the session's
turns that led to it: each turn goes to the commit its session made next,
shared equally when one call made several. They are kept under `commits`, in
the Claude Code record of each turn's own UTC day, as a view of tokens the
record already counts, so no total changes. Each commit they are tied to
gets them, and the rule that decides whether a scan replaces an archived
record compares them (both under "What is kept", above). Only a day whose
transcripts were still on disk when a release that ties commits first
scanned it holds ties; an earlier day's tokens all go to commits by model
and lines changed.

**Commits.** Claude Code's tokens that are not tied land on the commits
whose trailers credit Claude, each model's on the commits that credit that
model when there are any that day. Any Claude model is recognised, and a
trailer naming none reads as `Claude (unknown version)` (see
[Which commits are AI-assisted](#which-commits-are-ai-assisted)), which
credits no model, so it shares only in the tokens of the models no commit
that day credits.

#### Codex CLI

**Sessions.** A Codex session belongs to the repository when it records the
same remote as the repository's `origin`, so sessions from any clone or
worktree count.

A session that recorded another remote still belongs when it ran in the
repository, or a directory inside it, from one of the repository's commits.
A renamed or transferred repository keeps its sessions that way, and a
different repository later cloned to the same path gets them only if it
holds the commit they started from.

When the session records no remote, or `origin` is missing or not a URL
clocwork recognises, the session belongs when it ran in the repository or a
directory inside it.

**Tokens.** Codex rollouts that Codex has compressed are read on Python 3.14
and later; earlier versions count them as unreadable and say so in the log.

**Commits.** Codex asks its model to end commit messages with
`Co-authored-by: Codex <noreply@openai.com>` unless attribution is turned
off.

#### Copilot CLI

**Sessions.** A Copilot CLI session records its repository as `owner/name`
beside its host, which is the identity clocwork builds from `origin`. So it
belongs by the same rule as a Codex session: the same remote from any clone,
otherwise the repository's directory plus one of its commits, otherwise the
directory alone.

**Tokens.** Copilot keeps usage in two places:

- **The session's log** records tokens only at shutdown, as a running total
  per model rather than per response. A session resumed and shut down again
  writes a further total, and clocwork archives the increase, so a session
  recorded twice is counted once.
- **`session-store.db`**, from release 1.0.69 on, keeps a row per model call,
  each with its own time.

A session whose log names 1.0.69 or later at its start is read from its rows
alone, so each call lands on its own day rather than on the day of the
shutdown that reported it.

Where the store is there but such a session's rows are not — pruned, or the
store unreadable for that run — the session is held back and the run says
so, rather than read from its snapshots. The archive keeps the larger record
for each day, so a session that moved to its shutdown days would be counted
on both. What earlier runs archived for a held session stays unless that
day's record from a later run matches or outgrows it, and a session whose
rows were gone before any run saw it is not counted at all. With no store at
all, the snapshots are read.

A session from an earlier release, or whose log names none at its start, is
read from whichever of the two holds more tokens: the snapshots for one
begun before the table existed, the rows for one that never shut down. A
session whose log is gone is placed by the working directory the store
records for it.

Both report their uncached input directly, and clocwork checks every row and
snapshot that reports it against the figure it derives. One that disagrees
is counted in the log as unparseable rather than archived, because a format
that has changed should be visible instead of quietly halving a total.

**Commits.** Copilot CLI asks its model to end commit messages with
`Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>` unless
`includeCoAuthoredBy` is turned off. Its tokens land on the commits whose
trailers credit Copilot, whether the agent wrote the trailer or its author
added it.

A trailer naming GitHub's cloud Copilot agent (`copilot-swe-agent[bot]`)
resolves to the same name, so a commit carrying one is counted as Copilot's:
it takes a share of the CLI's measured tokens on the days they cover, and an
estimate at the CLI's rate on the days they do not.

#### Gemini CLI

**Sessions.** Gemini CLI identifies a session's project only by a hash of the
directory it started in, so its sessions count when that is the repository's
current path or a directory tracked at `HEAD` below it.

**Commits.** Gemini CLI adds no trailer, so its tokens reach a commit only
when the commit credits Gemini by hand, in a trailer such as
`Co-Authored-By: Gemini CLI <address>`. Otherwise the page says its tokens
land on no commit.

#### Qwen Code

**Sessions.** From 0.4.0 a Qwen Code session belongs to the repository when
the working directory each of its records carries is the repository or a
directory in it. The earlier releases' sessions belong as Gemini CLI's do, by
the hash of the root or of a tracked directory.

Beside `~/.qwen`, the sessions are looked for wherever `QWEN_RUNTIME_DIR` or
the `advanced.runtimeOutputDir` setting moved them. That setting is read from
each file Qwen Code merges:

- the system defaults and system settings: `/Library/Application Support/QwenCode/`
  on macOS, `/etc/qwen-code/` on Linux, `C:\ProgramData\qwen-code\` on
  Windows, or `QWEN_CODE_SYSTEM_DEFAULTS_PATH` and
  `QWEN_CODE_SYSTEM_SETTINGS_PATH`;
- the user's `settings.json` in `~/.qwen` (or `QWEN_HOME`);
- the repository's own `.qwen/settings.json`.

Every file's directory is read, not only the one that wins, because sessions
stay where they were written when the setting changes. A relative directory
is taken from the repository's root, so a session started in a subdirectory
with a relative setting is not found, and neither is a variable that only
Qwen Code's `.env` files define.

**Tokens.** Usage is read from the telemetry record every API call writes,
so the side calls Qwen Code makes — the memory extractor's, say — are counted
beside the main one, each on its own day.

Qwen Code normalises every provider's counts before it logs them: the input
includes the cache read, and for Anthropic the cache write as well. It
reports that write nowhere apart from the input, so it is counted, and
priced, as input.

The record's own total says whether its reasoning is already inside its
output, and where it has none the provider does. The OpenAI and Anthropic
readings were checked against a mock of each API; Gemini's is Gemini CLI's
convention, not yet checked for Qwen Code.

**Commits.** Qwen Code appends
`Co-authored-by: Qwen-Coder <qwen-coder@alibabacloud.com>` to the commits it
makes itself, unless `general.gitCoAuthor.commit` is turned off, so its
tokens land on those commits.

It does so by rewriting the quoted message of a `git commit -m` (or `-am`,
`--message`) it runs through bash, which is every shell it uses on macOS and
Linux and only Git Bash on Windows. A commit made in an editor, from a
message built with `$(…)`, after a `cd` or with a `git -C` that may leave the
repository, or through another shell carries no trailer, and is not
credited.

`Qwen` alone is not enough, since it names the model too, and `Qwen-Coder`
has to stand whole, with no hyphen joining it to another word:
`Cline (qwen-coder-plus)` names a model Alibaba serves, not Qwen Code.

#### OpenCode

**Sessions.** An OpenCode session names its project by the SHA-1 of
`origin`'s host and path, so every clone and worktree counts, as do the
sub-agent sessions that share the project. Releases before v1.15.11 named it
by the repository's first commit instead; such a session counts when it also
ran in the repository, which is what keeps another history cloned to the
same path out.

**Tokens.** Each model call writes a step-finish part carrying its own
tokens, and those parts are what is counted. A message's own tokens are
overwritten by each step, so they count only where a message has no
step-finish part.

OpenCode has moved its storage four times, and each move copied rather than
replaced, so a store can hold the same session two or three times over.
Records are counted once, by the ids the moves preserved. A forked session
copies its messages under new ids, and those copies are not counted again.

OpenCode has not always stored its counts the same way, so each record is
read by the rules of the release its session names. clocwork names five
counter eras:

| Era | Releases | What the prompt count holds | How clocwork reads reasoning, when `total` cannot say |
|---|---|---|---|
| A | before v1.0.62 | the cache reads too, for every provider but Anthropic's | inside the output, or beside it for Google's |
| B | v1.0.62 to v1.3.3 | uncached input only | inside the output, or beside it for Google's |
| C | v1.3.4 and v1.3.5 | the cache reads and writes too, for Anthropic's only | inside the output, or beside it for Google's |
| D | v1.3.6 to v1.3.15 | uncached input only | inside the output, or beside it for Google's |
| E | v1.3.16 on | uncached input only | beside the output |

Where the prompt count holds the cache, clocwork takes it back out, except
from an input smaller than the cache, which cannot have held it. Anthropic's
means the `anthropic`, `amazon-bedrock` and `google-vertex-anthropic`
providers or any `claude-` model; Google's means the `google` and
`google-vertex` providers or any `gemini` model. Eras A and C appear in no
public recording, so their test fixtures are hand-written.

The reasoning column is a default, not a rule every release kept. Where
reasoning sat was the provider's choice rather than the release's, and a
v1.3.13 recording, in era D, has a Google model's reasoning inside the
output; that record carries a `total`, which settles it.

A record's own `total` is the first evidence of where reasoning sits,
because it does not depend on knowing the release. When `total` equals
input, output and cache together, the reasoning is already inside the
output; when it equals that plus the reasoning, the reasoning is beside it,
and clocwork adds it to the output. Records carry `total` from v1.1.57, though
not every later one does. A record without it, or one whose input still
holds the cache so that neither sum matches, falls back to the table.

A record whose session names no version is read as era A only when it also
has no `total`, since only such a record can predate v1.1.57; one with a
`total` is read as era B. A record from the
`session_message` table is read as v1.14.34 at the earliest, the release that
added the table.

OpenCode calls are priced at the model vendor's list price, like every other
source. That is an estimate when the call was billed by a reseller, a
subscription or a regional endpoint — through OpenCode's own Zen, GitHub
Copilot or Bedrock, say — and models the price table does not know are
reported as unpriced.

**Commits.** OpenCode adds no trailer (it did until v0.4.19), so its
measured tokens land on no commit unless the author credits it, in a trailer
such as `Co-Authored-By: opencode <noreply@opencode.ai>`. A trailer naming a
model and OpenCode both (`GLM-5.3 via OpenCode`) is OpenCode's.

One from `opencode-agent[bot]` is the GitHub Actions agent, whose logs stay
on the runner, so it is named separately and carries no tokens.

#### Kilo Code

**Sessions.** Kilo Code is a fork of OpenCode and keeps the same store, so it
belongs by the same rule and is read by the same code: the SHA-1 of
`origin`'s host and path, the id cached in the repository's git directory —
under `kilo`, where OpenCode writes `opencode`, so the two never claim each
other's projects — or the repository's first commit.

**Tokens.** Kilo's releases are numbered 1.0.x and then 7.x, which OpenCode's
counter eras cannot read as they stand. So each Kilo release is mapped to the
OpenCode release it carried — from v1.1.36 at Kilo 1.0.0 onwards, found by
which OpenCode tags each Kilo tag descends from — and read at that release's
era. A record's own `total` still decides where reasoning sits first, as it
does for OpenCode.

A version the mapping cannot place, such as the `local` a build from source
records, is read as era B rather than era A. Era A is the only rule a record
naming no version could reach that takes a cache read back out of the
prompt, and no Kilo release carried it.

That choice has a cost if such a record was in fact written under era A,
for every provider but Anthropic's: it keeps its cache read in the input
count while the cache-read count reports it too, so the two together count
it twice. Erring that way keeps the tokens visible in a labelled count
rather than dropping prompt tokens silently.

Kilo also stores a per-session roll-up of its own messages' tokens, which
clocwork does not count: the per-message rows are the ones that carry a day
and a model.

**Commits.** Kilo Code adds no trailer of its own. The one its GitHub agent
writes credits the person who dispatched the workflow, and the agent itself
commits as an author rather than a co-author. So its tokens reach a commit
only through a trailer someone wrote by hand, naming it as `Kilo Code`,
`Kilo` or `kilocode`.

#### Antigravity

**Sessions.** Antigravity's CLI, agy, keeps each conversation in a SQLite
database of protobuf records, and the Antigravity IDE keeps its own the
same way under `~/.gemini/antigravity-ide`. A print-mode conversation's
database (`agy -p`) names no directory at all, so a conversation is placed
by the first of these that names one (except that one a CLI log records goes
no further than `history.jsonl`, as below):

1. **The CLI log** of the run that created it, under `log/`, names the
   working directory first and any `--add-dir` directories after it. agy
   kept every log in the runs checked, a year-old one included.
2. **`history.jsonl`** names an interactive conversation's working directory
   when it is ended with `/exit`.
3. **`conversation_summaries.db`** lists the `--add-dir` directories given as
   absolute paths and then, for an interactive conversation only, the working
   directory, so its last entry is taken. A print-mode run with `--add-dir`
   whose log is gone is therefore read as its added directory's, which is why
   this file comes after the other two.
4. **The conversation itself.** The IDE writes none of the three files, but
   each of its conversations records the folders of the IDE's workspace. The
   first is taken: the folder that was opened, or the first folder listed in
   a workspace of several. Checked with Antigravity IDE 2.5.5; an agy
   conversation that none of the three files places is read the same way,
   although whether agy records its folders there was not checked.

A conversation belongs when its working directory is the repository or a
directory in it.

A log lists a run's directories separated by spaces, so where one of them has
a space in its name, the longest part of the text that is a directory on disk
is taken. The text is split only before a path (`/…`, `./…`, `../…` or
`~/…`, with the system's own separator; a Windows drive-letter path, `C:\…`,
never starts one). Text that no split makes a directory of, as a bare
relative `--add-dir docs` leaves it, falls through to `history.jsonl` alone,
since that run's summary names only its added directories; without an
`/exit` record it is held back.

A conversation that none of these places is not guessed at. When the
repository has Antigravity usage, the run's summary says how many such
conversations the machine holds, since none of them can be tied to any one
repository.

**Tokens.** Each database holds one row per model call in two tables, which
are read once per call by its response id.

The input, the output (with the thinking already in it), the cache read and
the model are as agy stores them, and they match what agy reports itself
(`--output-format json`). The cache read sits beside the input, not inside
it. A Claude model's calls through agy show it, and so do a Gemini model's
through the IDE, whose prompt (input plus cache read) grows from one call to
the next rather than falling to the uncached part.

Each IDE conversation also makes one small call, of 100 or so input tokens, on a
model it does not name, and that call is counted under `unknown`.

No recorded call reports a cache write, not even the first Claude call,
whose cache the next one read, so a write is presumably inside the input,
where nothing separates it. The IDE's older conversations are encrypted, and
are not read.

**Commits.** agy writes no trailer, so its tokens land only on commits a
person credits to Antigravity.

## Development

```bash
python3 -m unittest discover -s tests -t . -q     # the Python suite
node tests/dashboard/run_all.js                   # the page, in a fake DOM under node
```

The dashboard suite renders a synthetic workspace (`tests/dashboard/fixture.py`)
through `./clocwork render`. Set `CLOCWORK_DASH_WORKSPACE=<dir>` to run the
checks over any rendered workspace, a real one included; the files that
exercise the token-less page and the page with several agents render their
own synthetic variants regardless. Checks that assume the fixture's size,
such as the 500-row cap, fail over a short history.

`tests/fixtures/` holds real Codex CLI, Copilot CLI, Gemini CLI, Kilo Code
and OpenCode sessions from eight public repositories, five MIT-licensed and
three Apache-2.0, reduced to identity, model, usage and timestamps,
Qwen Code sessions recorded against a local mock of the OpenAI and Anthropic APIs,
and Antigravity conversations recorded with agy for this repository; its README
names each source with the commit it was taken at, carries their licence
notices, and says which rows are as recorded and which are hand-written.

`man/clocwork.1` is generated from the argparse parsers, and a test checks the
committed page is current. After changing any help text or the version,
regenerate it:

```bash
PYTHONPATH=src python3 -m clocwork.manpage > man/clocwork.1
```

To exercise the command end to end against a throwaway repository with Go,
Python, JavaScript and Java test conventions:

```bash
R=$(python3 -c 'import sys, tempfile, os; sys.path[:0] = ["src", "."]
from tests import repo_fixture as fx
d = tempfile.mkdtemp(); r = os.path.join(d, "poly"); os.makedirs(r); fx.make_polyglot_repo(r); print(r)')
./clocwork "$R" --no-open --cache-dir /tmp/clocwork-cache
```

## Licence

MIT.
