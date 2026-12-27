# Version numbers

The project has one number, such as 1.2.0. It is in the file `VERSION`, and `CHANGELOG.md` says what is new in each version. Both are part of
what is installed on a box. The app shows them in Settings > Updates and Settings > About.

## Which number to raise

- **patch** (1.2.0 -> 1.2.1): something was repaired, and nothing is new.
- **minor** (1.2.0 -> 1.3.0): something is new or looks different.
- **major** (1.2.0 -> 2.0.0): the user has to do something after the update, for example set something again.

Raise it once for each merge into `main`, also for a small one. Then every version that a box gets has its own number.

## How to raise it

1. While you work on the branch, write what is new in `CHANGELOG.md`, below `## Unreleased`. One line starts with `- `. The people who
   use the box read it: say what they notice, in plain words, and not how it was done. The app shows the text as it is, so no `**` and no links.
2. When the branch is reviewed and ready, bring the newest `main` into it, and raise the number:

   ```bash
   git fetch origin && git merge origin/main
   ```

   ```bash
   tools/bump_version.py minor
   ```

   It writes `VERSION`, gives the notes their number and the date of today, and makes a commit. It refuses when there are no notes or a
   line that the box would not show, when something is not in a commit, when `main` had newer commits at the last `git fetch`, and when the
   branch has raised the number already.

   Did another branch take the same number first? Then `CHANGELOG.md` has a conflict when you merge `main`. Put your own notes back below
   `## Unreleased`, end the merge, and raise the number again.
3. Merge the branch into `main` with `git merge --no-ff`, and push `main`. Without `--no-ff` the merges of before are no longer in the
   straight line of `main`, and boxes would call those releases test versions.
4. Give the merge its tag, on `main`:

   ```bash
   tools/bump_version.py --tag
   ```

   It prints the command that puts the tag on GitHub. The boxes do not need the tag; it is for finding a version later.

The command never pushes. It is only for the developer's computer, and is not installed on a box.

## What a box makes of it

- **Check for updates** fetches the branch into the project folder without changing its files, and reads `VERSION` and `CHANGELOG.md` from there
  (`git show`). The screen shows the notes of every number that is newer than the installed one.
- **A release** is a commit that brought a new number to `main` (or to `stable`, which a box from an SD card image can follow). For a merge that is
  the merge itself. It is called by its number: "1.2.0".
- **Every other version** that has a number is a test version: "1.2.0 (test version a1b2c3d)". So a branch for tests, and a merge that forgot to
  raise the number, can be installed too, and are told apart. Without new notes the screen shows the titles of the commits.
- **A version from before 1.0.0** has no number. It is called by its commit.
- `version.json` of an installed version still has only `id`, `commit` and `subject`. Do not add anything to it: older programs take a
  version with more in this file for damaged, and could not go back to it. The record of the last update has only commits for the same reason.

The code is in `dac/release.py` (the two files), `dac/setup/source.py` (reading them, `releases()`) and `dac/updates.py` (what the app gets).
