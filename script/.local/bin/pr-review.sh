#!/usr/bin/env bash
set -euo pipefail

repo="sysprog21/codetrial"
pr="${1:-}"
mode="${2:-}"

if [[ ! "$pr" =~ ^[0-9]+$ ]] ||
    [[ -n "$mode" && "$mode" != "--all" ]] ||
    (($# > 2)); then
    echo "Usage: $0 <PR_NUMBER> [--all]" >&2
    exit 1
fi

# PR information
gh pr view "$pr" -R "$repo" \
    --json title,url,headRefOid,reviewDecision \
    --jq '"# \(.title)
URL: \(.url)
HEAD: \(.headRefOid)
Review: \(.reviewDecision // "NONE")"'

# Review summaries: only show decisions or comments with content
if [[ "$mode" == "--all" ]]; then
    printf '\n===== REVIEW SUMMARIES =====\n'

    gh api --paginate \
        "repos/$repo/pulls/$pr/reviews?per_page=100" \
        --jq '
            .[]
            | select(
                .state == "APPROVED"
                or .state == "CHANGES_REQUESTED"
                or ((.body // "") | length > 0)
            )
            | "[\(.state)] @\(.user.login // "unknown")
\(.body // "")
\(.html_url)
"
        '
fi

# Review threads
printf '\n===== REVIEW THREADS =====\n'

if [[ "$mode" == "--all" ]]; then
    filter='.'
else
    filter='select(.isResolved == false)'
fi

threads="$(
    gh api graphql --paginate \
        -F number="$pr" \
        -f query='
query($number: Int!, $endCursor: String) {
  repository(owner: "sysprog21", name: "codetrial") {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $endCursor) {
        nodes {
          isResolved
          isOutdated
          path
          line
          originalLine
          comments(first: 100) {
            nodes {
              author { login }
              body
              url
            }
          }
        }
        pageInfo {
          hasNextPage
          endCursor
        }
      }
    }
  }
}' \
        --jq "
            .data.repository.pullRequest.reviewThreads.nodes[]
            | $filter
            | \"[\\(if .isResolved then \"RESOLVED\" else \"OPEN\" end)] \\(.path):\\(.line // .originalLine // \"?\")\",
              (.comments.nodes[] |
                \"@\\(.author.login // \"unknown\"): \\(.body)\n\\(.url)\n\")
        "
)"

if [[ -n "$threads" ]]; then
    printf '%s\n' "$threads"
else
    echo "No unresolved review threads."
fi

# General PR comments (full history mode only)
if [[ "$mode" == "--all" ]]; then
    printf '\n===== PR COMMENTS =====\n'

    gh api --paginate \
        "repos/$repo/issues/$pr/comments?per_page=100" \
        --jq '
            .[]
            | "@\(.user.login): \(.body)
\(.html_url)
"
        '
fi
