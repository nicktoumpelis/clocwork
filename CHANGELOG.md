# Changelog

All notable changes to clocwork are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Commits touching printable non-ASCII UTF-8 file names are measured even
  when git's default path quoting is enabled. Pass the quoting override
  to cloc's git subprocesses while keeping any existing config overrides,
  and allow these names in the file lists used to measure large commits.

- A damaged token archive is refused with the one-line error the other
  damaged archives already get, instead of a traceback. That covers a
  `days` value or a day that is not a record, a version 3 record with no
  `models`, and a commit entry with no `at` or no `models`. The file is
  left as it was. An OpenCode record whose time is out of range is left
  off the archive, and the session's other records are still archived.

- The rest of a damaged token archive gives that one line too. A file cut
  short, not UTF-8 or nested too deep, or whose top level is not an object,
  gave a traceback. So did a version 2 counter stored as text, and a version 3
  model with a counter missing, once the archive was totalled. In a version 3
  file a counter was taken as it stood: a fraction or `true` went into the
  totals, and text or a number too large for a float gave a traceback once
  totalled or costed. Each is refused now, as is a bucket's turns or
  cache-write lifetime that is not an integer. A date, agent, commit or model
  with a newline in it, or one thousands of characters long, is shortened or
  escaped, so the error stays one line. A save that would have to write a
  value nested too deep to lay out is refused on one line too, and leaves the
  file as it was.

- A token count of 2^64 or more in an agent's log is read as no count, as
  text or a fraction already is. No log writes one; kept, it could sum past
  what a float holds, and the cost came out as infinity.

## [0.6.0] - 2026-12-10

### Added

- A renamed repository keeps its workspace. A run against a workspace whose
  `clocwork.json` names another remote, or another path when there is no
  remote, was refused; it is now accepted when the repository's root commits
  are the ones the workspace was made for, and the path the workspace
  records is this checkout's or no longer exists. The run records the new
  remote, path and name in `clocwork.json` and says so under the header:
  `renamed from <old remote or path>; the workspace now follows it under its
  new name`. `clocwork.json` records the root commits from this release on,
  and recorded roots must be the same set, so a repository that absorbed
  another's history is refused. A workspace made before goes by the first
  commit in its `full_commit_data.json` instead, which need only be among
  the repository's root commits, until a run records them; one with neither
  is refused as before. A fork shares its root commit too, and nothing
  offline tells it from a rename: once the checkout a fork's workspace
  records is gone, pointing `-o` at that workspace is accepted the same way.

- A run whose default workspace does not exist yet stops with an error,
  rather than starting an empty workspace, when a sibling `*-stats`
  workspace has the same root commits and its recorded repository path is
  gone, or is this repository's. The error names the old workspace: rename
  it with the repository (`foo-stats` to `bar-stats`), or pass `-o` with it.
  A workspace named elsewhere with `-o` is made as asked.

- A checkout with no `cloc` cache of its own takes a copy of the cache of
  another path in `session_paths`, the one written last, rather than
  measuring the whole history again: the repository at a new path after a
  move or rename, a linked worktree, or a second clone run with `-o`. The
  rows are keyed by commit and file content, not by path, so the copy is
  right as it is. It happens on the first run that measures (`clocwork
  tokens` and `clocwork render` do not); with `-v`, that run says `carried
  over from <directory>`.

### Changed

- A repository that moved has its recorded path in `clocwork.json` updated,
  and its name too when its folder's name changed; before, the workspace
  kept the path and name it was made with. The recorded path follows only a
  repository whose old path is gone: a second clone or a linked worktree run
  against the workspace with `-o` leaves it as it is.

## [0.5.1] - 2026-11-30

### Changed

- The warning that the running totals drift from the snapshot is given only
  for drift that merges do not account for. Merge commits are not measured, so
  the commits' sum differs from the tree wherever a merge holds lines of its
  own or two branches made the same change; git's own count of the same
  commits says by how many lines, and that much drift is expected. The warning
  is for drift beyond it of more than one line and more than one line in a
  thousand of a language's lines, and reads `beyond what its merges account
  for`. Before, any drift was a warning, so a repository whose merges hold
  lines of their own was warned on every run. `-v`'s table gains a column,
  `unexplained`, and under the warning `-v` names up to five of the commits
  where `cloc`'s count differs from git's in the languages warned of. Drift
  between line types alone is in the table and is no warning. Files in no
  known language (`Other`) are not held against git's count, which covers
  files `cloc` does not count: their drift beyond the same tolerance is warned
  of with nothing taken out for merges, in a line of its own, and the column
  shows `n/a`. The summary of `full_commit_data.json` carries
  `expected_drift`, the lines per language that merges account for.

### Fixed

- A commit could be counted wrong when `cloc` ran slowly. `cloc` gives each
  pass of a diff ten seconds and reports a wrong count when one runs out, as
  much as all the code and comments of the new file as added, with no error
  that clocwork, which runs it quietly, could see. It is now run with no limit
  on a diff pass, so a diff of a very long file of repeated lines, such as a
  lock file, can take minutes where a pass used to be cut off after ten seconds
  and the file counted wrong. Its separate limit on taking the comments out of
  one file still applies; when that runs out, a file's code is counted as
  comment: its net lines stay right, though its added and removed lines can be
  as much as the whole file.

- On macOS, a commit with more than 1,000 changed files on one side, before or
  after, lost those past the first 1,000: `cloc` joins its archives of the
  changed files with `tar -A`, which the `tar` of macOS does not have. A
  commit that changes more than 1,000 files is now measured in runs of at most
  1,000 files, with both names of a renamed file in the same run, unless one
  of its file names cannot be listed for `cloc` (a name outside printable
  ASCII, or with a quote or a backslash, among others), when it stays in one
  run as before.

- A cache written by an earlier release may hold rows from either fault. It is
  checked on the first run: a row is kept when its commit changes no more than
  1,000 files and its net lines per language equal git's own count of the
  commit, the others are measured again, and rows of commits outside the
  analysed history are dropped. On a history where every row passes, this
  costs no `cloc` run.

## [0.5.0] - 2026-11-29

### Added

- The token archive records the effort each turn ran at. It is version 3
  now: per day, agent, model and effort. A bucket holds the four counters
  and may also hold its turns, and the cache writes split by how long the
  cache keeps them (`write_5m`, `write_1h`) where the log gives them. Only
  Claude Code's transcripts record either the effort or that split today;
  every other agent's tokens are filed under the effort `unrecorded`. A
  version 1 or 2 archive is read and converted without changing a count,
  and the first save over it keeps the old file once beside it, as
  `token_usage.v1.json` or `token_usage.v2.json`. A save that would lower
  any agent's total for any day is refused with an error and writes
  nothing. An older clocwork refuses a version 3 archive with an error, as
  it does any version it does not know, so a workspace shared with one needs
  it upgraded.

- Claude Code's tokens are tied to the commits they led to. A commit made in
  a session is found by its author time, which survives an amend or a
  rebase, and the tokens of the turns that led to it are archived under
  `commits`, in the record of each turn's own UTC day. Each commit they are
  tied to gets them (see Changed), met by its hash or, once rewritten, by an
  author time that is one archived tie's alone and one commit's that no hash
  met, and the rule that decides whether a scan replaces an archived record
  compares them. Only a day whose transcripts are still on disk when this
  release first scans it can hold ties, which is why they are archived:
  transcripts expire.

- The page shows a table, "Tokens by model and effort", under the token
  chart: a row per model and effort, and per agent when there are several,
  with its tokens measured and estimated, how many of them are estimated, the
  tokens in a response where the log counted responses, and the cost at list
  prices. Tokens whose effort was not recorded are divided across efforts in
  the proportions the same model's recorded tokens show, else its family's,
  else its agent's, counter by counter, and counted as estimated; an agent
  that records no effort keeps one row per model. The effort has no price,
  so this moves no cost. In the commit table, the Tokens cell's tooltip says
  what a commit's tokens cost and, for a commit tied to its session, how
  many of them are tied to it and how many it got by lines changed.

- The tokens block of `full_commit_data.json` carries `by_model`, the
  table's rows, `tied_tokens` and `tied_commits`, and
  `unpriced_estimated_tokens`, the estimated tokens of models the price
  table does not know. Each commit carries `tokens_tied` and `cost_usd`.

- A `run` that replaces an output written under older token rules prints a
  token review once, after its summary, when either output holds measured
  tokens: the archive it read, how much of it records the effort and the
  cache lifetime, how many commits are tied to their sessions and with how
  many tokens (when any are), and the estimated tokens, the measured and
  lifetime cost estimates and the unpriced tokens before and after, with the
  estimated tokens no price covers when there are any. `-q` prints nothing,
  so a quiet first run consumes it. The tokens block of
  `full_commit_data.json` now carries a `method`, the version of the rules
  its figures were computed under, which is how a run knows the output it
  replaces is an older one; it is 3 in this release. An output that carries
  no `method`, as every earlier release's does, is reviewed as method 1.

### Changed

- A commit's tokens are the tokens tied to its own session plus its share of
  the rest of its agent's day, where they were its agent's day split across
  its commits by lines changed. The rest goes model by model: each model's
  tokens go, by lines changed, to that day's commits whose trailer credits
  that model, or to all the agent's commits that day when none does. A tied
  commit gets its tied tokens whatever its trailer says, a commit with no
  trailer included, and that does not change whether it counts as
  AI-assisted.

- A day nobody measured is estimated commit by commit, each commit at the
  tokens per line changed, by model, effort and counter, that the commits
  giving the same name in their trailer were given on the measured days,
  where every commit of an agent was estimated at the agent's one rate. A
  name whose commits were given none there borrows the rate of the commits
  there that name a model of its family, when those were given any, with the
  tokens of the model each names under its own model, and failing that takes
  the rate across all the agent's commits; one factor per agent keeps that
  rate at its measured tokens over the lines its commits changed on the
  measured days. A name's own rate counts in proportion to the lines its
  commits changed there: it is blended with the rate of its family's other
  names, or else the rate across all the agent's commits, as if that had
  been measured over 1,000 lines more, or a hundredth of all the agent's
  measured lines if that is more, so below about that many lines it leans
  mostly on the wider rate, and its own tokens count once. A family's rate
  is blended with the rate across all the agent's commits the same way. Each
  estimated commit is priced model by model at the list prices in force on
  its own day, and the lifetime cost is the measured cost plus what the
  priced estimates cost, where it was the measured cost scaled up by the
  estimated tokens. None of this moves the measured cost beyond the last
  digit of the float, its sum now being built in a fixed order; the changes
  to cache writes and to prices below can move it. The run summary's token
  line gives the rate as `per AI line on measured days`, since no single
  rate made the estimate. Its line on the agents no logs cover says their
  commits get no share of a day and no estimate, where it said they carry no
  token figure, since a tie can give one of them a figure; and the page's
  Tokens card gives its rate per commit given measured tokens, where it said
  per AI-assisted commit, since a tied commit need not be one.

- For an existing workspace, the estimate and the lifetime cost can move
  either way. An older model whose commits were given no tokens on the
  measured days is estimated at the rate of the commits there that name a
  model of its family, when those were given any, blended with the measured
  window's rate, which counts the more the fewer lines those changed, rather
  than at the measured window's rate alone, and the main tokens of that
  family rate are priced at its own list prices, a sub-agent's helper models
  keeping theirs; otherwise it is estimated at the rate across all the
  agent's commits, as before, and priced as the models whose tokens those
  commits were given on the measured days, or as every model the agent's
  archived records hold when none of those commits was given a token. Opus 4
  and 4.1 list at three times the price of Opus 4.5 to 5, for one. Estimated
  tokens of a model the price table does not know, which is every Claude 3
  model today, are left out of the lifetime cost and counted as
  `unpriced_estimated_tokens`, where before every estimate was priced at the
  measured mix.

- Cache writes are priced by how long the cache keeps them: on a Claude
  model, 1.25 times the input price for five minutes and 2 times for one
  hour, where every write was priced at the one-hour price. A write whose
  lifetime the log does not say, which is every write of every agent but
  Claude Code and some of its own, is priced at the share of that model's
  recorded writes that live five minutes, else its family's, else that of
  the agent's whole archive, and at the one-hour price when none is
  recorded. A cost estimate can come out lower than before as a result.

- A scan whose record for a day and agent holds as many tokens as the
  archived one replaces it when it ties at least as many tokens to commits;
  before, only a larger record replaced it. A day converted from an older
  archive now takes the efforts its logs show while they still hold all its
  tokens, and a scan of the same turns that ties fewer tokens to commits
  leaves the ties already archived alone.

### Fixed

- Claude Sonnet 5.5's cache reads are priced at 0.10 US dollars per million
  tokens, as its pricing page lists, not 0.20. The page dates no price
  change, so the corrected price applies to every archived day.

- Claude Fable 5.2, Claude Mythos 5.2 and Claude Haiku 5.5 are priced at
  their own list prices. Fable 5.2 and Mythos 5.2 were priced as Fable 5 and
  Mythos 5, which cost more, and Haiku 5.5 was reported as unpriced. Haiku
  5.5 is priced at its rate for prompts up to 100,000 tokens only, because
  the archive holds daily sums, not the size of each prompt, so its cost is
  a lower bound where its prompts ran longer.

## [0.4.0] - 2026-10-01

### Added

- The page opens with how much of the repository is AI: the share of the
  code at HEAD that came from AI-assisted commits, the share of commits
  that are AI-assisted, the share of pull requests that hold one, and the
  tokens, measured plus the estimate for the days the logs do not cover,
  each with its count and a sparkline of the share per month, and the
  first as the page's headline. The code share comes from a
  new blame pass: one `git blame` per file cloc counted at HEAD, run in
  parallel and cached by blob and path beside the cloc cache. A workspace
  analysed by an earlier release, or a run whose blame pass failed, shows
  the share of code lines added in AI-assisted commits instead, labelled
  as such. Pull requests now hold the commits their merge brought in,
  recorded per commit in `full_commit_data.json` as `pr`.

### Changed

- The summary tiles under the opening figures are smaller, and the
  AI-assisted tile among them is gone, its figure being the headline.

## [0.3.0] - 2026-09-29

### Added

- Claude Code sessions started in the repository's linked worktrees, or at
  the path the repository had before it was moved, are read. Claude Code
  files a session under the directory it was started in, so these were never
  counted. The workspace's `clocwork.json` now keeps `session_paths`: the
  repository's current path, every worktree `git worktree list` has shown on
  any run, so a worktree removed after a run saw it is still read, and every
  path a run has seen the repository at. A workspace from before this
  release also gets the path it was made for, when the repository has moved
  since. Each carries the UTC days it was the repository's: the main
  checkout, and the checkout a run is made from when that run first records
  it, from any day; a worktree from its creation, or from the first run that
  saw it when its creation day cannot be read; and any path up to the first
  run that no longer finds it. Only sessions on those days count, so a path
  reused by another repository after that run adds nothing, unless the
  repository later moves back to it, which reopens it for every day. Only
  git's own list and the recorded paths enter it, never a directory that
  merely shares the repository's name.
- The page shows commits and pull requests per month: the most and the
  fewest in a month, each with its month, and the average. The fewest and
  the average are over full months, a month without commits counting 0,
  so a history's partial first and last months do not pass for its
  quietest. Pull requests are counted from GitHub merge commits and from
  squash-merge subjects ending `(#N)`. The figures come from the commits
  the page already holds, so a workspace analysed by an earlier release
  shows them after `clocwork render`.

## [0.2.1] - 2026-09-29

### Fixed

- Claude Code's sub-agent transcripts are read. Claude Code writes each
  sub-agent's turns under the session's `subagents/` folder, a workflow's
  agents under `subagents/workflows/<run>/`, rather than to the session's
  transcript, and none of them was counted: over one repository's last
  month they held a quarter of its tokens. A turn found in both a session's
  and a sub-agent's transcript counts once. The archive keeps the larger
  record for each day, so the next run raises every day whose total grows
  with them; a day whose transcripts have partly expired may already hold
  more and gain nothing, and fully expired days cannot be recovered. A
  transcript deleted while the scan runs is counted as unreadable instead
  of stopping it.

- Claude Opus 5.5 is priced at its own list price. It had no row in the price
  table and was priced as Claude Opus 5, whose cache reads cost two and a half
  times as much: for agent work, which is mostly cache reads, that nearly
  doubled its cost. Claude Sonnet 5.5, Claude Mythos 5.1 and Claude Mythos 5
  have rows of their own too; the Mythos models were reported as unpriced.

- A commit takes its token share from the UTC day it was made on. Every
  agent's usage is archived by UTC day, but commits were matched to it by
  their author's local date, so work done near midnight drew on, and
  estimated from, the wrong day's tokens. The commit table still shows the
  local date. A log timestamp written with an offset rather than `Z` is
  moved to UTC too; no agent read so far writes one.

- The Output per Line card is the output part of the rate the estimate is
  built on: the output tokens of the agents with a tokens-per-line rate,
  over the lines their own commits changed on their measured days. It used
  to divide every agent's output by every commit's lines on any day with
  token logs, so human commits and commits by agents whose logs are not
  read diluted it, and an agent whose tokens reach no commit (Gemini CLI,
  unless a commit credits it by hand) inflated it. Its caption now says
  "per line changed by agents on their measured days".

## [0.2.0] - 2026-09-22

### Added

- A run prints one line per phase with the time it took, the phase's
  warnings, a short summary and the page's path. On a terminal the output is
  coloured, with each warning under its phase's line, a live line saying
  what the phase is doing and a progress bar while cloc measures;
  redirected, it is plain lines, one fact per line. `-v`/`--verbose` also
  prints each phase's details and the per-language table. `NO_COLOR`, or
  `TERM=dumb`, turns the colour off. Ctrl-C prints `clocwork: interrupted`
  and exits 130. In redirected output the `Archive now …` line of
  `clocwork tokens` and the `Test code at …` line keep their wording, for
  scripts that read them.

- Token usage from Copilot CLI, read from `~/.copilot` (`COPILOT_HOME`).
  A session started on 1.0.69 or later is read from its per-call rows in
  `session-store.db`, each call on its own day; if a store is there but its
  rows are missing, the session is held back and the archive keeps what
  earlier runs gave it. An earlier session is read from whichever of its
  rows or its shutdown snapshots holds more, and a session with no store at
  all from its snapshots. The snapshots are cumulative, so only what each
  adds to the largest one before it is archived, and a resumed session is
  not counted twice. Its tokens land on commits with the trailer the CLI
  asks for by default,
  `Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>`.

- Token usage from Kilo Code, read from `~/.local/share/kilo` on every
  system (`$XDG_DATA_HOME/kilo`, plus any database `KILO_DB` names) by the
  OpenCode reader, since Kilo Code's store is OpenCode's. Each record is read
  under the rules of the OpenCode release that Kilo release carried.
  Commits whose trailer names Kilo Code are credited to it.

- Token usage from Qwen Code, read from `~/.qwen` (`QWEN_HOME`,
  `QWEN_RUNTIME_DIR`, and every directory an `advanced.runtimeOutputDir`
  setting names): the per-call records releases from 0.4.0 write, and the
  Gemini CLI format earlier ones wrote. Commits with the
  `Co-authored-by: Qwen-Coder <qwen-coder@alibabacloud.com>` trailer Qwen
  Code appends are credited to it; a trailer that only names a Qwen model is
  not.

- Token usage from Antigravity, from the conversation databases of the CLI
  (`~/.gemini/antigravity-cli`) and the IDE. A conversation is placed by the
  CLI log of the run that created it, then `history.jsonl`, then
  `conversation_summaries.db`, then the workspace the conversation records
  itself; one that none of them places is held back, and a run that finds
  any of the repository's conversations says how many were. The IDE's older
  encrypted `.pb` conversations are not read.

- Every token source has a colour of its own on the token chart, whichever
  other sources a repository has logs from. A source this version does not
  know takes a colour no known source uses.

- The page's footer names the clocwork build that rendered it
  (`by clocwork 0.2.0`, plus the commit when run from a clone), and
  `full_commit_data.json` records the build that analysed it as
  `summary.analysed_by`.

- The dashboard has a light and a dark theme, Solarized Light and Solarized
  Dark. A switch at the top right picks light, dark or the system's setting,
  which is the default; the browser keeps the choice. Text reads at 4.5:1
  (WCAG AA) or better in both themes wherever it sits: on the page, on cards,
  in agent names and first-appearance labels, in tooltips and the explanatory
  note, and on selected or hovered controls.

- Token usage from OpenCode, read from `~/.local/share/opencode` on every
  system (`$XDG_DATA_HOME/opencode`, plus any database `OPENCODE_DB` names).
  All four of its storage layouts are read — the `opencode*.db` databases,
  the experimental `session_message` table for sessions only it holds, and
  the two file stores older releases wrote — and a record the migrations
  copied between them is counted once. Sessions are tied to the repository
  by the SHA-1 of `origin`, by the id OpenCode caches in the git directory,
  or by the directory they ran in; a forked session's copied messages are
  not counted again. Commits are credited to OpenCode when their trailer
  names it, and to a separate "OpenCode GitHub agent" when they come from
  `opencode-agent[bot]`, whose logs stay on the runner.

- Commits co-authored by Antigravity are recognised. It writes no trailer of
  its own, and the ones people add agree on nothing but the word itself, so a
  `Co-Authored-By:` trailer naming "Antigravity" in its display name or its
  address, by the whole-word rule under Changed, counts as Antigravity —
  before Gemini, since such a trailer often names the Gemini model that ran.
  A trailer that names a Claude model is still read as that model, as
  `Cursor (Claude Sonnet 4.5)` always has been.

### Changed

- An agent's name is matched as a whole word in a `Co-Authored-By:` trailer's
  display name or address local part, or as a whole label of its domain,
  rather than as a substring anywhere in the line. A contributor whose
  address is at a company called Antigravity Drones is no longer credited to
  Antigravity, and `Codexterous` is not Codex. A workspace's
  `[agents].extra` rows are matched by the same rule, so a short `match` no
  longer spreads across longer words, and the built-in names are tried first,
  so an extra names an agent the table does not know rather than renaming one
  it does. An `[agents].extra` row whose `match` or `name` is blank is now a
  configuration error; under the substring rule such a row matched every
  trailer, and under this one it would match none. Whitespace around a
  `match` is ignored.

- Only a trailer's own address is read as its address. A second one, in
  another pair of brackets or in a note (`(was jane@opencode.ai)`), is
  dropped, and a domain written in a note is judged label by label like the
  address's own, so `(see antigravity-drones.example)` no longer credits
  Antigravity while `(via opencode.ai)` still credits OpenCode. A note that
  names an agent in words (`(via Codex)`) still does, now after a bare
  address too.

- The dashboard's colours are Solarized's, in both themes, so agents,
  first-appearance lines and token sources have new hues. An agent's table
  badge now always takes that agent's chart colour. The main chart's line is
  the text colour, which no agent has, so no commit's point hides in it.
  Every agent keeps the same colour on every chart and in every run: a fixed
  one for the agents in the page's colour table, and for any other one taken
  from its name, which two agents can share.

- The AI-Assisted tile shows the commit count, with its share of all commits
  on the line below. A tile's value never wraps; one too long for its tile
  is set smaller.

- The HEAD snapshot counts every copy of an identical file, as the history
  always has. A repository that keeps copies of a file sees its lines at
  HEAD rise by those copies.

- Symlinks are no longer counted, nor is any path that was a symlink at some
  point, in any of its commits. cloc counted a symlink in the history only
  when it arrived with its target, so HEAD figures could disagree with the
  history.

- First-appearance labels are opaque, and are stacked in rows so that none
  covers another. A label with no row left takes its short form (`Opus 4.8`
  becomes `O4.8`), and is left off if that finds no room either.

- On a chart too narrow for every first-appearance label, labels are placed
  from the right, so the newest agents keep theirs and a label gives way to
  one that ends further right. A label left off shows while the pointer is
  within a few pixels of its line, or after a tap on it. Two labels whose
  short forms would read the same (`Opus 5`, `Omni 5`) are never shortened.

### Fixed

- A rename that changes language no longer shows as drift between the
  history and HEAD. Where cloc counts either name and the two differ in
  language (`notes.txt` to `notes.md`, or a page whose comment lines cloc
  counts as code under its new extension), the whole file now leaves the old
  name's language at the rename and arrives in the new one's, so the old name
  keeps its own language even when it is created again. A renamed file with
  no extension counts under the language cloc gives its content. In a
  history with renames this costs one more cloc run, over both sides of
  every rename; if that run fails, a warning says so and those renames drift
  as before.

- A file cloc names against its extension (`CMakeLists.txt`, a script by its
  shebang) counts under that name in every commit, where it used to show as
  drift.

- A `Co-Authored-By:` trailer is read from its own line. An empty one used to
  take the next line of the message as its value, so `Co-Authored-By:`
  followed by "Codex wrote the tests" credited Codex; it now credits no one.
  Reading trailers no longer slows with the square of the message's length
  when blank lines follow the last one.

- A file with no extension (`Makefile`, `Dockerfile`, a script with a
  shebang) that is still in the analysed branch, or was renamed into it,
  counts under the language cloc gives it in every commit, where it used to
  count as `Other` and show as drift.

- The original Claude Opus 4 is priced at its own list price, $15 and $75
  per million input and output tokens; it was priced at Opus 4.5's, a third
  of that. Opus 4.5 to 4.8 each have a row of their own.

- A model id spelled the way a router or a cloud writes it is priced:
  `openrouter/openai/gpt-5.5`, Bedrock's `us.anthropic.claude-…-v1:0`,
  Vertex's `claude-…@version`, and Claude Code's `[1m]` suffix. An id with
  a router suffix such as `:thinking` names another price and stays
  unpriced.

- A `GIT_DIR`, `GIT_WORK_TREE` or other repository-selecting variable
  inherited from a hook or a wrapper no longer points git or cloc at another
  repository.

- The page no longer scrolls sideways at phone widths or after the window
  is narrowed.

## [0.1.1] - 2026-09-17

### Added

- A Homebrew formula: `brew install nicktoumpelis/tap/clocwork` installs
  cloc and the manual page with it.
- The README shows the top of the dashboard.
- Releases reach PyPI from a GitHub Actions workflow with trusted
  publishing, which uploads the files attached to the GitHub release.

### Fixed

- On a GitHub or GitLab repository whose path contains `bitbucket.org`,
  commit links used Bitbucket's `/commits/` form, which opens the history
  from that commit rather than the commit. The form now follows the remote's
  host alone.

## [0.1.0] - 2026-09-16

First public release.

### Added

- `clocwork [REPO]`: analyses a git repository's whole history into a
  dashboard in a sibling workspace (`<repo>-stats`).
  - Every commit is measured with `cloc --git --diff`, cached per file, and
    reconciled against a `cloc` snapshot of HEAD.
  - `cloc` runs once per CPU core by default (`--jobs`), and
    `--max-commits` spreads a long history over several runs.
  - `cloc` 2.06 or later is required. An older one is refused, because it
    lists file extensions in a form clocwork misreads.
- Lines per language and per type (code, comment, blank) at every commit,
  and the test-code share at the tip of the analysed branch.
  - Built-in test-path rules cover common ecosystems.
  - `clocwork.toml` can add to the rules, exclude from them or replace them.
- AI-assisted commits, read from `Co-Authored-By` trailers, with the date
  each agent, and each Claude model, first appeared.
  - Any Claude model is recognised, as are Copilot, Cursor, Codex, Devin,
    aider, Gemini and Gemini Code Assist.
  - `[agents].extra` names anything else.
- Token usage from Claude Code, Codex CLI and Gemini CLI logs.
  - It is archived per day, agent and model in `token_usage.json`, which no
    run shrinks.
  - Days without logs are estimated from each agent's own tokens-per-line
    ratio.
  - Usage is priced at API list prices, and its electricity is estimated.
  - `clocwork tokens` archives without analysing, for use from cron.
- `clocwork render` re-renders an existing workspace.
- `clocwork.json` is a workspace identity guard: a run against a different
  repository is refused.
- Every number, date and unit on the page is formatted for a region locale.
- A `clocwork(1)` manual page.

[Unreleased]: https://github.com/nicktoumpelis/clocwork/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/nicktoumpelis/clocwork/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/nicktoumpelis/clocwork/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/nicktoumpelis/clocwork/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/nicktoumpelis/clocwork/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/nicktoumpelis/clocwork/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/nicktoumpelis/clocwork/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/nicktoumpelis/clocwork/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/nicktoumpelis/clocwork/releases/tag/v0.1.1
[0.1.0]: https://github.com/nicktoumpelis/clocwork/releases/tag/v0.1.0
