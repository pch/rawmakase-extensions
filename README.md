# RAWmakase Community Extensions Registry

This repository is the **unofficial (community)** extensions directory for [RAWmakase](https://github.com/pch/rawmakase).

Extensions listed here appear under **Preferences > Extensions > Browse > Unofficial** and in `rawmakase extensions search`, so users can discover and install them without pasting repository links.

> **Trust policy:** Listing here is for discovery only, not a code audit or endorsement. Unofficial extensions are clearly separated from official RAWmakase extensions and are always marked **Not reviewed**. Every extension runs with the user's permissions and shows its declared `[access]` before installing.

## Listing your extension

1. Build and publish at least one tagged GitHub release with `.rmext` packages using `cargo rawmakase release` (see RAWmakase's [publishing guide](https://github.com/pch/rawmakase/blob/main/docs/extensions/publishing.md)).
2. Make sure `rawmakase-extension.toml` declares a `license` and uses a reverse-DNS `id` (never `rawmakase.*`).
3. Open a pull request adding an `[[extension]]` entry to [`extensions.toml`](extensions.toml):

```toml
[[extension]]
id = "dev.example.my-extension"
repository = "https://github.com/example/rawmakase-my-extension"
summary = "One-line description of what your extension does."
```

### What CI checks on every pull request

- `extensions.toml` has unique, valid reverse-DNS ids (no `rawmakase.*` or official ids) and valid public GitHub repository URLs.
- The repository has at least one non-draft, non-prerelease GitHub release with `.rmext` assets.
- Each release's `rawmakase-extension.toml` matches the listed `id`, states a `license`, and matches the asset filename version.

Once merged, GitHub Actions publishes `registry.json` to GitHub Pages (`https://pch.github.io/rawmakase-extensions/registry.json`) and refreshes release metadata daily so new versions you tag appear automatically without another pull request here.

## Delisting

To remove an extension or report a broken or malicious listing, open an issue or pull request removing its entry from `extensions.toml`.
