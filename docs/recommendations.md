# Recommendations

TrackDigger can suggest songs you might like. Suggestions are **always kept apart from your
playlists**:

- Nothing is downloaded until you approve it (album and artist suggestions) or move it into a
  real playlist yourself (trial songs).
- Every suggestion is remembered, so a song is never proposed twice, and a song already in your
  library is never proposed.
- Songs that came from a recommendation are marked `origin = recommendation` in the app's
  database, so you can always tell them from songs that came from a playlist.

## Two kinds

### 1. From your library (no keys needed)

Press **Find recommendations**. TrackDigger looks for:

- **The rest of an album.** If you have 2 or more songs from an album, it lists the album's other
  songs (from MusicBrainz).
- **An artist's popular songs.** If you have 2 or more songs by an artist, it lists up to 5 of
  their most played songs you don't have (from Deezer).

They appear under **From your library**. Tick the ones you want and press **Download selected**,
or **Not interested** to never see them again. Approved songs download on your next **Sync**
(Playlists tab), and are named, tagged and filed like everything else. TrackDigger searches
YouTube for each one and only accepts a video with the right artist and title, about the right
length, that isn't a karaoke, live, cover or remix version. If it can't find one, it says so
rather than guessing.

### 2. Wider discovery: a trial playlist on YouTube (needs two setups below)

For songs similar to ones in your playlists (from Last.fm), TrackDigger finds each on YouTube
and adds it to a **private** playlist called `<your playlist>_recommendations`, created in your
YouTube account if it doesn't exist. You listen there. The ones you like: move them into the
real playlist on YouTube and press Sync, and they download like any song from that playlist.
Songs you never move are simply left there.

Each run adds at most 20 songs. YouTube's daily limit for this is about 190 additions.

## Setup

### Last.fm key (2 minutes)

1. Go to <https://www.last.fm/api/account/create> and sign in.
2. Give it any name, such as "TrackDigger, personal use".
3. Copy the **API key** into **Settings → Recommendations → Last.fm API key**.

### YouTube sign-in (about 15 minutes, once)

Use the Google account that **owns your playlists**.

1. Open <https://console.cloud.google.com> and pick or create a project.
2. **APIs & Services → Library**: search for **YouTube Data API v3** and press **Enable**.
3. **APIs & Services → OAuth consent screen** (it may be called **Google Auth Platform**):
   choose **External**, name the app TrackDigger, and add your email. Under **Test users**, add
   the Gmail account that owns the playlists.
4. **Clients (or Credentials) → Create client → Desktop app**. Copy the **Client ID** and the
   **Client secret**.
5. In TrackDigger: **Settings → Recommendations**, paste both and **Save**.
6. Open **Recommendations** and press **Connect YouTube**. Choose the account that owns the
   playlists. Google shows "Google hasn't verified this app": that is normal for a personal
   app. Press **Advanced → Go to TrackDigger** and allow managing your YouTube playlists.

TrackDigger asks for one permission, managing your YouTube playlists, and uses it only to
create and fill the `_recommendations` playlists. The sign-in is stored in the settings folder
(`~/Library/Application Support/trackdigger` on macOS) and never in your library or the repo.
You can revoke it any time at <https://myaccount.google.com/permissions>, or press
**Disconnect**.

### The 7-day catch

While the consent screen is in **Testing** mode, Google ends the sign-in after 7 days. When that
happens TrackDigger says "Connect YouTube again", and one click on **Connect YouTube** fixes it.
You can avoid it by setting the consent screen's publishing status to **In production**; for a
personal app with only you as user that doesn't need Google's review, though Google may keep the
"unverified" warning. If the Publish button is greyed out, just reconnect when asked.

## If something doesn't work

| What you see | What to do |
| --- | --- |
| "Connect YouTube" is missing | Put the client ID and secret in Settings first. |
| Google says "access blocked" or "app not verified" | Add your Gmail as a **test user** (step 3), or press Advanced → Go to TrackDigger. |
| "YouTube's daily limit is used up" | Wait until tomorrow (it resets at midnight Pacific). |
| "No matching video on YouTube" | Nothing suitable was found, so nothing was downloaded. It stays in a "not found" count. |
| Similar songs "waiting for YouTube to be connected" | Connect YouTube; they are added on the next **Find recommendations**. |
