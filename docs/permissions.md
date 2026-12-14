# What board sessions may do

Before a session starts you can see where it runs and what it may read, change and send: in Settings → Agents
("What agent sessions can do") or with `tandem permissions` (`-p NAME` for a project, `-p all` for the board).
This page lists the actual limits and the ones the agent CLIs cannot enforce.

## Who can do what

| job | Claude Code | Codex |
|---|---|---|
| Implementation, rework, a step that may change code | its own git worktree; commits and pushes with your `gh`/`glab` login; merge commands are denied | its own git worktree; may push with your login; **nothing denies merging** except the instructions |
| AI review | the project folder as checked out; may write only `.tandem/**` (its rules); reading commands, `gh` and `glab`; commits, pushes, approving, closing and merging are denied | a throwaway git worktree in the board folder, removed when the session ends; cannot commit (the repository's `.git` is not writable); **any command with your login** (see below) |
| A step that only checks | the project folder; file edits denied; other commands pass the permission mode's check; commits, pushes, approving and merging denied | as AI review |
| Prioritization | only `tandem`, `Read`, `Grep`, `Glob`; nothing outside the board | as AI review |

Every session:

- reads the project and, in practice, any file your user can read: neither CLI limits reading;
- writes to the board through `tandem`. Claude Code reaches the board folder only through `tandem` (file edits there
  are not allowed to sessions that only read); Codex has the board folder writable, since `tandem` needs it inside
  the sandbox;
- in a terminal window, asks you before a command outside its list instead of being refused.

## Limits that are not hard

- **Denied commands are matched by their text.** Claude Code denies `git push`, `gh pr merge`, `gh api` calls to the
  merge endpoints (`pulls/N/merge`, `mergePullRequest`), `gh pr review --approve`, `glab mr approve` and similar, but a call written another way could slip through. The hard limit is the token.
- **`gh` and `glab` use your login.** Start `tandem serve` with `TANDEM_REVIEW_GH_TOKEN` (GitHub) or
  `TANDEM_REVIEW_GITLAB_TOKEN` (GitLab) set to a token that may only read and comment (a fine-grained GitHub token
  with *Pull requests: read and write* and *Contents: read*; a GitLab token of a Reporter). Sessions that must not
  push or merge get it as `GH_TOKEN` / `GITLAB_TOKEN`; implementation and rework keep your login.
- **Codex cannot deny commands at all.** A Codex session that should only read and comment (AI review, a checking
  step, prioritization) does not start until you decide: set a reviewer token, choose Claude Code for the project, or
  tick "Allow anyway" in Settings → Agents (`tandem settings set agent.accepted_gaps '["codex_forge"]'`). Until then
  the task goes to the column for failures and is assigned to you, with the reason.
- `bypassPermissions` turns the checks off for implementation and rework: treat such a session as able to run
  anything on your computer.
