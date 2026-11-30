# Codex development skills

Codex Cloud discovers these skills when a task checks out a branch containing this directory. Start a new task after updating the branch and check that Codex lists `systematic-debugging` and `verification-before-completion` among the available skills.

Use the repository's existing development commands and environment instructions when running a skill. Playwright needs Node.js and browser access. The GitHub CI skill needs an authenticated `gh` with access to the pull request and its checks. Multi-agent workflows depend on the tools available in the task.

## Upstream sources and licenses

- **Superpowers** by Jesse Vincent, [revision `22f0b46`](https://github.com/obra/superpowers/tree/22f0b463e7a5e579904dd6211a520321035526f7), under the [MIT License](LICENSE.superpowers). The imported skills refer to each other by repository skill name. The `using-superpowers/references/` directory supports those skills.
- **OpenAI Skills**, [revision `49f948f`](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431). `playwright`, `security-best-practices`, and `gh-fix-ci` retain their individual license files and any upstream notices.
- **Differential Review** by Trail of Bits, [revision `149d7b2`](https://github.com/trailofbits/skills/tree/149d7b21f4067765b82e67029730b42d228ef4b4/plugins/differential-review), under [CC BY-SA 4.0](differential-review/LICENSE). The repository version adapts the workflow for defensive review of code changes.
