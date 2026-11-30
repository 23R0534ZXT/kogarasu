---
name: differential-review
description: Review a Git diff, commit, or pull request for security regressions, weakened safeguards, affected callers, and gaps in test coverage. Use for defensive review of code changes.
---

# Differential security review

Adapted from [Differential Review by Trail of Bits](https://github.com/trailofbits/skills/tree/149d7b21f4067765b82e67029730b42d228ef4b4/plugins/differential-review). Licensed under [CC BY-SA 4.0](LICENSE).

1. Identify the base and head revisions. Read the complete diff, including deletions, configuration, and tests.
2. Prioritize changes to authorization, input validation, secrets handling, external calls, cryptography, and failure behavior. State the safeguard or expectation that each change affects.
3. Read the surrounding code and follow affected callers. Use Git history to understand why a changed safeguard was added and whether the diff reintroduces a previously fixed issue.
4. Review coverage for the changed behavior and its callers. Run relevant existing tests when available and record the results. Identify missing tests for the expected safeguard.
5. Report findings in severity order with the changed file and line, supporting evidence, affected behavior, and a concrete defensive remediation. State which parts of the diff or environment could not be verified.

Provide the review in the format requested by the user. When the review finds no actionable issues, summarize what was checked and identify any remaining coverage gaps.
