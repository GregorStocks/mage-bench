# Reviewing goldens on GitHub

Make the review possible from the PR alone. Put the verdict in the PR
description. Use a table or `<details>` there for small comparisons. For
larger ones, link to a rendered report in the PR's **Artifacts** tab.
Reviewers should never need a checkout, a local server or an Actions download.

## Compare the whole change

Use the merge base with the PR's target branch and the exact head being
submitted. For `master`, start with `git diff --stat origin/master...HEAD -- tests/golden`.
Recompute on each push, including fixes made during review.

- Account for added, removed and renamed cases. Parse both revisions of
  `tests/golden/exports/*.json5` with `magebench.common.json5_utils.loads_json5`.
  For each game, compare server `actions` in order and full snapshots at
  matching `seq` values.
  Count added and removed sequences separately. Explain the first meaningful
  change, including any shift in sequence numbers.
- Inspect both seats' `tool_call` events. Count each call with
  `success: false`, `error` or `error_code` once. Valid results can omit
  `success`. Review warnings separately. For each rejection identify the scenario,
  seat, pending decision, arguments and error. Fix unexpected rejections
  before accepting a regenerated baseline.
- For logging or export changes, match every call in `seat-0-mcp.jsonl`
  and `seat-1-mcp.jsonl` to exactly one exported event in the same run.
  Match by seat and raw `seq` → `mcp_seq`. Check tool, arguments, result and
  `game_seq`. The live export stores the result as a JSON string. The fixture
  has the parsed object. Several calls can share a `game_seq`. Investigate
  missing calls, `rpc_error` and MCP `isError` even if exported failure
  counts are zero.
- Explain changes to the pilot prompt and blunder decisions separately
  from gameplay. Group repeated formatting changes for display only.
  Preserve the exact JSON5 comparisons.

## Write the verdict

State what changed in the game, what stayed the same, and what the tests
actually verified. Quantify failures before and after. Distinguish newly
visible errors from errors caused by the change. For example, the
[#1617 retrospective](https://github.com/GregorStocks/mage-bench/pull/1617/artifacts/1)
found the following despite 71,903 changed fixture lines.

> **Golden review** · Seven rejected MCP calls in five games. Four were
> already visible. Recording the opponent exposed three more attempts to
> select a blocker at a confirmation prompt. All 15 action histories and
> all 464 prior snapshots matched. The exports added 47 snapshots.

## Attach a large comparison

When publishing a report is in scope, use a self-contained HTML file with
the compared revisions, affected games, before/after state and expandable
evidence. Escape fixture content, exclude service credentials and private
logs, and test the report with networking disabled. Keep the summary in the
description so it is readable without enabling GitHub's preview.

Once the PR exists, use the [PR artifacts API](https://docs.github.com/en/rest/pulls/artifacts)
with a stable name. Set `pr` to the PR number, `report_head` to the full commit
ID used to build the report, and `report` to its file path. Refresh the
same artifact for each new head and link it in the PR description.

```bash
(
  set -euo pipefail
  : "${pr:?Set the PR number}" "${report_head:?Set the report commit}" "${report:?Set the HTML path}"
  if [[ ! -s "$report" ]]; then
    echo "Missing or empty report: $report" >&2
    exit 1
  fi
  endpoint="repos/{owner}/{repo}/pulls/$pr"
  info=$(gh api "$endpoint")
  if [[ $(jq -r '.head.sha' <<<"$info") != "$report_head" ]]; then
    echo "PR head changed. Rebuild the report." >&2
    exit 1
  fi
  version="X-GitHub-Api-Version: 2026-03-10"
  number=$(gh api -H "$version" --method PUT "$endpoint/artifacts/golden-review" \
    -f type=embedded_html -f commit_oid="$report_head" -F "body=@$report" --jq '.number')
  gh api -H "$version" "$endpoint/artifacts/$number" |
    jq -e --arg sha "$report_head" --rawfile html "$report" \
      '.artifact | .commit_oid == $sha and .body == $html' >/dev/null
  printf '%s/artifacts/%s\n' "$(jq -r '.html_url' <<<"$info")" "$number"
)
```

If the tab is hidden, GitHub's [preview settings](https://docs.github.com/en/pull-requests/reference/pull-request-artifacts)
are under **Profile picture → Feature preview → Pull Request Artifacts**.
