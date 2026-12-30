# Updating the vendored XMage engine

The engine in this tree is based on [magefree/mage at 3be7f624c3](https://github.com/magefree/mage/commit/3be7f624c3b3154d96cc4ba8433f24c8c4cf835e) (1.4.64, December 27, 2026).
This refresh used the previous import [xmage_1.4.61V1](https://github.com/magefree/mage/tree/xmage_1.4.61V1) (`105d560ece2939d03fe6d052d3479a91c04ca4b2`) as its merge base.

In 1.4.64, XMage routes draws, mulligan decisions and land plays through `informPlayers`.
These messages now appear in our server event log and advance `game_seq`.
Snapshot IDs derived from the sequence change as well.
Mana abilities now fire activation events, so the bridge includes them in game history.
These changes start harness epoch 61.
Check those events against `server_game_events.jsonl` when comparing replays.

## Repeat the merge

Start on a clean mage-bench branch. The next base is the exact upstream commit imported here.
Use a temporary bare repository so upstream history stays out of the fork.
The commands below require Git with `merge-tree --merge-base` support.

```bash
mkdir -p tmp
scratch=$(mktemp -d "$PWD/tmp/xmage.XXXXXX")
base=3be7f624c3b3154d96cc4ba8433f24c8c4cf835e
fork=$(git rev-parse HEAD)
objects=$(git rev-parse --path-format=absolute --git-path objects)
git init --bare "$scratch/upstream.git"
(
    set -e
    cd "$scratch/upstream.git"
    git fetch --depth=1 --no-tags https://github.com/magefree/mage.git \
        "$base" refs/heads/master:refs/heads/master
    git log -1 --format='%H %cs %s' master
    export GIT_ALTERNATE_OBJECT_DIRECTORIES="$objects"
    git diff --stat "$base" master > ../upstream.stat
    git diff --stat "$base" "$fork" -- 'Mage*' Utils repository pom.xml > ../fork.stat
    git merge-tree --write-tree --merge-base="$base" "$fork" master > ../merge.txt || test "$?" = 1
    tree=$(head -1 ../merge.txt)
    git diff --no-renames --binary "$fork" "$tree" -- 'Mage*' Utils repository pom.xml > ../engine.patch
)
```

Inspect `upstream.stat`, `fork.stat` and `merge.txt` in the scratch directory.
Check for new root modules and build requirements outside the selected paths.
Keep the fork's workflows, developer setup and top-level Makefile separate from the engine import.
Review the patch, then apply it with `git apply --index "$scratch/engine.patch"`.
This stages a tree containing conflict markers, so review the conflict list even if `git status` reports no unmerged paths.
Manually resolve collisions, check the automatic merges and stage the resolutions.
Run `git grep -n '^<<<<<<< ' -- 'Mage*' Utils pom.xml` and inspect the full staged diff.
Update the base in these instructions for the following import.

## Integration checks

- Keep the Java 21 build and align the bridge and observer parent versions with the root POM.
- Preserve the per-session ordered callback writer and copy each broadcast per recipient.
  Upstream can queue a batch before flushing. A subsequent direct callback must preserve that order.
- Keep observer and player views tied to the same game state and sequence number.
  Off-thread views use the last stable game snapshot, including the sequence captured at publication.
  Use `copyForView` for both snapshot and render copies. Ordinary simulation copies clear undo bookmarks.
  Register the game controller before publishing the DUELING table state.
  Preserve `PlayerView.hasLost()` so the bridge can tell who lost even if game chat arrives after the final view.
- Preserve the failed-game outcome on critical errors. Upstream can select a technical winner to advance tournaments.
  The benchmark closes the match, logs a terminal error and rejects the failed game during export and tournament scoring.
- Keep explicit printing requirements in Arena and plain-text deck imports. A name-only entry may use the preferred printing.
  A missing set or collector number, including an unmatched suffix, must produce an import error.
- Keep watch failures structured through `WatchResult`. Apply upstream spectator access rules without exposing ban details to players.
- Open the human response window before prompting the client. Resetting answers must preserve asynchronous commands.
  Check for abort under the response lock before waiting, including cancellation during the starting player prompt.
- Keep the game service's loopback server startup and packaged plugin loading working without a desktop distribution.
- Give each game worker an independent random stream. Keep seat order fixed when initial shuffling is disabled.
  Isolate simulated shuffles and rolls, including search setup on the game thread.
  Keep MAD's node budget on each search tree, including pruned branches and triggered abilities.
  Recognize both AI worker types as simulation threads and join Monte Carlo searches before merging their trees.
- Check the game event collector, bridge event cursors, short IDs, deterministic test decks, oracle text and hidden information.
  Assess whether any changes to priority or tool semantics require a harness epoch update.

## Verification

Use a separate Maven repository per worktree and Java 21.
Run these commands sequentially. Maven replaces class files and service artifacts during compilation.

```bash
make build
make check
make test
make test-golden
make run
```

Exercise newly imported cards with targeted tests from `Mage.Tests`.
Investigate changed decisions or sequence numbers before regenerating any fixtures.
Confirm the CPU duel actually finishes with a recorded result and inspect the server and observer logs.
