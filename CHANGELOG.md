# Changelog

What changed in each release, for people who run tablo-web. The section for a version becomes its release notes.

Releases before 0.4.0 are on the [releases page](https://github.com/trevor-viljoen/tablo-web/releases).

## Unreleased

### Easier to use

- **Tapping the video only shows the controls.** Before, a tap could mute the video or close the player by hitting a button you couldn't see. (#14)
- **The Close button comes back on recordings.** On a touchscreen, tapping a playing recording didn't bring it back. (#14)
- **The player works with a keyboard.** Tab stays on the player's controls, which stay visible while you use them, and closing it returns you to the channel you picked. (#14)
- **Channels with no signal say so.** The player shows "No signal on this channel" instead of "HTTP 503", and the log records the channel number and the reason any channel didn't open. Jellyfin and Plex may still show their own message.

## 0.4.4

### Easier to use

- **Picking a show in the guide that isn't on now opens its details.** Before, it played whatever was on that channel. You can still start the channel from there. Thank you to [daichunghy](https://github.com/daichunghy). (#34)

[All code changes since 0.4.3](https://github.com/trevor-viljoen/tablo-web/compare/v0.4.3...v0.4.4)

## 0.4.3

### Fixed

- **Leaving while a channel is starting frees its tuner right away.** If you closed the page before the video appeared, the stream could keep running for 10 minutes. (#33)

[All code changes since 0.4.2](https://github.com/trevor-viljoen/tablo-web/compare/v0.4.2...v0.4.3)

## 0.4.2

### Fixed

- **Channels that are slow to tune start on iPhones and iPads.** The screen could stay black if the first video took about 7 seconds or more to arrive. (#32)

[All code changes since 0.4.1](https://github.com/trevor-viljoen/tablo-web/compare/v0.4.1...v0.4.2)

## 0.4.1

### Fixed

- **Live TV plays on iPhones and iPads again.** In 0.4.0, broadcast channels stopped within seconds with "Media failed to decode". This affected Safari and other browsers that use Apple's player, such as Brave. (#31)

[All code changes since 0.4.0](https://github.com/trevor-viljoen/tablo-web/compare/v0.4.0...v0.4.1)

## 0.4.0

### Before you update

- **The app follows your device's light or dark setting.** If your device is set to light, you'll see the new light theme. To keep the dark one, choose **Theme → Dark** in the account menu.
- **Games have new names in Jellyfin and Plex.** They're listed by their teams, such as "Home Team at Away Team", instead of by league, and the league is a category. Check any recordings you've scheduled by a league's name.
- **`latest` now changes only when there's a release.** Until now it changed with every merge. To keep getting every change early, use `edge` instead.
- **Check old backend logs before sharing them.** If loading channels failed, they can contain an address with your Tablo account token. Look for addresses containing `/account/`. New logs don't include it. (#24)

### New

- **Recordings play in the browser,** and you can skip to any point. (#23)
- **Light and dark themes.** Choose one in the account menu, or follow your device. (#29)
- **Shared tuners.** People watching the same channel use one tuner, including across the browser, Plex and Jellyfin. (#23)
- **Video quality setting** in the account menu: Data saver (480p), Standard or High. Each device remembers its own. (#23)
- **Volume slider** for live TV. (#23)
- **Several Tablos on one account.** Switch between them in the account menu. (#19)
- **Sign-in from Docker secrets or environment variables,** so your password doesn't have to be saved in the data volume. See [Security](https://github.com/trevor-viljoen/tablo-web#security). (#23)

### Better guide in Jellyfin and Plex

- Shows have their episode names and their real season and episode numbers. (#19)
- Sports have pictures, and movies and sports have categories. (#19, #27)
- Shows without an episode number or title are labeled with their date. (#27)
- Programs carry the Tablo's own IDs and, for movies, the release year. (#19)

### Easier to use

- Text is easier to read, and none is smaller than 12px. (#29)
- The guide scrolls as one piece, so shows stay lined up with their times. (#23)
- Everything in the header fits on a phone, and buttons are easier to tap. (#23)
- If the guide can't load, you see a message and a Retry button. (#23)

### Fixed

- Streams stop when you close the player while it's still starting. Thank you to [daichunghy](https://github.com/daichunghy). (#18)
- Streams stop when you close the tab, or after 10 minutes with nobody watching. (#19)
- Playback recovers after a short network drop. (#19)
- The guide's Broadcast and Streaming filters work. (#19)
- The library lists every recording, newest first, with pictures. (#19)
- Error messages no longer show private addresses. (#24)

[All code changes since 0.3.3](https://github.com/trevor-viljoen/tablo-web/compare/v0.3.3...v0.4.0)
