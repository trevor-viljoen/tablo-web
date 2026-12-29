# Releasing

| Image tag | When it changes |
|---|---|
| `latest` | On each release |
| `0.4.0` | Never, once released |
| `0.4` | On each 0.4.x release |
| `edge` | On each merge to `main` |
| `sha-…` | Never; one for each merge |

## With each pull request

If people who run tablo-web would notice the change, add a line to `CHANGELOG.md` under `## Unreleased` (add that heading at the top if it isn't there). Update the README if it describes what changed.

## Making a release

1. Choose the version. Before 1.0, raise the middle number for new features or anything people must act on, and the last number for fixes.
2. In a pull request, rename `## Unreleased` in `CHANGELOG.md` to the version, such as `## 0.4.1`, and add a link to the code changes. Preview the notes with `.github/release-notes.sh v0.4.1`.
3. Once it's merged and CI has passed on `main`, tag that commit:

   ```bash
   git fetch origin
   git tag v0.4.1 origin/main
   git push origin v0.4.1
   ```

The Release workflow then publishes the images and the release notes. It stops before publishing anything if the changelog has no section for that version.
