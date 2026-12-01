# vmctl-ops

`vmctl-ops` is a post-install operational skill for an agent. It tells the
agent what to do **after `vmctl` is already installed**: run the health
gate, run one safe smoke lifecycle cycle, clean the test artifacts up and
report the result.

The execution contract — the runtime context, the safety constraints, the
procedure and the report format — is in **[SKILL.md](./SKILL.md)**. This
page is the publication and installation page; it does not repeat the
procedure.

## What it covers

- the health gate (`mode`, `preflight`, `doctor`, `list --all`)
- a smoke create/status cycle on a test VM
- the cleanup of the test VM (delete and purge)
- the check for residual state, and the recovery when there is any

The smoke test creates a fresh guest-login keypair in a private temporary
directory owned by the runtime user. It keeps the private half through
`vmctl create`'s SSH readiness check, removes the key material when `create`
exits on success or failure, and does not reuse the ESXi/helper keypair. The
executable commands are in [SKILL.md](./SKILL.md).

It does not install `vmctl`, does not manage the accounts or the roles of
the ESXi host, and does not provision VMs with names that are not test
names.

## Installation source

- Repository: <https://github.com/bashrusakh/vmctl>
- Latest release page: <https://github.com/bashrusakh/vmctl/releases/latest>

Use the release page above to avoid hardcoding a tag.

## Install the skill

Recommended, pinned to a reviewed commit:

```bash
hermes skills install https://raw.githubusercontent.com/bashrusakh/vmctl/13f3833098d1e79c6fad26e85f9efe3c38fa59e3/skills/devops/vmctl-ops/SKILL.md
```

Alternative, pinned to a release tag after review:

```bash
hermes skills install https://raw.githubusercontent.com/bashrusakh/vmctl/v0.1.6/skills/devops/vmctl-ops/SKILL.md
```

Avoid `--yes` unless the exact URL content has already been reviewed and
approved.

### Which release, and what it enforces

The published tags are `v0.1.0`, `v0.1.1`, `v0.1.2`, `v0.1.4` and `v0.1.6`.
The release-tag example above points at **`v0.1.6`**, the latest published
release and the one the repository README and the bootstrap guide point at.

**Compatibility boundary:** the skill of `v0.1.6` — and the pinned commit
above, which is an ancestor of it — runs the **health gate** in the
`vmctl-runner` runtime context, but its create/status/delete/purge/recover
phases still use a bare `vmctl`. The rule of the current file extends the
runtime context to the lifecycle commands as well, and it ships with the
next release. Until that release is published, install the skill from a
reviewed commit of `main` if the lifecycle phases have to run in the runtime
context:

```bash
hermes skills install https://raw.githubusercontent.com/bashrusakh/vmctl/main/skills/devops/vmctl-ops/SKILL.md
```

`main` moves, so review the content before approving it.

## Use it in a session

- Load it explicitly: `/skill vmctl-ops`
- Or ask naturally: "run post-install smoke for vmctl"

## Files

- [`SKILL.md`](./SKILL.md) — the executable skill instructions: the scope, the
  safety constraints, the runtime context, the procedure and the report
  format
- `README.md` — this publication and installation page
